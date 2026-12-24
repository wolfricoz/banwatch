"""Staff approval of evidence, shared by the Discord buttons (view/buttons/evidencereview.py) and the website (api/).

Every new piece of evidence waits for a decision: a post in the review queue, and a row on the website's staff queue.
Staff mark it public, confidential or hidden (database/transactions/ProofTransactions.py says who sees which), or
delete it. The server that made the ban can ask for removal, which hides it from other servers until staff decide.

A decision has two halves. The database half (mark, delete, request_removal) runs at once and says whether it worked;
it needs no Discord, so the API may call it from its own thread. The Discord half (after_mark, after_delete,
after_removal_request) keeps the copies in step and belongs on the bot's queue.

Only public evidence of a shared ban goes into the ban's thread in the approved channel, because moderators of other
servers can read it there.
"""
import logging
import os

import discord
from discord_py_utilities.messages import send_message

from classes import staffcopies
from database.current import Proof
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import (APPROVED, CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, REMOVAL,
                                                     ProofTransactions)
from resources.bans import ban_status

LABELS = {
	PENDING      : "Waiting for approval",
	PUBLIC       : "Public",
	CONFIDENTIAL : "Confidential",
	HIDDEN       : "Hidden",
	REMOVAL      : "Pending removal",
}
EXPLANATIONS = {
	PENDING      : "Only the server that made the ban and BanWatch staff see it.",
	PUBLIC       : "Every server that can see the ban sees it.",
	CONFIDENTIAL : "Only the server that made the ban and BanWatch staff see it.",
	HIDDEN       : "Only BanWatch staff see it.",
	REMOVAL      : "Other servers don't see it. Staff delete it or keep it.",
}
CHANGED = "Someone else already changed this evidence. Look at it again before you decide."
GONE = "This evidence no longer exists."
NOT_THEIRS = "Evidence not found. Only the server that made the ban can ask for its evidence to be removed."
ALREADY_REQUESTED = "Removal of this evidence was already requested."
MESSAGE_LENGTH = 1900


# ============================================================
def describe(evidence: Proof) -> str :
	"""The evidence as text, the way it is shown in Discord."""
	attachments = '\n'.join(evidence.get_attachments())
	return (f"**{evidence.ban_id}**:"
	        f"\n**ban reason**: {evidence.ban.reason}"
	        f"\n**Provided Proof**: {evidence.proof}"
	        f"\n**attachments:**\n {attachments}")


# ============================================================
def removal_refusal(evidence: Proof | None, guild_id: int | None) -> str | None :
	"""Why a server may not ask for this evidence to be removed, or None. A server only learns about evidence it can
	see: hidden evidence and evidence about a minor get the same answer as evidence that does not exist."""
	if evidence is None or evidence.ban.gid != guild_id or evidence.ban.status == ban_status.LIFTED \
			or evidence.ban.minor_status is not None or evidence.status == HIDDEN :
		return NOT_THEIRS
	if evidence.status == REMOVAL :
		return ALREADY_REQUESTED
	return None


# ============================================================
def mark(proof_id: int, status: str, staff_id: int, expected: str) -> bool :
	"""The database half of a decision. False when the evidence is gone or was changed in the meantime."""
	done = ProofTransactions().mark(proof_id, status, staff_id, expected)
	if done :
		logging.info(f"Evidence {proof_id} marked {status} (was {expected}) by {staff_id}")
	return done


# ============================================================
def delete(proof_id: int, staff_id: int, expected: str) -> bool :
	"""The database half of a deletion. Read the evidence first: after_delete needs it to clean up Discord."""
	done = ProofTransactions().delete_expected(proof_id, expected)
	if done :
		logging.info(f"Evidence {proof_id} deleted (was {expected}) by {staff_id}")
	return done


# ============================================================
def request_removal(proof_id: int, user_id: int, expected: str) -> bool :
	"""The database half of a removal request: from here on other servers no longer see the evidence."""
	done = ProofTransactions().request_removal(proof_id, user_id, expected)
	if done :
		logging.info(f"Removal of evidence {proof_id} (was {expected}) requested by {user_id}")
	return done


