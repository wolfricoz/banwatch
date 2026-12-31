"""Decisions on a ban that are made on the website, or on the review post of its evidence (view/buttons/evidencereview.py).

They do what the buttons do (view/buttons/banapproval.py): approve and share, approve with reviewed evidence (verify),
or hide, with or without asking the server for evidence. The queue holds pending bans, and disputed ones whose server
added evidence: a decision on those also closes the report. The ban's open review posts lose their buttons afterwards.

Evidence can also be about a ban that is already shared. From its evidence post staff can verify or hide that ban too
(evidence_refusal, decide_from_evidence); the website has its Bans page for that.
"""
import logging

import discord

from classes import banreports, staffcopies
from classes.bans import Bans
from classes.configdata import ConfigData
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from resources.bans import ban_status

APPROVE = "approve"
VERIFY = "verify"
HIDE = "hide"
ACTIONS = (APPROVE, VERIFY, HIDE)

# Bans whose decision is being carried out. A ban stays in review in the database until its broadcast is queued, so two
# quick decisions would otherwise share it twice. Only touched on the bot's event loop.
_in_progress: set[int] = set()


# ============================================================
def refusal(bot, ban, action: str) -> str | None :
	"""Why this decision can't be made, or None. Reads only, so the API can answer the staff member at once."""
	if ban is None or ban.status == ban_status.LIFTED :
		return "This ban no longer exists."
	if ban.ban_id in _in_progress or not BanTransactions().in_review(ban) :
		return "This ban was already handled, or waits for its server."
	if action == VERIFY and not ProofTransactions().count_approved(ban.ban_id) :
		return "This ban has no approved evidence. Review its evidence first."
	if action != HIDE and bot.get_guild(ban.gid) is None :
		return "BanWatch is no longer in this server, so the ban can't be shared. You can hide it."
	return None


# ============================================================
async def decide(bot, ban_id: int, action: str, staff_id: int, reason: str | None = None, inform: bool = False,
                 place: str = "website") -> bool :
	"""Carries out a decision. Checks again first: the ban may have been handled while this waited in the queue.

	reason and inform are for hiding: inform sends the server a request for evidence with the reason in it.
	place: where it was made, for the status history. Returns whether the decision was made."""
	ban = BanTransactions().get(ban_id, override=True)
	if why := refusal(bot, ban, action) :
		logging.warning(f"Decision {action} on ban {ban_id} by {staff_id} dropped: {why}")
		return False
	_in_progress.add(ban_id)
	try :
		staff = bot.get_user(staff_id) or await bot.fetch_user(staff_id)
		approver = BanTransactions.approver(staff, via=place)
		if action == HIDE :
			await _hide(bot, ban, approver, reason, inform)
		elif not await Bans().approve_ban(bot, ban, approver, verified=action == VERIFY, individual=True) :
			return False
		await banreports.decided(bot, ban_id, staff_id)
		await close_posts(bot, ban_id, f"action `{action}` was performed by {staff} on the {place}")
		return True
	finally :
		_in_progress.discard(ban_id)


# ============================================================
def evidence_refusal(bot, ban, action: str) -> str | None :
	"""Why staff can't verify or hide this ban from its evidence post, or None. Whether there is approved evidence is left
	to decide(): "Verify ban" approves the evidence first."""
	if ban is None or ban.status == ban_status.LIFTED :
		return "This ban no longer exists."
	if ban.status in ban_status.SHARED :
		return "This ban is already verified." if action == VERIFY and ban.status == ban_status.VERIFIED else None
	if ban.ban_id in _in_progress or not BanTransactions().in_review(ban) :
		return (f"This ban is {ban_status.LABELS[ban.status].lower()} and not in the review queue. Use `/staff banvisibility` "
		        f"to change that.")
	if action == VERIFY and bot.get_guild(ban.gid) is None :
		return "BanWatch is no longer in this server, so the ban can't be shared. You can hide it."
	return None


