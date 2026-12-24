"""Banwatch's own copies of a ban in its staff channels, and how long they stay (compliance/04-dpia.md, action 8).

Two mechanisms, decided per channel:

  Deleted with the ban record (delete_copies), when the record is permanently deleted:
    - the approved channel: the ban's message (bans.message) and its thread, which has the same id;
    - the originals of its evidence, with their files, in the evidence channel (delete_stored_evidence);
    - review-queue and denied channel posts recorded in staff_channel_messages (track / send_tracked).
      Posts from before that table existed are not recorded; the review-queue purge removes those.

  Deleted by age (purge_channels), daily, Banwatch's own messages only (staff chat stays):
    - review queue (BANS): 90 days, except messages still waiting for a decision (active buttons);
    - stats channel: 90 days;
    - developer channel (DEV, public #status): 90 days;
    - audit channel (AUDIT, staff only: server joins/leaves, blacklist leaves, error reports): 90 days.
  The approved channel is never purged by age: it holds the evidence of live bans. The denied channel is not
  purged by age either (a decision recorded as an accepted risk in the DPIA).
"""
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import discord
from discord_py_utilities.messages import MAX_LENGTH

from database.current import Proof
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from resources.bans.ban_status import LIFTED

PURGE_DAYS = 90
# Messages examined per channel per run. Messages older than 14 days are deleted one at a time (Discord only
# bulk-deletes recent ones), so a backlog is worked off over several days instead of in one long run.
PURGE_BATCH = 1000
# Messages examined around the place where an unrecorded evidence post must be (Discord allows at most 101).
SEARCH_LIMIT = 100


# ============================================================
async def track(ban_id: int, message) -> None :
	"""Records a staff-channel message about `ban_id` so delete_copies can find it. Accepts None (a failed send)."""
	if message is None or ban_id is None :
		return
	try :
		StaffChannelMessageTransactions().add(int(ban_id), message.channel.id, message.id)
	except Exception as e :
		# Tracking must never break the post itself; the age purge is the backstop.
		logging.warning(f"Could not record staff message {getattr(message, 'id', None)} for ban {ban_id}: {e}")


# ============================================================
async def send_tracked(ban_id: int, send) :
	"""Awaits a send coroutine (send_message(...) or channel.send(...)), records the message, and returns it.
	Wraps sends handed to the queue, whose result would otherwise be lost."""
	message = await send
	await track(ban_id, message)
	return message


# ============================================================
async def delete_message(channel, message_id: int) -> bool :
	try :
		await channel.get_partial_message(int(message_id)).delete()
		return True
	except discord.NotFound :
		return True  # already gone
	except (discord.Forbidden, discord.HTTPException) as e :
		logging.warning(f"Could not delete staff message {message_id}: {e}")
		return False


# ============================================================
async def resolve_channel(bot, channel_id: int) :
	channel = bot.get_channel(int(channel_id))
	if channel is None :
		try :
			channel = await bot.fetch_channel(int(channel_id))
		except (discord.NotFound, discord.Forbidden, discord.HTTPException) :
			return None
	return channel


# ============================================================
async def delete_copies(bot, ban_id: int, approved_message_id: int | None = None) -> int :
	"""Deletes every Banwatch staff-channel copy of a ban: the approved-channel message and its thread, the originals of
	its evidence, and the recorded review-queue and denied posts. Call it before the ban row is permanently deleted,
	since the rows hold the message ids. Staff get a note about originals that could not be deleted.
	Returns how many messages, threads and evidence originals were deleted."""
	deleted = 0
	if approved_message_id :
		thread = await resolve_channel(bot, approved_message_id)
		if isinstance(thread, discord.Thread) :
			try :
				await thread.delete()
				deleted += 1
			except (discord.Forbidden, discord.HTTPException) as e :
				logging.warning(f"Could not delete the thread of ban {ban_id}: {e}")
		approved = await resolve_channel(bot, bot.APPROVALCHANNEL)
		if approved is not None and await delete_message(approved, approved_message_id) :
			deleted += 1
	left = []
	for evidence in ProofTransactions().get(ban_id=ban_id, staff=True) :
		if await delete_stored_evidence(bot, evidence) :
			deleted += 1
		else :
			left.append(evidence.id)
	for row in StaffChannelMessageTransactions().get_by_ban_id(ban_id) :
		channel = await resolve_channel(bot, row.channel_id)
		if channel is not None and await delete_message(channel, row.message_id) :
			deleted += 1
	StaffChannelMessageTransactions().delete_by_ban_id(ban_id)
	logging.info(f"Deleted {deleted} staff-channel copies of ban {ban_id}")
	if left :
		await _report_left_evidence(bot, ban_id, left)
	return deleted


# ============================================================
async def delete_lifted_copies(bot, ban_id: int) -> None :
	"""delete_copies() for the record of a lifted ban, which a new record of the same ban is about to replace."""
	ban = BanTransactions().get(ban_id, override=True)
	if ban is not None and ban.status == LIFTED :
		await delete_copies(bot, ban_id, ban.message)


# ============================================================
def evidence_channel_id() -> int :
	"""The staff channel that stores the original evidence."""
	return int(os.getenv("EVIDENCE"))


