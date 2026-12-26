"""Re-checks the bans the network can see against the current ban rules, for modules.tasks.

BanChecker only judges a ban when it comes in. A ban that got past an older, looser version of the
rules - or past a path that skipped them, or a flagged term added since - stays shared until someone
notices it. This finds those bans and reports them to the stats channel (STATS_CHANNEL env).

Two kinds of failure, kept apart (compliance/04-dpia.md, action 5):
  hide   - the auto-hide rules (cross-ban, low value, migrated) or a blocked term: the ban would be
           hidden or refused if it came in today.
  review - a review term or possible PII: the ban would go to staff review today. These are listed
           for staff to look at one by one and are never hidden in bulk; they can be sent back to the
           review queue in bulk, which is where they would go today. A review hit on a ban that a
           person already verified, edited or approved by hand is not listed again: staff saw it.

The weekly run never changes anything itself: a rule that turns out too broad must not silently pull
hundreds of legitimate bans from the network. Staff read the report and act on it with its buttons
(view/buttons/recheckbuttons.py, each one re-runs the scan and asks for a confirmation), with
/staff hide_flagged, or one ban at a time with /staff banvisibility.
find_flagged(), select() and build_report() take plain data so they can be tested without a bot;
send() posts the result, hide() and return_to_queue() write it.
"""
import asyncio
import io
import logging
from dataclasses import dataclass

import discord

from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from database.transactions.BanTransactions import BanTransactions
from resources.bans.ban_status import VERIFIED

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
	approved_by: str | None = None  # Bans.approved_by: a person's 'name (id)', 'system: ...', 'unknown' or None

	@property
	def reviewed(self) -> bool :
		"""Staff verified or edited this ban, so it was looked at by a person after it came in."""
		return self.verified or bool(self.edited_by)

	@property
	def approved_by_staff(self) -> bool :
		"""A person took this ban out of the review queue. Automatic approvals say 'system: ...'; bans
		approved before approved_by was recorded have None, and a missing label is 'unknown'."""
		label = (self.approved_by or "").strip()
		return bool(label) and not label.startswith("system") and label != "unknown"

	@property
	def settled(self) -> bool :
		"""A person already looked at this ban: verified, edited or approved it by hand."""
		return self.reviewed or self.approved_by_staff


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
		rule, action, detail = await BanChecker.auto_hide_verdict(ban.reason, uid=ban.uid), HIDE, ""
		if rule is None :
			verdict = await BanChecker.content_verdict(ban.reason, terms=terms or {})
			if verdict is None :
				continue
			action, rule, detail = verdict
		guild = ban.guild.name if ban.guild is not None else str(ban.gid)
		approved_by = getattr(ban, "approved_by", None)
		flagged = FlaggedBan(ban.ban_id, guild, rule, ban.reason or "", ban.status == VERIFIED, ban.edited_by, ban.uid,
		                     action=action, detail=detail,
		                     approved_by=approved_by if isinstance(approved_by, str) else None)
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
	"""The failures that would only go to staff review today and that no person has looked at yet;
	never hidden in bulk."""
	return [ban for ban in flagged if ban.action == REVIEW and not ban.settled]


# ============================================================
def already_reviewed(flagged: list[FlaggedBan]) -> list[FlaggedBan] :
	"""Review failures on bans a person already verified, edited or approved by hand: not listed again."""
	return [ban for ban in flagged if ban.action == REVIEW and ban.settled]


# ============================================================
def queueable(flagged: list[FlaggedBan], include_hide: bool = False) -> list[FlaggedBan] :
	"""The failures the report's queue buttons send back to the review queue: the review failures
	from needs_review() and, with include_hide, the "hide" failures that staff did not verify or edit.
	Verified bans are always left out: returning a ban to the queue clears its verification."""
	review = needs_review(flagged)
	if not include_hide :
		return review
	return select(flagged)[0] + review


# ============================================================
def select(flagged: list[FlaggedBan], include_reviewed: bool = False) -> tuple[list[FlaggedBan], list[FlaggedBan]] :
	"""Splits the "hide" failures into the ones /staff hide_flagged hides and the reviewed ones it leaves alone.
	"review" failures are in neither list: see needs_review()."""
	hideable = [ban for ban in flagged if ban.action == HIDE]
	if include_reviewed :
		return hideable, []
	return [ban for ban in hideable if not ban.reviewed], [ban for ban in hideable if ban.reviewed]


