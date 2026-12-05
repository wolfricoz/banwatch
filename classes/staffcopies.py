"""Banwatch's own copies of a ban in its staff channels, and how long they stay (compliance/04-dpia.md, action 8).

Two mechanisms, decided per channel:

  Deleted with the ban record (delete_copies), when the record is permanently deleted:
    - the approved channel: the ban's message (bans.message) and its thread, which has the same id;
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
from datetime import datetime, timedelta, timezone

import discord

from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions

PURGE_DAYS = 90
# Messages examined per channel per run. Messages older than 14 days are deleted one at a time (Discord only
# bulk-deletes recent ones), so a backlog is worked off over several days instead of in one long run.
PURGE_BATCH = 1000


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
async def _delete_message(channel, message_id: int) -> bool :
	try :
		await channel.get_partial_message(int(message_id)).delete()
		return True
	except discord.NotFound :
		return True  # already gone
	except (discord.Forbidden, discord.HTTPException) as e :
		logging.warning(f"Could not delete staff message {message_id}: {e}")
		return False


# ============================================================
async def _resolve_channel(bot, channel_id: int) :
	channel = bot.get_channel(int(channel_id))
	if channel is None :
		try :
			channel = await bot.fetch_channel(int(channel_id))
		except (discord.NotFound, discord.Forbidden, discord.HTTPException) :
			return None
	return channel


# ============================================================
async def delete_copies(bot, ban_id: int, approved_message_id: int | None = None) -> int :
	"""Deletes every Banwatch staff-channel copy of a ban: the approved-channel message and its thread, and the
	recorded review-queue and denied posts. Call it before the ban row is permanently deleted, since the row holds
	the approved message id. Returns how many messages or threads were deleted."""
	deleted = 0
	if approved_message_id :
		thread = await _resolve_channel(bot, approved_message_id)
		if isinstance(thread, discord.Thread) :
			try :
				await thread.delete()
				deleted += 1
			except (discord.Forbidden, discord.HTTPException) as e :
				logging.warning(f"Could not delete the thread of ban {ban_id}: {e}")
		approved = await _resolve_channel(bot, bot.APPROVALCHANNEL)
		if approved is not None and await _delete_message(approved, approved_message_id) :
			deleted += 1
	for row in StaffChannelMessageTransactions().get_by_ban_id(ban_id) :
		channel = await _resolve_channel(bot, row.channel_id)
		if channel is not None and await _delete_message(channel, row.message_id) :
			deleted += 1
	StaffChannelMessageTransactions().delete_by_ban_id(ban_id)
	logging.info(f"Deleted {deleted} staff-channel copies of ban {ban_id}")
	return deleted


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
	channel = await _resolve_channel(bot, channel_id)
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
