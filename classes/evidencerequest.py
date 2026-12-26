"""Hiding a ban until its server provides evidence, and asking the server for it.

Two ways in: "Inform Server" in the review queue (view/buttons/banapproval.py) and a /appeal report. A report starts
the request by itself when automatic() allows it; otherwise staff can start it with "Request evidence" on the report
(view/buttons/reportbuttons.py). The point of the automatic request is that staff don't have to contact the server for
each report: a server that stands by its ban adds the evidence, and only then is there something to review.

request() hides the ban first and then withdraws the copies in other servers, so a ban is never visible while the
question is open. Whatever goes wrong after that (no usable mod channel, BanWatch left the server, Discord refuses the
message, the server deletes the request), the ban stays hidden. Evidence added later, through the request or with
/evidence add, puts it in the review queue (classes/evidence.py).

A request that follows a report makes the ban "disputed", any other one "awaiting_evidence" (resources/bans/ban_status.py).
The server is told that the banned user disputes the ban, never what the report says.
"""
import logging

import discord

from classes import banreports, staffcopies
from classes.ban.ban_channel import UNSET, resolve_ban_channel, warn_missing_ban_channel
from classes.bans import Bans
from database.transactions.BanReportTransactions import BanReportTransactions, OPEN, REVIEW, WAITING
from database.transactions.BanTransactions import BanTransactions
from resources.bans.ban_status import (AWAITING_EVIDENCE, CONCEALED, DISPUTED, EVIDENCE_ASKED, EVIDENCE_REQUESTED, LIFTED,
                                       PENDING, REPORTED, VERIFIED)

# How the request to the server went.
SENT = "sent"
NO_CHANNEL = "no_channel"
LEFT = "left"
FAILED = "failed"

DELIVERY = {
	SENT       : "The server was asked for evidence.",
	NO_CHANNEL : "The server has no usable mod channel, so the evidence request could not be delivered. "
	             "The ban is still hidden.",
	LEFT       : "BanWatch is no longer in this server, so nobody could be asked. The ban is still hidden.",
	FAILED     : "The evidence request could not be delivered. The ban is still hidden.",
}

REPORT_APPROVER = "system: evidence requested after a report"
# What the server reads first when the request follows a report.
DISPUTED_NOTE = "The banned user disputes this ban. It is hidden from other servers while BanWatch checks it."
REPORT_REQUEST = "Please add evidence that supports the ban, using the button below or `/evidence add`."
# Discord allows 4000 characters of text in the whole request (EvidenceUI); this leaves room for its fixed text.
REQUEST_TEXT_LIMIT = 3000


# ============================================================
def not_shared(ban) -> bool :
	"""True when other servers can't see the ban because it, or its whole server, is hidden."""
	return ban.status in CONCEALED or bool(getattr(ban.guild, "hidden", False))


# ============================================================
def running(ban, reports) :
	"""The earlier report whose request is still open for this ban, or None. A new report joins it: the server isn't
	asked twice. A ban staff made visible again no longer counts as waiting."""
	for report in reversed(reports) :
		if (report.status == WAITING and ban.status == DISPUTED) or (
				report.status == REVIEW and ban.status in (PENDING, DISPUTED)) :
			return report
	return None


# ============================================================
def automatic(ban, reports) -> str | None :
	"""Why a new report must not hide this ban by itself, or None when it may. `reports`: the earlier ones.

	Without these limits anyone could hide any ban, including one whose evidence staff already checked."""
	if ban.status == LIFTED :
		return "the server already lifted this ban"
	if not_shared(ban) :
		return "other servers already can't see this ban"
	if ban.status == VERIFIED :
		return "staff verified this ban"
	if ban.proof :
		return "there is evidence on record"
	if any(report.status != OPEN for report in reports) :
		return "this ban was already checked after an earlier report"
	return None