# ============================================================
def hide(flagged: list[FlaggedBan], changed_by: str | None = None) -> int :
	"""Hides the given bans, exactly as /staff banvisibility hide:True does. Returns how many changed."""
	hidden = BanTransactions().hide_bulk([ban.ban_id for ban in flagged], changed_by=changed_by)
	for ban in flagged :
		if ban.uid is not None :
			BanTransactions().drop_from_cache(ban)
	return hidden


# ============================================================
async def return_to_queue(bot, flagged: list[FlaggedBan]) -> int :
	"""Queues each ban to go back to the review queue, exactly as a staff revoke does without pulling
	the broadcast messages: the ban is reset to pending (so it stops being shared) and re-posted to
	the review channel. Runs through the low-priority queue. Returns how many were queued."""
	from classes.bans import Bans
	from classes.queue import queue
	for count, ban in enumerate(flagged, 1) :
		if count % 200 == 0 :
			await asyncio.sleep(0)
		queue().add(Bans().return_to_queue(bot, ban.ban_id), priority=0)
	return len(flagged)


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
	notes = [note for note, on in (("verified", ban.verified), (f"edited by {ban.edited_by}", ban.edited_by),
	                               (f"approved by {ban.approved_by}", ban.approved_by_staff)) if on]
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
	settled = already_reviewed(flagged)
	lines = [f"**Ban re-check:** {len(hideable) + len(review)} of {scanned} shared bans fail the current ban rules. "
	         f"Nothing has been changed."]
	if hideable :
		reviewed = sum(ban.reviewed for ban in hideable)
		reviewed_note = (f" {reviewed} of them were verified or edited by staff and are only hidden with "
		                 f"`include_reviewed: True`." if reviewed else "")
		lines.append(f"**{len(hideable)} would be hidden or refused today** ({count_by_rule(hideable)}). Hide them "
		             f"all with `/staff hide_flagged` or one at a time with `/staff banvisibility`.{reviewed_note}")
	if review :
		lines.append(f"**{len(review)} would go to staff review today** ({count_by_rule(review)}). Look at these one "
		             f"by one or send them back to the review queue; `/staff hide_flagged` never hides them.")
	if settled :
		lines.append(f"{len(settled)} more review-term or PII hits are on bans staff already verified, edited or "
		             f"approved by hand; they are not counted (listed at the end of the file).")
	lines.append(preview(hideable + review))
	content = "ban_id | rule | server | reason\n"
	if hideable :
		content += "\n# Would be hidden or refused today\n" + "\n".join(_line(ban) for ban in hideable) + "\n"
	if review :
		content += "\n# Would go to staff review today\n" + "\n".join(_line(ban) for ban in review) + "\n"
	if settled :
		content += ("\n# Review hits staff already verified, edited or approved by hand (not counted)\n"
		            + "\n".join(_line(ban) for ban in settled) + "\n")
	return "\n".join(lines)[:2000], content


# ============================================================
async def send(bot) -> list[FlaggedBan] :
	"""Re-checks every approved, visible ban and reports the failures to the stats channel, with the
	staff buttons from view/buttons/recheckbuttons.py. Read-only: the buttons do the writing."""
	from view.buttons.recheckbuttons import RecheckActions
	flagged, scanned = await scan()
	logging.info(f"[ban re-check] {len(flagged)}/{scanned} shared bans fail the current ban rules.")
	for ban in flagged :
		# Ban id, rule and server only: the reason stays in the stats channel report, not in the logs.
		outcome = "would hide" if ban.action == HIDE else "needs review"
		logging.info(f"[ban re-check] {outcome} {ban.ban_id} | {ban.rule} | {ban.guild}")
	if not needs_review(flagged) and not any(ban.action == HIDE for ban in flagged) :
		return flagged

	channel = bot.get_channel(bot.STATSCHANNEL)
	if channel is None :
		try :
			channel = await bot.fetch_channel(bot.STATSCHANNEL)
		except discord.HTTPException as e :
			logging.warning(f"Ban re-check report skipped: the stats channel {bot.STATSCHANNEL} could not be found: {e}")
			return flagged
	message, content = build_report(flagged, scanned)
	await channel.send(message, file=discord.File(io.BytesIO(content.encode("utf-8")), "ban-recheck.txt"),
	                   view=RecheckActions())
	return flagged
