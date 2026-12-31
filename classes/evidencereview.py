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
import time

import discord
from discord_py_utilities.messages import MAX_LENGTH, send_message

from classes import staffcopies
from database.current import Proof
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import (APPROVED, CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, REMOVAL, WAITING,
                                                     ProofTransactions)
from resources.bans import ban_status

# clear_unshared(): bans per run, and how long a ban that failed waits, so it can't keep others from their turn.
CLEAR_PER_RUN = 20
RETRY_SECONDS = 3600
_retry_at: dict[int, float] = {}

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
	original_gone = await staffcopies.delete_stored_evidence(bot, evidence)
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return
	if evidence.review_message_id :
		await staffcopies.delete_message(channel, evidence.review_message_id)
	note = "" if original_gone else (" The original could not be found or deleted: please check the evidence channel and "
	                                 "delete it by hand.")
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
async def post(bot, evidence: Proof, files: list | None = None) :
	"""Posts evidence that waits for a decision to the review queue. If this fails it is still on the website's queue, and
	the daily post tries again. Returns the message, or None without a channel."""
	from view.buttons.evidencereview import post_view
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		logging.error(f"Review channel not found; evidence {evidence.id} is only on the website's queue.")
		return None
	message = await channel.send(embed=review_embed(bot, evidence), view=post_view(evidence), files=files or [])
	await staffcopies.track(evidence.ban_id, message)
	ProofTransactions().set_messages(evidence.id, review_message_id=message.id)
	return message


# ============================================================
async def repost(bot, proof_id: int) -> None :
	"""Posts evidence that still waits for a decision again, for the daily post (classes/tasks.py), and deletes its
	previous post: only one post is recorded, so an older one would keep its buttons for good.

	Under the redaction lock: a picture replaced after this read it would otherwise be posted once more. One replaced
	later is no problem, as evidenceredaction.after_replace() deletes this post too."""
	from classes.evidenceredaction import file_lock
	async with file_lock :
		await _repost(bot, proof_id)


# ============================================================
async def _repost(bot, proof_id: int) -> None :
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None or evidence.status not in WAITING :
		return  # decided while this waited in the queue
	files = await _stored_files(bot, evidence)
	try :
		message = await post(bot, evidence, files)
	except discord.HTTPException as e :
		if not files :
			raise
		logging.warning(f"Could not post evidence {proof_id} with its files, trying without: {e}")
		message = await post(bot, evidence)
	if message is None :
		return
	if evidence.review_message_id :
		await staffcopies.delete_message(message.channel, evidence.review_message_id)
	current = ProofTransactions().get_one(proof_id)
	if current is None or current.status != evidence.status :
		# Decided on the previous post or the website while this one was sent.
		await staffcopies.delete_message(message.channel, message.id)


# ============================================================
async def _stored_files(bot, evidence: Proof) -> list[discord.File] :
	"""The files of the stored original. The links in the database expire, so a later post needs the files themselves."""
	if not evidence.stored_message_id or not evidence.get_attachments() :
		return []
	try :
		channel = await staffcopies.resolve_channel(bot, staffcopies.evidence_channel_id())
		if channel is None :
			return []
		stored = await channel.fetch_message(evidence.stored_message_id)
		return [await attachment.to_file() for attachment in stored.attachments]
	except discord.HTTPException as e :
		logging.warning(f"Could not read the files of evidence {evidence.id}: {e}")
		return []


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
	copies = evidence.get_thread_messages()
	failed = await delete_recorded(bot, evidence, forget) if copies else []
	# submitted_by is recorded for all evidence since approval was introduced, and that is always tracked.
	untracked = evidence.thread_messages is None and evidence.submitted_by is None and evidence.ban.message
	if not failed and not untracked :
		return
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is not None :
		await staffcopies.track(evidence.ban_id, await send_message(
			channel, f"Evidence `{evidence.id}` of ban `{evidence.ban_id}` is no longer public, but a copy may still be in "
			         f"the ban's thread: <#{evidence.ban.message}>. Please check it and delete the copy by hand."))


