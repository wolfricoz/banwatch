"""How long a ban record lives, and how it is removed (compliance/04-dpia.md, action 12, risks 5.7 and 5.11).

Maximum lifetime, counted from created_at (when Banwatch first recorded the ban; Discord gives no ban date):

  hidden (not shared)                   90 days
  about a minor (minor_status set)      2 years; a serious-harm record renewable once for 2 more
  verified                              5 years, renewable once by staff for 5 more (/staff renew_ban)
  everything else, pending included     3 years

A ban hidden while its server is asked for evidence (awaiting_evidence, or disputed after a report) counts its 90 days
from the moment it got that status, so a ban recorded long ago is not due before the server can answer. It never lives
longer than it would have if it had stayed shared.

Soft-deleted bans (the user was unbanned) are not handled here: modules.databasetasks purges them after 30 days.

remove_ban() is the one full removal, used by expiry, by /dev erase_ban and by a server's pre-BanWatch opt-out: the copies
delivered to servers, BanWatch's staff copies, the record with its evidence, appeals and stored reports, a notice to the origin server stating the
reason, and a suppression row so the sweep does not re-import the ban while it still stands on Discord. For a
record about a minor the notice gives no reason, type or period, so it cannot reveal the user's age.

Expiry doesn't notify per ban: apply() collects each run's removals and sends every origin server one message
with a file listing its removed bans, the type of each and how long that type is kept. The message spells out the
period for each type, so a server doesn't read "90 days" as the period for every ban.

The daily job deletes nothing until the operator has confirmed the first batch once (/dev retention_confirm);
CONFIRM_MARKER records that. Before then it only counts.
"""
import csv
import io
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import discord

from classes import staffcopies
from classes.configdata import ConfigData
from database.transactions.BanTransactions import BanTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions
from resources.bans.BanCheckVariables import MINOR_SERIOUS
from resources.bans.ban_status import CONCEALED, EVIDENCE_REQUESTED, VERIFIED

HIDDEN_DAYS = 90
VERIFIED_YEARS = 5
RENEWAL_YEARS = 5
REGULAR_YEARS = 3
MINOR_YEARS = 2
MINOR_RENEWAL_YEARS = 2
HEADS_UP_DAYS = 30
# Removals per daily run. Each one deletes its staff copies inline and queues its delivered copies on the
# low-priority queue, so a large backlog is still worked off over several days rather than in one burst.
MAX_PER_RUN = 2000
CONFIRM_MARKER = os.path.join("settings", "retention-confirmed")

EXPIRED = "expired"
# Reason codes for /dev erase_ban and expiry, and the reason the origin server is told.
REASONS = {
	EXPIRED      : "it passed BanWatch's retention period",
	"erasure"    : "the user's erasure request was upheld",
	"minor"      : "the user is under 18",
	"inaccurate" : "the record was found to be inaccurate",
}
# Reason codes whose reason is never told to the origin server.
MINOR_CODES = {"minor"}
# How servers see each Expiry.category. Minors' categories are left out on purpose: their type and period are
# never shown, because the 2-year period alone would reveal the user's age.
SERVER_TYPES = {  # category: (one ban, several bans)
	"hidden"             : ("hidden ban", "hidden bans"),
	"regular"            : ("shared ban", "shared bans"),
	"verified"           : ("evidence-reviewed ban", "evidence-reviewed bans"),
	"verified (renewed)" : ("renewed evidence-reviewed ban", "renewed evidence-reviewed bans"),
}
RETENTION_SUMMARY = (f"hidden bans (not shared with other servers) {HIDDEN_DAYS} days, or {HIDDEN_DAYS} days from "
                     f"BanWatch's evidence request if that hid the ban, shared bans {REGULAR_YEARS} years, "
                     f"and bans whose evidence BanWatch staff reviewed {VERIFIED_YEARS} years")


@dataclass
class Expiry :
	ban_id: int
	category: str  # "hidden", "minor (age ban)", "minor (serious harm)", "verified", "regular", + " (renewed)"
	period: str
	expires_at: datetime


@dataclass
class Removal :
	"""A removed ban for the origin server's summary. Type, period and date are None when hidden or n/a."""
	# None for records about a minor (never shown) and for removals other than expiry (they don't apply).
	ban_id: int
	user_id: int
	guild_id: int
	ban_type: str | None = None
	period: str | None = None
	expired_on: datetime | None = None


# ============================================================
def _years(moment: datetime, years: int) -> datetime :
	try :
		return moment.replace(year=moment.year + years)
	except ValueError :  # 29 February
		return moment.replace(year=moment.year + years, day=28)


# ============================================================
def _aware(moment: datetime) -> datetime :
	return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# ============================================================