# ============================================================
async def after_mark(bot, proof_id: int, staff: str) -> None :
	"""Brings Discord in line with the evidence's mark. `staff`: how the review post names who decided."""
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None :
		return
	if evidence.status not in APPROVED :
		# Someone asked for removal between the decision and this task; that request has its own post.
		return
	await close_post(bot, evidence, f"Marked {LABELS[evidence.status].lower()} by {staff}")
	if evidence.status == PUBLIC :
		await share_in_thread(bot, evidence)
	else :
		await remove_from_thread(bot, evidence)


# ============================================================
async def after_delete(bot, evidence: Proof, staff: str) -> None :
	"""Deletes the copies of deleted evidence: the ban's thread and the stored original with its files. The review post
	is deleted too, since it shows the evidence itself."""
	await remove_from_thread(bot, evidence, forget=False)
	if evidence.stored_message_id :
		channel = bot.get_channel(evidence_channel_id())
		if channel is not None :
			await staffcopies.delete_message(channel, evidence.stored_message_id)
	else :
		logging.info(f"Evidence {evidence.id} is from before its stored message was recorded; its files stay in the "
		             f"evidence channel until removed by hand.")
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return
	if evidence.review_message_id :
		await staffcopies.delete_message(channel, evidence.review_message_id)
	note = "" if evidence.stored_message_id else " Its files are still in the evidence channel: delete that post by hand."
	await staffcopies.track(evidence.ban_id, await send_message(
		channel, f"Evidence `{evidence.id}` of ban `{evidence.ban_id}` was deleted by {staff}.{note}"))


# ============================================================
async def after_removal_request(bot, proof_id: int) -> None :
	"""Takes the evidence out of the ban's thread and asks staff to decide."""
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None or evidence.status != REMOVAL :
		return
	await remove_from_thread(bot, evidence)
	await close_post(bot, evidence, "Replaced by a removal request")
	await post(bot, evidence)


# ============================================================
async def post(bot, evidence: Proof, files: list | None = None) -> None :
	"""Posts evidence that waits for a decision to the review queue. If this fails it is still on the website's queue."""
	from view.buttons.evidencereview import review_view
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		logging.error(f"Review channel not found; evidence {evidence.id} is only on the website's queue.")
		return
	message = await channel.send(embed=review_embed(bot, evidence), view=review_view(evidence), files=files or [])
	await staffcopies.track(evidence.ban_id, message)
	ProofTransactions().set_messages(evidence.id, review_message_id=message.id)


# ============================================================
def review_embed(bot, evidence: Proof) -> discord.Embed :
	"""What staff read before they decide."""
	ban = evidence.ban
	removal = evidence.status == REMOVAL
	embed = discord.Embed(title=f"{'Removal requested' if removal else 'New evidence'} for ban {evidence.ban_id}",
	                      description=evidence.proof[:4000] or "No text",
	                      color=discord.Color.orange() if removal else discord.Color.blurple())
	embed.add_field(name="Banned user", value=f"<@{ban.uid}> ({ban.uid})", inline=False)
	embed.add_field(name="Server", value=f"{bot.get_guild(ban.gid) or 'Unknown server'} ({ban.gid})", inline=False)
	embed.add_field(name="Ban reason", value=(ban.reason or "No reason")[:1000], inline=False)
	by = evidence.removal_requested_by if removal else evidence.submitted_by
	if by :
		embed.add_field(name="Requested by" if removal else "Submitted by", value=f"<@{by}> ({by})", inline=False)
	if links := evidence.get_attachments() :
		embed.add_field(name="Attachments", value='\n'.join(f"[File {i}]({link})" for i, link in enumerate(links, 1)
		                                                    )[:1024], inline=False)
	if ban.minor_status :
		embed.add_field(name="About a minor", value="Only BanWatch staff see this evidence, whatever you mark it.",
		                inline=False)
	if removal and ban.status == ban_status.VERIFIED and not ProofTransactions().count_approved(evidence.ban_id) :
		embed.add_field(name="Verified ban", value="This ban is verified and has no other approved evidence. If you "
		                                           "delete this, remove the verification too.", inline=False)
	embed.set_footer(text=f"Evidence {evidence.id} | {LABELS[evidence.status]}")
	return embed