# ============================================================
def staff_refusal(ban) -> str | None :
	"""Why "Request evidence" can't be used on this ban, or None. A request that is already open can be sent again."""
	if ban is None :
		return "This ban record is gone."
	if ban.status == LIFTED :
		return "The server already lifted this ban."
	if not_shared(ban) and ban.status not in EVIDENCE_REQUESTED :
		return "Other servers already can't see this ban, so there is nothing to hide while it is checked."
	return None


# ============================================================
async def request(bot, ban, message: str, approved_by: str, tell_reporter: bool = True) -> str | None :
	"""Hides the ban, withdraws its copies and asks its server for evidence with `message`.

	approved_by: who asked, for the status history. tell_reporter: DM the reporter of an open
	report that the ban is now hidden (the automatic request answers in the command instead).
	Returns how the request went (SENT, NO_CHANNEL, LEFT, FAILED), or None when the ban is gone and nothing was done."""
	ban_id = ban.ban_id
	reports = BanReportTransactions().get_unhandled(ban_id)
	disputed = bool(reports) or ban.status == DISPUTED
	if not BanTransactions().set_status(ban_id, DISPUTED if disputed else AWAITING_EVIDENCE, approved_by,
	                                    REPORTED if disputed else EVIDENCE_ASKED) :
		return None
	if disputed :
		message = f"{DISPUTED_NOTE} {message}"
	try :
		# No reason: the note it would post on each copy quotes the title, which names the user.
		await Bans().revoke_bans(bot, ban_id, None)
	except Exception as e :
		logging.error(f"Ban {ban_id} is hidden, but withdrawing its copies failed: {e}", exc_info=True)

	BanReportTransactions().set_status([report.id for report in reports], WAITING)
	try :
		result = await _ask_server(bot, ban, message)
	except Exception as e :
		logging.error(f"The evidence request for ban {ban_id} could not be delivered: {e}", exc_info=True)
		result = FAILED
	logging.info(f"Evidence request for ban {ban_id}: {result}")
	if result == SENT :
		BanReportTransactions().set_request_sent([report.id for report in reports])
	if tell_reporter :
		for report in reports :
			if report.status == OPEN :
				await banreports.tell_reporter(bot, report, banreports.HIDDEN_MESSAGE)
	return result


# ============================================================
async def _ask_server(bot, ban, message: str) -> str :
	# Lazy: EvidenceSubmission imports classes.evidence, which imports this package's bans module.
	from view.v2.EvidenceSubmission import EvidenceUI
	user = bot.get_user(ban.uid) or await bot.fetch_user(ban.uid)
	guild = bot.get_guild(ban.gid)
	await _post_denied(bot, ban, user, guild, message)
	if guild is None :
		return LEFT
	channel = await resolve_ban_channel(guild)
	if channel is None :
		await warn_missing_ban_channel(guild, problem=UNSET, source="evidence")
		return NO_CHANNEL
	message = message[:REQUEST_TEXT_LIMIT - 500]
	reason = (ban.reason or "No reason given")[:REQUEST_TEXT_LIMIT - len(message)]
	await EvidenceUI(user, guild, ban.ban_id, reason, staff_reason=message, review=True).send_embed(channel)
	return SENT


# ============================================================
async def _post_denied(bot, ban, user, guild, message: str) -> None :
	"""BanWatch's own record of the hide, in the staff denied channel. A failure must not stop the request."""
	channel = bot.get_channel(bot.DENIALCHANNEL)
	if channel is None :
		return
	server = f"{guild}({guild.owner})" if guild is not None else getattr(ban.guild, "name", ban.gid)
	embed = discord.Embed(title=f"{user} ({user.id}) was banned in {server}"[:256], description=f"{ban.reason}")
	embed.set_footer(text=f"Ban hidden until evidence is provided: {message}"[:2048])
	try :
		await staffcopies.track(ban.ban_id, await channel.send(embed=embed))
	except discord.HTTPException as e :
		logging.warning(f"Could not post the hide of ban {ban.ban_id} in the denied channel: {e}")
