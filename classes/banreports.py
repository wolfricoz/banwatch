"""What links a stored /appeal report to its ban while the ban is checked (database.current.BanReports).

The states of a report, and who has to act:

  open       staff: nothing was requested, a staff member reads it (view/buttons/reportbuttons.py);
  waiting    the server: the ban is hidden until it adds evidence (classes/evidencerequest.py). Nothing for staff to do;
  review     staff: the ban is in the review queue, with the report shown next to it;
  handled    nobody: closed with an outcome, and the reporter was told.

A report in "review" is closed by the decision on the ban itself, and one in "waiting" when the server hides its ban
instead of adding evidence, so staff only use "Close report" for reports that never led to a request. Without
evidence the ban stays hidden and the report stays "waiting" until both expire together.

The reporter gets the outcome in a DM. It never names a staff member and never describes the evidence. The server is
told that the user disputes the ban when it is asked for evidence, never what the report says.
"""
import logging
import os
from datetime import timezone

import discord

from classes import staffcopies
from data.variables.messages import rights_notice
from database.transactions.BanReportTransactions import (BanReportTransactions, HANDLED, OPEN, REVIEW, WAITING)
from database.transactions.BanTransactions import BanTransactions
from resources.bans.ban_status import HIDDEN, REJECTED, SHARED

SERVER_BAN_STANDS = "This is about BanWatch only: your ban in the server itself still stands."

# What the reporter reads for each outcome in BanReportTransactions.OUTCOMES.
OUTCOME_MESSAGES = {
	"no_action"   : "BanWatch staff looked at your report and changed nothing about the ban.",
	"ban_edited"  : "BanWatch staff looked at your report and corrected the ban's reason or details.",
	"ban_hidden"  : "The ban stays hidden: other servers can't see it.",
	"ban_shared"  : "BanWatch staff checked the ban. Other servers can see the ban again.",
	"ban_revoked" : "BanWatch staff looked at your report and withdrew the ban from other servers.",
	"ban_lifted"  : "The server lifted your ban.",
}
HIDDEN_MESSAGE = ("The ban is now hidden from other servers while it is checked. It stays hidden unless the server "
                  "provides evidence and BanWatch staff approve it. You will get the outcome here.")


# ============================================================
async def tell_reporter(bot, report, message: str, ban_stands: bool = True) -> bool :
	"""DMs the reporter about their report. Returns False when it could not be delivered; never raises."""
	try :
		ban = BanTransactions().get(report.ban_id, override=True)
		server = getattr(getattr(ban, "guild", None), "name", None) or "the server"
		note = f"\n{SERVER_BAN_STANDS}" if ban_stands else ""
		embed = discord.Embed(title=f"Your report about your ban in {server}"[:256],
		                      description=f"{message}{note}\n\n{rights_notice}", color=discord.Color.blurple())
		user = bot.get_user(report.reporter_id) or await bot.fetch_user(report.reporter_id)
		await user.send(embed=embed)
		return True
	except discord.HTTPException as e :
		logging.info(f"Could not tell the reporter about report {report.id}: {e}")
	except Exception as e :
		logging.warning(f"Could not tell the reporter about report {report.id}: {e}", exc_info=True)
	return False


# ============================================================
async def tell_outcome(bot, report) -> bool :
	"""DMs the reporter the outcome of a closed report."""
	message = OUTCOME_MESSAGES.get(report.outcome)
	if message is None :
		return False
	return await tell_reporter(bot, report, message, ban_stands=report.outcome != "ban_lifted")


# ============================================================
async def close_all(bot, reports, outcome: str, handled_by: int | None, told: tuple = ()) -> int :
	"""Closes `reports` (all about one ban) with one outcome and tells each reporter once. told: the user ids that
	already heard this outcome. Returns how many closed."""
	told, closed = set(told), 0
	for report in reports :
		report = BanReportTransactions().close(report.id, outcome, handled_by)
		if report is None :
			continue
		closed += 1
		logging.info(f"Ban report {report.id} closed with its ban: {outcome}")
		if report.reporter_id not in told :
			told.add(report.reporter_id)
			await tell_outcome(bot, report)
	return closed


# ============================================================
def show_in_review(embed: discord.Embed, ban_id: int) -> None :
	"""Adds the ban's unhandled reports to its review-queue embed and moves them to "review", so the decision on the
	ban closes them (decided()). Staff channel only: the report text is never shown to the server."""
	reports = BanReportTransactions().get_unhandled(ban_id)
	if not reports :
		return
	newest = reports[-1]
	text = newest.reason or "No text"
	if len(text) > 850 :
		text = f"{text[:850]}…"
	if len(reports) > 1 :
		text += f"\n-# {len(reports) - 1} earlier report(s) about this ban are open too."
	text += "\n-# Your decision on this ban closes the report and tells the reporter the outcome."
	embed.add_field(name=f"⚠️ Reported by the banned user (report {newest.id})", value=text, inline=False)
	BanReportTransactions().set_status([report.id for report in reports], REVIEW)


# ============================================================
async def decided(bot, ban_id: int, staff_id: int, told: tuple = ()) -> int :
	"""Staff decided on a ban, in the review queue or with /staff banvisibility: closes the reports it was checked for,
	with what the ban now is. A report nobody read yet ("open") stays open. told: see close_all(). Returns how many
	reports were closed. Never raises: the decision itself must stand."""
	try :
		reports = [r for r in BanReportTransactions().get_unhandled(ban_id) if r.status != OPEN]
		if not reports :
			return 0
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None or ban.status not in (*SHARED, HIDDEN, REJECTED) :
			# Pending, or the question to the server is still open: nothing was decided yet.
			return 0
		return await close_all(bot, reports, "ban_shared" if ban.status in SHARED else "ban_hidden", staff_id, told)
	except Exception as e :
		logging.error(f"Could not close the reports of ban {ban_id} after the decision: {e}", exc_info=True)
		return 0


# ============================================================
async def server_hid(bot, ban_id: int) -> int :
	"""The server hid its ban instead of adding evidence: the ban stays hidden, so the reports about it are done.
	Closes them, tells the reporter, and leaves staff a note. Never raises."""
	try :
		reports = [r for r in BanReportTransactions().get_unhandled(ban_id) if r.status in (WAITING, REVIEW)]
		if not reports :
			return 0
		closed = await close_all(bot, reports, "ban_hidden", None)
		channel = bot.get_channel(int(os.getenv("BANS")))
		if channel is not None :
			await staffcopies.track(ban_id, await channel.send(
				f"The server hid ban `{ban_id}` itself instead of adding evidence. The report about it was closed "
				f"automatically; nothing to do."))
		return closed
	except Exception as e :
		logging.error(f"Could not close the reports of ban {ban_id} after the server hid it: {e}", exc_info=True)
		return 0


# ============================================================
def state_line(report) -> str :
	"""What a report is waiting for, for /staff reports."""
	if report.status == OPEN :
		return "**needs staff**: read the report"
	if report.status == REVIEW :
		return "**needs staff**: evidence added, the ban is in the review queue"
	if report.status == WAITING and report.request_sent_at is None :
		return "ban hidden, but the evidence request was **not delivered** to the server"
	if report.status == WAITING :
		sent = report.request_sent_at.replace(tzinfo=report.request_sent_at.tzinfo or timezone.utc)
		return f"ban hidden, waiting for the server since {discord.utils.format_dt(sent, 'd')}"
	return "closed" if report.status == HANDLED else report.status