# ============================================================
async def delete_recorded(bot, evidence: Proof, forget: bool = True) -> list[list[int]] :
	"""Deletes the recorded thread copies and, with forget, their record. Returns the ones that are still there."""
	copies = evidence.get_thread_messages()
	failed = []
	for thread_id, message_id in copies :
		try :
			thread = await _thread(bot, thread_id)
		except discord.HTTPException as e :
			logging.warning(f"Could not reach thread {thread_id} of evidence {evidence.id}: {e}")
			failed.append([thread_id, message_id])
			continue
		if thread is not None and not await staffcopies.delete_message(thread, message_id) :
			failed.append([thread_id, message_id])
	if forget and (current := ProofTransactions().get_one(evidence.id)) :
		# Read again: a new copy may have been recorded while these were deleted.
		new = [copy for copy in current.get_thread_messages() if copy not in copies]
		ProofTransactions().set_messages(evidence.id, thread_messages=failed + new)
	return failed


# ============================================================
async def _thread(bot, thread_id: int) :
	"""The thread, or None when it no longer exists. Raises when Discord can't say, so nothing is forgotten by mistake."""
	return await staffcopies.find_channel(bot, thread_id)


# ============================================================
async def clear_unshared(bot, limit: int = CLEAR_PER_RUN) -> int :
	"""Takes evidence out of the threads of bans that other servers may no longer see: hidden, disputed, back in review,
	lifted, or about a minor. A task runs this every minute (modules/tasks.py), so it also covers changes made in bulk or
	on the website. The evidence itself stays. Approving the ban again puts it back in the thread (Bans.open_thread);
	after any other change that shares the ban again, marking the evidence public again does. Returns how many bans were cleared."""
	now = time.monotonic()
	for ban_id in [ban_id for ban_id, retry_at in _retry_at.items() if retry_at <= now] :
		del _retry_at[ban_id]
	cleared = 0
	for ban_id in ProofTransactions().get_bans_to_clear(limit, skip=list(_retry_at)) :
		try :
			done = await _clear_thread(bot, ban_id)
		except discord.HTTPException as e :
			logging.warning(f"Could not clear the evidence from the thread of ban {ban_id}: {e}")
			done = False
		if done :
			cleared += 1
		else :
			_retry_at[ban_id] = now + RETRY_SECONDS
	if cleared :
		logging.info(f"Took the evidence of {cleared} bans that are no longer shared out of their threads.")
	return cleared


# ============================================================
async def _clear_thread(bot, ban_id: int) -> bool :
	"""clear_unshared() for one ban. False when something is left."""
	done, unrecorded = True, []
	for evidence in ProofTransactions().get_to_clear(ban_id) :
		if evidence.get_thread_messages() :
			done = not await delete_recorded(bot, evidence) and done
		else :
			unrecorded.append(evidence)
	if unrecorded :
		thread = await _thread(bot, unrecorded[0].ban.message)
		if isinstance(thread, discord.Thread) and not await _delete_unrecorded(bot, thread, ban_id) :
			return False
		for evidence in unrecorded :
			ProofTransactions().set_messages(evidence.id, thread_messages=[])
	return done


# ============================================================
async def _delete_unrecorded(bot, thread, ban_id: int) -> bool :
	"""Deletes the evidence posts from before copies were recorded, by the way they start. Staff's own messages stay."""
	starts = (f"**{ban_id}**:", f"## __Proof for {ban_id}__", f"Ban ID {ban_id} has been updated with new evidence")
	done, continues = True, False
	async for message in thread.history(limit=None, oldest_first=True) :
		if message.author.id != bot.user.id :
			continue
		if not (message.content.startswith(starts) or continues) :
			continue
		# Long text went on in the next message, which has no recognisable start. Discord trims spaces, hence the margin.
		continues = len(message.content) >= MAX_LENGTH - 20
		done = await staffcopies.delete_message(thread, message.id) and done
	return done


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