def expiry_of(row, previous_status: str | None = None) -> Expiry :
	"""When a ban row (see BanTransactions.get_retention_rows) reaches its maximum lifetime, and why.
	previous_status: what the ban was before an evidence request, for a Bans object, which does not carry it."""
	created = _aware(row.created_at)
	if row.status not in CONCEALED :
		return _shared_expiry(row, created, row.status)
	expires = created + timedelta(days=HIDDEN_DAYS)
	if row.status in EVIDENCE_REQUESTED and row.status_changed_at is not None :
		if previous_status is None :
			previous_status = getattr(row, "previous_status", None)
		# Counted from the request, but never past the date the ban would have expired if it had stayed shared.
		expires = min(_aware(row.status_changed_at) + timedelta(days=HIDDEN_DAYS),
		              _shared_expiry(row, created, previous_status).expires_at)
	return Expiry(row.ban_id, "hidden", f"{HIDDEN_DAYS} days", expires)


# ============================================================
def _shared_expiry(row, created: datetime, status: str | None) -> Expiry :
	"""The expiry of a ban that is not hidden, by its type."""
	minor_status = getattr(row, "minor_status", None)
	if minor_status :
		category = "minor (serious harm)" if minor_status == MINOR_SERIOUS else "minor (age ban)"
		if minor_status == MINOR_SERIOUS and row.renewed_at is not None :
			total = MINOR_YEARS + MINOR_RENEWAL_YEARS
			return Expiry(row.ban_id, f"{category} (renewed)", f"{total} years", _years(created, total))
		return Expiry(row.ban_id, category, f"{MINOR_YEARS} years", _years(created, MINOR_YEARS))
	if status == VERIFIED :
		if row.renewed_at is not None :
			total = VERIFIED_YEARS + RENEWAL_YEARS
			return Expiry(row.ban_id, "verified (renewed)", f"{total} years", _years(created, total))
		return Expiry(row.ban_id, "verified", f"{VERIFIED_YEARS} years", _years(created, VERIFIED_YEARS))
	return Expiry(row.ban_id, "regular", f"{REGULAR_YEARS} years", _years(created, REGULAR_YEARS))


# ============================================================
def find_expired(rows, now: datetime | None = None) -> list[Expiry] :
	now = now or datetime.now(tz=timezone.utc)
	expired = [expiry_of(row) for row in rows if row.created_at is not None]
	return sorted((e for e in expired if e.expires_at <= now), key=lambda e : e.expires_at)


# ============================================================
def expiring_soon(rows, now: datetime | None = None, days: int = HEADS_UP_DAYS) -> list[Expiry] :
	"""Bans that expire within `days` and can still be renewed (verified adult bans, minors' serious-harm records):
	the weekly heads-up for staff."""
	now = now or datetime.now(tz=timezone.utc)
	soon = [expiry_of(row) for row in rows if row.created_at is not None and _renewable(row)]
	return sorted((e for e in soon if now < e.expires_at <= now + timedelta(days=days)), key=lambda e : e.expires_at)


# ============================================================
def _renewable(row) -> bool :
	if row.renewed_at is not None or row.status != VERIFIED :
		return False
	minor_status = getattr(row, "minor_status", None)
	return minor_status is None or minor_status == MINOR_SERIOUS


# ============================================================
def is_confirmed() -> bool :
	return os.path.exists(CONFIRM_MARKER)


# ============================================================
def confirm(confirmed_by: str) -> None :
	os.makedirs(os.path.dirname(CONFIRM_MARKER), exist_ok=True)
	with open(CONFIRM_MARKER, "w", encoding="utf-8") as marker :
		marker.write(f"Retention deletions confirmed by {confirmed_by} on {datetime.now(tz=timezone.utc).isoformat()}.\n")


# ============================================================
def reason_text(reason_code: str, period: str | None = None, category: str | None = None) -> str :
	"""The reason as servers are told it. For expiry, the ban's type and period are named, e.g. "it passed BanWatch's
	retention period for hidden bans (90 days)", but only for types in SERVER_TYPES: for any other category,
	minors' included, the period is left out, so it can't reveal anything."""
	text = REASONS.get(reason_code, reason_code)
	if reason_code != EXPIRED :
		return text
	if category not in SERVER_TYPES or not period :
		return text
	return f"{text} for {SERVER_TYPES[category][1]} ({period})"


# ============================================================
async def notify_origin(bot, guild_id: int, message: str, file: discord.File | None = None) -> bool :
	"""Posts `message` (and `file`, if given) in the origin server's BanWatch channel. Returns False when it could
	not be sent."""
	guild = bot.get_guild(guild_id)
	if guild is None :
		return False
	try :
		channel = await ConfigData().get_channel(guild)
		if channel is None :
			return False
		if file is None :
			await channel.send(message)
		else :
			await channel.send(message, file=file)
		return True
	except Exception as e :
		logging.warning(f"Could not send a notice to {guild_id}: {e}")
		return False


# ============================================================
async def _notify_origin(bot, guild_id: int, ban_id: int, user_id: int, text: str | None) -> None :
	"""text None: a generic notice without a reason (records about a minor)."""
	why = f": {text}" if text else ""
	await notify_origin(bot, guild_id, f"Ban `{ban_id}` (user `{user_id}`) was removed from BanWatch{why}. Other "
	                                   f"servers no longer see it. Your own server ban is not affected.")