# ============================================================
async def delete_stored_evidence(bot, evidence: Proof) -> bool :
	"""Deletes the original of this evidence, with its files, from the evidence channel. False when it, or a part of it,
	was not found or could not be deleted."""
	channel = await resolve_channel(bot, evidence_channel_id())
	if channel is None :
		return False
	try :
		message_ids, complete = await _find_stored_evidence(bot, channel, evidence)
	except discord.HTTPException as e :
		logging.warning(f"Could not look for the original of evidence {evidence.id}: {e}")
		message_ids, complete = [evidence.stored_message_id] if evidence.stored_message_id else [], False
	results = [await delete_message(channel, message_id) for message_id in message_ids]
	return complete and all(results)


# ============================================================
async def _find_stored_evidence(bot, channel, evidence: Proof) -> tuple[list[int], bool] :
	"""The ids of the messages that hold the original, and whether that is all of them.

	Long text is posted as several messages of which only the last is recorded, and older evidence has no recorded message
	at all. Those are found by their exact text, close to the recorded message, to the upload of the files (attachment ids
	hold their time), or to the time the evidence was stored."""
	header = f"Evidence for {evidence.ban_id}:"
	text = evidence.proof if evidence.proof.startswith(header) else f"{header} \n```{evidence.proof}```"
	parts = [text[start :start + MAX_LENGTH].strip() for start in range(0, len(text), MAX_LENGTH)]
	stored = evidence.stored_message_id
	# Evidence without a submitter but with a message comes from /dev rebuild_evidence: one row per message.
	if stored and (len(parts) == 1 or evidence.submitted_by is None) :
		return [stored], True
	files = {int(file) for link in evidence.get_attachments()
	         for place, file in re.findall(r"/attachments/(\d+)/(\d+)/", link) if int(place) == channel.id}
	created = evidence.created_at if evidence.created_at.tzinfo else evidence.created_at.replace(tzinfo=timezone.utc)
	anchor = stored or min(files, default=None) or discord.utils.time_snowflake(created)
	found = [stored] if stored else []
	wanted = parts[:-1] if stored else parts
	nearby = [message async for message in channel.history(limit=SEARCH_LIMIT, around=discord.Object(anchor))
	          if message.author.id == bot.user.id and (not stored or message.id < stored)]
	nearby.sort(key=lambda message : abs(message.id - anchor))
	for part in wanted :
		for message in nearby :
			attached = {attachment.id for attachment in message.attachments}
			# Two pieces for one ban can have the same text, so the files must match too. Only a part of a longer text may
			# lack the files its evidence has.
			same_files = attached & files if attached else (not files or len(parts) > 1)
			if message.id not in found and message.content.strip() == part and same_files :
				found.append(message.id)
				break
	return found, len(found) == len(parts)


# ============================================================
async def _report_left_evidence(bot, ban_id: int, evidence_ids: list[int]) -> None :
	"""Tells staff which originals they have to delete by hand. A failure must not stop the removal of the ban."""
	names = ", ".join(f"`{evidence_id}`" for evidence_id in evidence_ids)
	logging.warning(f"The originals of evidence {names} of ban {ban_id} were not found or could not be deleted.")
	try :
		channel = await resolve_channel(bot, bot.BANCHANNEL)
		if channel is not None :
			await channel.send(f"Ban `{ban_id}` is removed, but the original of evidence {names} could not be found or deleted. "
			                   f"Please look for `Evidence for {ban_id}` in <#{evidence_channel_id()}> and delete what is "
			                   f"left by hand.")
	except discord.HTTPException as e :
		logging.warning(f"Could not tell staff about the evidence of ban {ban_id}: {e}")


# ============================================================
def has_active_buttons(message) -> bool :
	"""True while a review message still has a button that can be pressed, i.e. it waits for a decision."""
	for row in getattr(message, "components", None) or [] :
		for child in getattr(row, "children", None) or [] :
			if isinstance(child, discord.Button) and not child.disabled :
				return True
	return False


# ============================================================
def purge_targets(bot) -> list[tuple[int, bool]] :
	"""(channel id, keep messages awaiting a decision) for each channel purged by age."""
	targets = [(bot.BANCHANNEL, True), (bot.STATSCHANNEL, False), (bot.DEV, False)]
	audit = getattr(bot, "AUDIT", 0)
	if isinstance(audit, int) and audit :
		targets.append((audit, False))
	return targets


# ============================================================
async def purge_channel(bot, channel_id: int, keep_pending: bool, days: int = PURGE_DAYS) -> int :
	"""Deletes Banwatch's own messages older than `days` from one channel. Returns how many were deleted."""
	channel = await resolve_channel(bot, channel_id)
	if channel is None :
		logging.warning(f"Staff channel purge skipped: channel {channel_id} not found")
		return 0
	cutoff = datetime.now(tz=timezone.utc) - timedelta(days=days)

	def check(message) :
		return message.author.id == bot.user.id and not (keep_pending and has_active_buttons(message))

	try :
		deleted = await channel.purge(limit=PURGE_BATCH, before=cutoff, oldest_first=True, check=check,
		                              reason=f"Banwatch retention: bot messages older than {days} days")
	except (discord.Forbidden, discord.HTTPException) as e :
		logging.warning(f"Could not purge #{getattr(channel, 'name', channel_id)}: {e}")
		return 0
	StaffChannelMessageTransactions().delete_older_than(channel_id, cutoff)
	logging.info(f"Purged {len(deleted)} messages older than {days} days from #{getattr(channel, 'name', channel_id)}")
	return len(deleted)


# ============================================================
async def purge_channels(bot) -> int :
	"""The daily age purge over every channel in purge_targets(). Returns the total deleted."""
	total = 0
	for channel_id, keep_pending in purge_targets(bot) :
		total += await purge_channel(bot, channel_id, keep_pending)
	return total
