"""Re-checks the bans the network can see against the current ban rules, for modules.tasks.

BanChecker only judges a ban when it comes in. A ban that got past an older, looser version of the
rules - or past a path that skipped them, or a flagged term added since - stays shared until someone
notices it. This finds those bans and reports them to the stats channel (STATS_CHANNEL env).

Two kinds of failure, kept apart (compliance/04-dpia.md, action 5):
  hide   - the auto-hide rules (cross-ban, low value, migrated) or a blocked term: the ban would be
           hidden or refused if it came in today.
  review - a review term or possible PII: the ban would go to staff review today. These are listed
           for staff to look at one by one and are never hidden in bulk.

The weekly run never hides anything itself: a rule that turns out too broad must not silently pull
hundreds of legitimate bans from the network. Staff read the report and hide the "hide" ones with
/staff hide_flagged (all at once, after a confirmation) or any of them with /staff banvisibility.
find_flagged(), select() and build_report() take plain data so they can be tested without a bot;
send() posts the result and hide() writes it.
"""
import asyncio
import io
import logging
from dataclasses import dataclass

import discord

from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from database.transactions.BanTransactions import BanTransactions

# Discord rejects messages over 2000 characters; the full list goes in the attached file.
PREVIEW_LINES = 10
REASON_PREVIEW = 80

HIDE = str(BanCheckerStatus.HIDE)
REVIEW = str(BanCheckerStatus.REVIEW)


@dataclass
class FlaggedBan :
	ban_id: int
	guild: str
	rule: str
	reason: str
	verified: bool
	edited_by: str | None
	uid: int | None = None
	action: str = HIDE  # HIDE or REVIEW, see the module docstring
	detail: str = ""  # the matched terms, for the term rules

	@property
	def reviewed(self) -> bool :
		"""Staff verified or edited this ban, so it was looked at by a person after it came in."""
		return self.verified or bool(self.edited_by)


# ============================================================
async def find_flagged(bans, terms: dict[str, list] | None = None) -> list[FlaggedBan] :
	"""Runs the ban rules over ban rows and returns the ones that fail them, "hide" failures first.

	The auto-hide rules come first, then flagged terms and PII, as BanChecker.run() orders them.
	terms: the flagged terms by action (BanChecker.load_terms()), loaded once by scan(); without them only
	the auto-hide and PII rules run."""
	hide, review = [], []
	for count, ban in enumerate(bans, 1) :
		if count % 500 == 0 :
			await asyncio.sleep(0)
		rule, action, detail = await BanChecker.auto_hide_verdict(ban.reason), HIDE, ""
		if rule is None :
			verdict = await BanChecker.content_verdict(ban.reason, terms=terms or {})
			if verdict is None :
				continue
			action, rule, detail = verdict
		guild = ban.guild.name if ban.guild is not None else str(ban.gid)
		flagged = FlaggedBan(ban.ban_id, guild, rule, ban.reason or "", bool(ban.verified), ban.edited_by, ban.uid,
		                     action=action, detail=detail)
		(hide if action == HIDE else review).append(flagged)
	return hide + review


# ============================================================
async def scan() -> tuple[list[FlaggedBan], int] :
	"""Re-checks every approved, visible ban. Returns the failures and how many bans were scanned."""
	bans = await asyncio.to_thread(BanTransactions().get_all)
	terms = await asyncio.to_thread(BanChecker.load_terms)
	return await find_flagged(bans, terms), len(bans)


# ============================================================
def needs_review(flagged: list[FlaggedBan]) -> list[FlaggedBan] :
	"""The failures that would only go to staff review today; never hidden in bulk."""
	return [ban for ban in flagged if ban.action == REVIEW]


# ============================================================
def select(flagged: list[FlaggedBan], include_reviewed: bool = False) -> tuple[list[FlaggedBan], list[FlaggedBan]] :
	"""Splits the "hide" failures into the ones /staff hide_flagged hides and the reviewed ones it leaves alone.
	"review" failures are in neither list: see needs_review()."""
	hideable = [ban for ban in flagged if ban.action == HIDE]
	if include_reviewed :
		return hideable, []
	return [ban for ban in hideable if not ban.reviewed], [ban for ban in hideable if ban.reviewed]