# ============================================================
async def decide_from_evidence(bot, ban_id: int, action: str, staff) -> bool :
	"""Verifies or hides a ban from its evidence post. A ban in review gets the decision of the review queue. A shared
	ban changes status without a new broadcast; hiding it also withdraws the copies in other servers."""
	ban = BanTransactions().get(ban_id, override=True)
	if why := evidence_refusal(bot, ban, action) :
		logging.warning(f"Decision {action} on ban {ban_id} by {staff.id} dropped: {why}")
		return False
	if ban.status not in ban_status.SHARED :
		return await decide(bot, ban_id, action, staff.id, place="evidence post")
	approver = BanTransactions.approver(staff, via="evidence post")
	if action == HIDE :
		# No reason: the note it would post on each copy names the user (see Bans.revoke_bans).
		done = await Bans().hide_and_revoke(bot, ban_id, None, approver) is not None
	else :
		done = bool(ProofTransactions().count_approved(ban_id) and BanTransactions().set_status(
			ban_id, ban_status.VERIFIED, approver, ban_status.VERIFICATION))
	if done :
		await banreports.decided(bot, ban_id, staff.id)
	return done


# ============================================================
async def _hide(bot, ban, approver: str, reason: str | None, inform: bool) -> None :
	"""Hides the ban, records it in the denied channel and, with inform, asks the server for evidence."""
	from view.v2.EvidenceSubmission import EvidenceUI
	BanTransactions().set_status(ban.ban_id, ban_status.REJECTED, approver, ban_status.DECIDED)
	user = bot.get_user(ban.uid)
	try :
		user = user or await bot.fetch_user(ban.uid)
	except discord.HTTPException as e :
		logging.warning(f"Ban {ban.ban_id} is hidden, but its user could not be fetched: {e}")
	guild = bot.get_guild(ban.gid)
	embed = discord.Embed(title=f"{user} ({ban.uid}) was banned in {guild}({getattr(guild, 'owner', None)})",
	                      description=ban.reason)
	embed.set_footer(text=f"Ban Hidden: {reason}" if reason else "Ban Hidden")
	denied = bot.get_channel(bot.DENIALCHANNEL)
	if denied is not None :
		await staffcopies.track(ban.ban_id, await denied.send(embed=embed))
	if not inform or guild is None or user is None :
		return
	channel = await ConfigData().get_channel(guild, "modchannel", optional=True)
	if channel is None :
		logging.info(f"Ban {ban.ban_id} is hidden; its server has no usable mod channel to inform.")
		return
	try :
		await EvidenceUI(user, guild, ban.ban_id, ban.reason, staff_reason=reason).send_embed(channel)
	except discord.HTTPException as e :
		logging.warning(f"Ban {ban.ban_id} is hidden, but its server could not be informed: {e}")


# ============================================================
async def close_posts(bot, ban_id: int, outcome: str) -> None :
	"""Takes the buttons off the ban's open review posts, so nobody decides twice and the age purge can delete them.
	Evidence posts of the same ban keep theirs: that evidence still waits for its own decision."""
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return
	for row in StaffChannelMessageTransactions().get_by_ban_id(ban_id) :
		if row.channel_id != channel.id :
			continue
		try :
			message = await channel.fetch_message(row.message_id)
			if not staffcopies.has_active_buttons(message) or _is_evidence_post(message) :
				continue
			embed = message.embeds[0] if message.embeds else discord.Embed()
			embed.set_footer(text=outcome)
			await message.edit(embed=embed, view=None)
		except discord.NotFound :
			continue
		except discord.HTTPException as e :
			logging.warning(f"Could not close review post {row.message_id} of ban {ban_id}: {e}")


# ============================================================
def _is_evidence_post(message) -> bool :
	return any((getattr(child, "custom_id", None) or "").startswith("evidence:")
	           for row in message.components for child in getattr(row, "children", []))
