"""How long a ban record lives, and how it is removed (compliance/04-dpia.md, action 12, risks 5.7 and 5.11).

Maximum lifetime, counted from created_at (when Banwatch first recorded the ban; Discord gives no ban date):

  hidden (never shared)                 90 days
  about a minor (minor_status set)      2 years; a serious-harm record renewable once for 2 more
  verified                              5 years, renewable once by staff for 5 more (/staff renew_ban)
  everything else, pending included     3 years

Soft-deleted bans (the user was unbanned) are not handled here: modules.databasetasks purges them after 30 days.

remove_ban() is the one full removal, used by expiry and by /dev erase_ban: the copies delivered to servers,
Banwatch's staff copies, the record with its evidence and appeals, a notice to the origin server stating the
reason, and a suppression row so the sweep does not re-import the ban while it still stands on Discord. For a
record about a minor the notice gives no reason or period, so it cannot reveal the user's age.

The daily job deletes nothing until the operator has confirmed the first batch once (/dev retention_confirm);
CONFIRM_MARKER records that. Before then it only counts.
"""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from classes import staffcopies
from classes.configdata import ConfigData
from database.transactions.BanTransactions import BanTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions
from resources.bans.BanCheckVariables import MINOR_SERIOUS

HIDDEN_DAYS = 90
VERIFIED_YEARS = 5
RENEWAL_YEARS = 5
REGULAR_YEARS = 3
MINOR_YEARS = 2
MINOR_RENEWAL_YEARS = 2
HEADS_UP_DAYS = 30
# Removals per daily run. Each one queues Discord deletions, so a large backlog is worked off over several days.
MAX_PER_RUN = 200
CONFIRM_MARKER = os.path.join("settings", "retention-confirmed")

EXPIRED = "expired"
# Reason codes for /dev erase_ban and expiry, and the reason the origin server is told.
REASONS = {
	EXPIRED      : "it passed Banwatch's retention period",
	"erasure"    : "the user's erasure request was upheld",
	"minor"      : "the user is under 18",
	"inaccurate" : "the record was found to be inaccurate",
}
# Reason codes whose reason is never told to the origin server.
MINOR_CODES = {"minor"}


@dataclass
class Expiry :
	ban_id: int
	category: str  # "hidden", "minor (age ban)", "minor (serious harm)", "verified", "regular", + " (renewed)"
	period: str
	expires_at: datetime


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
def expiry_of(row) -> Expiry :
	"""When a ban row (see BanTransactions.get_retention_rows) reaches its maximum lifetime, and why."""
	created = _aware(row.created_at)
	if row.hidden :
		return Expiry(row.ban_id, "hidden", f"{HIDDEN_DAYS} days", created + timedelta(days=HIDDEN_DAYS))
	minor_status = getattr(row, "minor_status", None)
	if minor_status :
		category = "minor (serious harm)" if minor_status == MINOR_SERIOUS else "minor (age ban)"
		if minor_status == MINOR_SERIOUS and row.renewed_at is not None :
			total = MINOR_YEARS + MINOR_RENEWAL_YEARS
			return Expiry(row.ban_id, f"{category} (renewed)", f"{total} years", _years(created, total))
		return Expiry(row.ban_id, category, f"{MINOR_YEARS} years", _years(created, MINOR_YEARS))
	if row.verified :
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
	if row.hidden or row.renewed_at is not None or not row.verified :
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
def reason_text(reason_code: str, period: str | None = None) -> str :
	text = REASONS.get(reason_code, reason_code)
	return f"{text} ({period})" if period and reason_code == EXPIRED else text


# ============================================================
async def notify_origin(bot, guild_id: int, message: str) -> bool :
	"""Posts `message` in the origin server's Banwatch channel. Returns False when it could not be sent."""
	guild = bot.get_guild(guild_id)
	if guild is None :
		return False
	try :
		channel = await ConfigData().get_channel(guild)
		if channel is None :
			return False
		await channel.send(message)
		return True
	except Exception as e :
		logging.warning(f"Could not send a notice to {guild_id}: {e}")
		return False


# ============================================================
async def _notify_origin(bot, guild_id: int, ban_id: int, user_id: int, text: str | None) -> None :
	"""text None: a generic notice without a reason (records about a minor)."""
	why = f": {text}" if text else ""
	await notify_origin(bot, guild_id, f"Ban `{ban_id}` (user `{user_id}`) was removed from Banwatch{why}. Other "
	                                   f"servers no longer see it. Your own server ban is not affected.")


# ============================================================
async def remove_ban(bot, ban_id: int, reason_code: str, period: str | None = None) -> bool :
	"""Fully removes a ban from Banwatch (see the module docstring). Returns False if the ban does not exist.
	Discord failures are logged and never stop the database removal or the suppression."""
	from classes.bans import Bans
	ban = BanTransactions().get(ban_id, override=True)
	if ban is None :
		return False
	text = reason_text(reason_code, period)
	# Never tell the origin server anything that reveals a user's age (minors policy, DPIA risk 5.6).
	notice = None if (ban.minor_status or reason_code in MINOR_CODES) else text
	for step, action in (("delivered copies", lambda : Bans().revoke_bans(bot, ban_id, f"Removed from Banwatch: {text}")),
	                     ("staff copies", lambda : staffcopies.delete_copies(bot, ban_id, ban.message)),
	                     ("origin notice", lambda : _notify_origin(bot, ban.gid, ban_id, ban.uid, notice))) :
		try :
			await action()
		except Exception as e :
			logging.error(f"Removing ban {ban_id}: {step} failed: {e}", exc_info=True)
	SuppressionTransactions().add(ban_id, ban.gid, reason_code)
	BanTransactions().drop_from_cache(ban)
	BanTransactions().delete_permanent(ban_id)
	logging.info(f"Removed ban {ban_id} from Banwatch ({reason_code})")
	return True


# ============================================================
async def apply(bot, now: datetime | None = None) -> int :
	"""The daily job: removes up to MAX_PER_RUN expired bans, oldest first. Before the one-time confirmation it
	only logs how many are waiting. Returns how many were removed."""
	expired = find_expired(BanTransactions().get_retention_rows(), now)
	if not is_confirmed() :
		logging.info(f"Retention: {len(expired)} expired bans await the one-time confirmation (/dev retention_confirm).")
		return 0
	removed = 0
	for expiry in expired[:MAX_PER_RUN] :
		if await remove_ban(bot, expiry.ban_id, EXPIRED, expiry.period) :
			removed += 1
	logging.info(f"Retention: removed {removed} expired bans; {max(len(expired) - removed, 0)} left for later runs.")
	return removed