# ============================================================
def hide(flagged: list[FlaggedBan]) -> int :
	"""Hides the given bans, exactly as /staff banvisibility hide:True does. Returns how many changed."""
	hidden = BanTransactions().hide_bulk([ban.ban_id for ban in flagged])
	for ban in flagged :
		if ban.uid is not None :
			BanTransactions().drop_from_cache(ban)
	return hidden


# ============================================================
def count_by_rule(flagged: list[FlaggedBan]) -> str :
	by_rule = {}
	for ban in flagged :
		by_rule[ban.rule] = by_rule.get(ban.rule, 0) + 1
	return ", ".join(f"{rule}: {count}" for rule, count in sorted(by_rule.items()))


# ============================================================
def _line(ban: FlaggedBan, reason_length: int = None) -> str :
	reason = " ".join(ban.reason.split())
	if reason_length and len(reason) > reason_length :
		reason = reason[:reason_length - 1] + "…"
	notes = [note for note, on in (("verified", ban.verified), (f"edited by {ban.edited_by}", ban.edited_by)) if on]
	suffix = f" ({', '.join(notes)})" if notes else ""
	rule = f"{ban.rule} ({ban.detail})" if ban.detail else ban.rule
	return f"{ban.ban_id} | {rule} | {ban.guild} | {reason}{suffix}"


# ============================================================
def preview(flagged: list[FlaggedBan]) -> str :
	"""The first few failures as a code block, with a pointer to the attached file for the rest."""
	lines = "\n".join(_line(ban, REASON_PREVIEW).replace("`", "'") for ban in flagged[:PREVIEW_LINES])
	more = f"\n...and {len(flagged) - PREVIEW_LINES} more in the attached file." if len(flagged) > PREVIEW_LINES else ""
	return f"```\n{lines}\n```{more}"


# ============================================================
def build_report(flagged: list[FlaggedBan], scanned: int) -> tuple[str, str] :
	"""The stats channel message and the full list for the attached file."""
	hideable = [ban for ban in flagged if ban.action == HIDE]
	review = needs_review(flagged)
	lines = [f"**Ban re-check:** {len(flagged)} of {scanned} shared bans fail the current ban rules. Nothing has "
	         f"been hidden."]
	if hideable :
		reviewed = sum(ban.reviewed for ban in hideable)
		reviewed_note = (f" {reviewed} of them were verified or edited by staff and are only hidden with "
		                 f"`include_reviewed: True`." if reviewed else "")
		lines.append(f"**{len(hideable)} would be hidden or refused today** ({count_by_rule(hideable)}). Hide them "
		             f"all with `/staff hide_flagged` or one at a time with `/staff banvisibility`.{reviewed_note}")
	if review :
		lines.append(f"**{len(review)} would go to staff review today** ({count_by_rule(review)}). Look at these one "
		             f"by one; `/staff hide_flagged` never hides them.")
	lines.append(preview(flagged))
	content = "ban_id | rule | server | reason\n"
	if hideable :
		content += "\n# Would be hidden or refused today\n" + "\n".join(_line(ban) for ban in hideable) + "\n"
	if review :
		content += "\n# Would go to staff review today\n" + "\n".join(_line(ban) for ban in review) + "\n"
	return "\n".join(lines)[:2000], content


# ============================================================
async def send(bot) -> list[FlaggedBan] :
	"""Re-checks every approved, visible ban and reports the failures to the stats channel. Read-only."""
	flagged, scanned = await scan()
	logging.info(f"[ban re-check] {len(flagged)}/{scanned} shared bans fail the current ban rules.")
	for ban in flagged :
		# Ban id, rule and server only: the reason stays in the stats channel report, not in the logs.
		outcome = "would hide" if ban.action == HIDE else "needs review"
		logging.info(f"[ban re-check] {outcome} {ban.ban_id} | {ban.rule} | {ban.guild}")
	if not flagged :
		return flagged

	channel = bot.get_channel(bot.STATSCHANNEL)
	if channel is None :
		try :
			channel = await bot.fetch_channel(bot.STATSCHANNEL)
		except discord.HTTPException as e :
			logging.warning(f"Ban re-check report skipped: the stats channel {bot.STATSCHANNEL} could not be found: {e}")
			return flagged
	message, content = build_report(flagged, scanned)
	await channel.send(message, file=discord.File(io.BytesIO(content.encode("utf-8")), "ban-recheck.txt"))
	return flagged