# ============================================================
def summary_message(count: int) -> str :
	"""The message that goes with an origin server's list of expired bans."""
	bans = "1 of your server's bans because it" if count == 1 else f"{count} of your server's bans because they"
	return (f"BanWatch removed {bans} passed BanWatch's retention period. Other servers no longer see "
	        f"{'it' if count == 1 else 'them'}, and your own server bans are not affected.\n"
	        f"How long BanWatch keeps a ban depends on its type: {RETENTION_SUMMARY}. The attached file lists each "
	        f"removed ban with its type.")


# ============================================================
def summary_file(removals: list[Removal], day: datetime) -> discord.File :
	"""A CSV of one server's removed bans. Type, period and date stay empty where they must not be shown."""
	buffer = io.StringIO()
	writer = csv.writer(buffer, lineterminator="\n")
	writer.writerow(["ban_id", "user_id", "type", "kept_for", "expired_on"])
	for removal in removals :
		writer.writerow([removal.ban_id, removal.user_id, removal.ban_type or "", removal.period or "",
		                 f"{removal.expired_on:%Y-%m-%d}" if removal.expired_on else ""])
	data = io.BytesIO(buffer.getvalue().encode("utf-8"))
	return discord.File(data, f"removed-bans-{day:%Y-%m-%d}.csv")


# ============================================================
async def notify_removals(bot, removals: list[Removal], day: datetime | None = None) -> int :
	"""Sends each origin server one message with the list of its removed bans. Returns how many servers were told."""
	day = day or datetime.now(tz=timezone.utc)
	by_guild: dict[int, list[Removal]] = {}
	for removal in removals :
		by_guild.setdefault(removal.guild_id, []).append(removal)
	told = 0
	for guild_id, guild_removals in by_guild.items() :
		if await notify_origin(bot, guild_id, summary_message(len(guild_removals)), summary_file(guild_removals, day)) :
			told += 1
	return told


# ============================================================
async def remove_ban(bot, ban_id: int, reason_code: str, period: str | None = None, category: str | None = None,
                     expires_at: datetime | None = None, notify: bool = True,
                     silent: bool = False) -> Removal | None :
	"""Fully removes a ban from BanWatch (see the module docstring). Returns None if the ban does not exist.
	notify False leaves out the origin server's notice, for a caller that sends a summary instead (apply()).
	silent also deletes the delivered copies without a reply: nobody is told (classes/ban/prebanwatch.py).
	Discord failures are logged and never stop the database removal or the suppression."""
	from classes.bans import Bans
	ban = BanTransactions().get(ban_id, override=True)
	if ban is None :
		return None
	# Never tell any server anything that reveals a user's age (minors policy, DPIA risk 5.6).
	is_minor = bool(ban.minor_status) or reason_code in MINOR_CODES
	text = reason_text(reason_code, None if is_minor else period, None if is_minor else category)
	notice = None if is_minor else text
	steps = [("delivered copies", lambda : Bans().revoke_bans(bot, ban_id, None if silent else f"Removed from BanWatch: {text}")),
	         ("staff copies", lambda : staffcopies.delete_copies(bot, ban_id, ban.message))]
	if notify and not silent :
		steps.append(("origin notice", lambda : _notify_origin(bot, ban.gid, ban_id, ban.uid, notice)))
	for step, action in steps :
		try :
			await action()
		except Exception as e :
			logging.error(f"Removing ban {ban_id}: {step} failed: {e}", exc_info=True)
	# Only the opt-out is silent, and only its bans can come back: they keep their date.
	SuppressionTransactions().add(ban_id, ban.gid, reason_code, ban.created_at if silent else None)
	BanTransactions().drop_from_cache(ban)
	BanTransactions().delete_permanent(ban_id, reason=f"removed from BanWatch: {reason_code}")
	logging.info(f"Removed ban {ban_id} from BanWatch ({reason_code})")
	if is_minor or reason_code != EXPIRED or category not in SERVER_TYPES :
		return Removal(ban_id, ban.uid, ban.gid)
	return Removal(ban_id, ban.uid, ban.gid, SERVER_TYPES[category][0], period, expires_at)


# ============================================================
async def apply(bot, now: datetime | None = None) -> int :
	"""The daily job: removes up to MAX_PER_RUN expired bans, oldest first, then sends each origin server one
	message listing its removed bans. Before the one-time confirmation it only logs how many are waiting.
	Returns how many were removed."""
	expired = find_expired(BanTransactions().get_retention_rows(), now)
	if not is_confirmed() :
		logging.info(f"Retention: {len(expired)} expired bans await the one-time confirmation (/dev retention_confirm).")
		return 0
	removals = []
	for expiry in expired[:MAX_PER_RUN] :
		removal = await remove_ban(bot, expiry.ban_id, EXPIRED, expiry.period, expiry.category, expiry.expires_at,
		                           notify=False)
		if removal :
			removals.append(removal)
	told = await notify_removals(bot, removals, now)
	logging.info(f"Retention: removed {len(removals)} expired bans, told {told} servers; "
	             f"{max(len(expired) - len(removals), 0)} left for later runs.")
	return len(removals)