# ============================================================
async def close_post(bot, evidence: Proof, outcome: str) -> None :
	"""Records the outcome on the open review post and takes its buttons away. The age purge keeps posts with working
	buttons, so a post left open would never be deleted (classes/staffcopies.py)."""
	if not evidence.review_message_id :
		return
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return
	try :
		message = await channel.fetch_message(evidence.review_message_id)
		embed = message.embeds[0] if message.embeds else discord.Embed(title=f"Evidence for ban {evidence.ban_id}")
		embed.set_footer(text=f"Evidence {evidence.id} | {outcome}"[:2048])
		await message.edit(embed=embed, view=None)
	except discord.NotFound :
		pass
	except discord.HTTPException as e :
		logging.warning(f"Could not close the review post of evidence {evidence.id}: {e}")
		return
	ProofTransactions().set_messages(evidence.id, review_message_id=None)


# ============================================================
async def share_in_thread(bot, evidence: Proof) -> None :
	"""Posts public evidence in the ban's thread in the approved channel, once per thread. Does nothing while the ban
	itself is not shared; Bans.open_thread posts it when the ban is."""
	if not ProofTransactions().is_shared(evidence.id) :
		return
	thread = await find_thread(bot, evidence.ban_id)
	if thread is None :
		logging.info(f"Ban {evidence.ban_id} has no post in the approved channel; evidence {evidence.id} is not posted.")
		return
	copies = evidence.get_thread_messages()
	if any(thread_id == thread.id for thread_id, _ in copies) :
		return
	ProofTransactions().set_messages(evidence.id, thread_messages=copies + await send_copy(thread, evidence))


# ============================================================
async def send_copy(thread, evidence: Proof) -> list[list[int]] :
	"""Sends the evidence to a thread, in as many messages as it takes; returns [[thread id, message id], ...]."""
	text = describe(evidence)
	sent = []
	for start in range(0, len(text), MESSAGE_LENGTH) :
		message = await thread.send(text[start :start + MESSAGE_LENGTH], allowed_mentions=discord.AllowedMentions.none())
		sent.append([thread.id, message.id])
	return sent


# ============================================================
async def remove_from_thread(bot, evidence: Proof, forget: bool = True) -> None :
	"""Deletes the recorded copies in the ban's thread. Copies from before they were recorded can't be found, so staff
	get a note when there may be one."""
	failed = []
	copies = evidence.get_thread_messages()
	for thread_id, message_id in copies :
		thread = await staffcopies.resolve_channel(bot, thread_id)
		if thread is not None and not await staffcopies.delete_message(thread, message_id) :
			failed.append([thread_id, message_id])
	if forget :
		ProofTransactions().set_messages(evidence.id, thread_messages=failed)
	# submitted_by is recorded for all evidence since approval was introduced, and that is always tracked.
	untracked = not copies and evidence.submitted_by is None and evidence.ban.message
	if not failed and not untracked :
		return
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is not None :
		await staffcopies.track(evidence.ban_id, await send_message(
			channel, f"Evidence `{evidence.id}` of ban `{evidence.ban_id}` is no longer public, but a copy may still be in "
			         f"the ban's thread: <#{evidence.ban.message}>. Please check it and delete the copy by hand."))


# ============================================================
async def find_thread(bot, ban_id: int) :
	"""The ban's thread in the approved channel, created when the post has none. None without a post."""
	ban = BanTransactions().get(ban_id, override=True)
	if ban is None or not ban.message :
		return None
	thread = await staffcopies.resolve_channel(bot, ban.message)
	if isinstance(thread, discord.Thread) :
		return thread
	approved = bot.get_channel(bot.APPROVALCHANNEL)
	if approved is None :
		return None
	try :
		return await (await approved.fetch_message(ban.message)).create_thread(name=f"Evidence for ban {ban_id}")
	except discord.HTTPException as e :
		logging.warning(f"Could not open the thread of ban {ban_id}: {e}")
		return None


# ============================================================
def evidence_channel_id() -> int :
	"""The staff channel that stores the original evidence."""
	return int(os.getenv("EVIDENCE"))
