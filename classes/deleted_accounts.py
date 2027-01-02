"""Removing deleted Discord accounts from a server: lifting their bans, and kicking the ones that are still members.

Used by /premium remove_deleted and by the daily run (modules/tasks.py) for servers with premium and TOGGLE on.

The ban list is read right away, outside the queue, because a large one takes longer than a queue task may. The accounts
are then removed by one queue task per server that does one account and queues itself again. That way a server with
thousands of them never holds up the queue for the others, and the daily run stops as soon as premium or the setting ends.

on_member_unban handles each lifted ban like any other unban: the BanWatch record becomes `lifted`, and unban_sync lifts
its copies in the owner's other servers.
"""
import asyncio
import io
import logging
import re
from collections import deque
from dataclasses import dataclass, field

import discord
from discord_py_utilities.messages import send_message

from classes import premium_tips
from classes.access import AccessControl
from classes.ban.ban_channel import resolve_ban_channel
from classes.configdata import ConfigData
from classes.queue import queue

TOGGLE = "auto_remove_deleted"
DELETED_USER_RE = re.compile(r"^deleted_user_[0-9a-f]{11,14}$", re.IGNORECASE)
# The bot gets a moment for other work after this many bans or members.
BREATHE_EVERY = 250


@dataclass
class Cleanup :
	"""One clean-up of one server: what still has to be removed, and what was."""
	guild: discord.Guild
	# Where the command was used. None for the daily run, which reports in the mod channel.
	channel: discord.abc.Messageable | None = None
	# (is a ban, user)
	pending: deque = field(default_factory=deque)
	unbanned: list[str] = field(default_factory=list)
	kicked: list[str] = field(default_factory=list)
	failed: int = 0
	ban_list_denied: bool = False

	@property
	def automatic(self) -> bool :
		return self.channel is None

	@property
	def priority(self) -> int :
		return 0 if self.automatic else 1


# ============================================================
def is_deleted(user: discord.User | discord.Member) -> bool :
	"""Whether this is a deleted account. Strict on purpose: anyone can pick a name that looks like one."""
	if user.bot :
		return False
	if not (user.name == user.global_name or user.global_name is None) :
		return False
	if not DELETED_USER_RE.match(user.name) :
		return False
	return not user.avatar and not user.banner


# ============================================================
def enabled(guild_id: int) -> bool :
	"""Whether the daily run may clean this server now."""
	return AccessControl().is_premium(guild_id) and ConfigData().get_toggle(guild_id, TOGGLE)


# ============================================================
async def _find(cleanup: Cleanup) -> None :
	"""Fills cleanup.pending."""
	guild = cleanup.guild
	scanned = 0
	try :
		async for entry in guild.bans(limit=None) :
			scanned += 1
			if scanned % BREATHE_EVERY == 0 :
				await asyncio.sleep(0)
			if is_deleted(entry.user) :
				cleanup.pending.append((True, entry.user))
	except discord.Forbidden :
		logging.info(f"[deleted accounts] No permission to read the ban list of {guild.id}")
		cleanup.ban_list_denied = True

	# Without the permission every kick is a refused request, and Discord blocks bots that make too many of those.
	can_kick = guild.me is None or guild.me.guild_permissions.kick_members
	for number, member in enumerate(list(guild.members), start=1) :
		if number % BREATHE_EVERY == 0 :
			await asyncio.sleep(0)
		if not is_deleted(member) :
			continue
		if can_kick :
			cleanup.pending.append((False, member))
		else :
			cleanup.failed += 1


# ============================================================
async def _remove(cleanup: Cleanup, banned: bool, user: discord.User | discord.Member) -> None :
	guild = cleanup.guild
	try :
		if banned :
			await guild.unban(user, reason="Removing deleted account from ban list")
			cleanup.unbanned.append(f"{user.name}({user.id})")
		else :
			await guild.kick(user, reason="Removing deleted account from server")
			cleanup.kicked.append(f"{user.name}({user.id})")
		logging.info(f"[deleted accounts] {'Unbanned' if banned else 'Kicked'} {user.id} in {guild.id}")
	except discord.NotFound :
		logging.info(f"[deleted accounts] {user.id} was already gone from {guild.id}")
	except discord.HTTPException as e :
		cleanup.failed += 1
		logging.warning(f"[deleted accounts] Could not remove {user.id} from {guild.id}: {e}")


# ============================================================
async def _work(cleanup: Cleanup) -> None :
	"""Removes one account and queues itself for the next one, or reports when there is nothing left. A queue task."""
	if not cleanup.pending or (cleanup.automatic and not enabled(cleanup.guild.id)) :
		await _report(cleanup)
		return
	try :
		await _remove(cleanup, *cleanup.pending.popleft())
	finally :
		# Also after an unexpected error or the queue's timeout: one account must not end the clean-up.
		queue().add(_work(cleanup), cleanup.priority)


# ============================================================
def _summary(cleanup: Cleanup) -> str :
	unbanned, kicked = len(cleanup.unbanned), len(cleanup.kicked)
	if unbanned or kicked :
		lines = [f"🧹 **Deleted accounts removed**: {unbanned} from your ban list, {kicked} from your members."]
	else :
		lines = ["No deleted accounts were removed."]
	if cleanup.ban_list_denied :
		lines.append("⚠️ I can't read your ban list. I need the **Ban Members** permission.")
	if cleanup.failed :
		lines.append(f"⚠️ Not removed: {cleanup.failed}. I need the **Ban Members** and **Kick Members** permissions, and "
		             f"my role must be above theirs.")
	if cleanup.automatic :
		lines.append(f"-# This runs once a day. Turn it off with `/premium toggle_feature`, feature `{TOGGLE}`.")
	return "\n".join(lines)


# ============================================================
def _list_file(cleanup: Cleanup) -> discord.File :
	"""Made in memory: clean-ups of several servers can end at the same time."""
	lines = ["Removed the following deleted accounts from bans and kicks:", ""]
	for title, names in (("Banned Accounts Removed:", cleanup.unbanned), ("Kicked Members Removed:", cleanup.kicked)) :
		if names :
			lines += [title, *names, ""]
	return discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename="deleted_removal.txt")


# ============================================================
async def _report(cleanup: Cleanup) -> None :
	"""The command always gets an answer. The daily run only speaks when it removed something, in the mod channel."""
	guild = cleanup.guild
	removed = len(cleanup.unbanned) + len(cleanup.kicked)
	premium_tips.count(guild.id, premium_tips.ACCOUNTS_REMOVED, removed)
	channel = cleanup.channel
	if cleanup.automatic :
		logging.info(f"[deleted accounts] Daily run in {guild.id}: {removed} removed, {cleanup.failed} failed")
		if not removed :
			return
		channel = await resolve_ban_channel(guild)
		if channel is None :
			return
	# A message with a file fails as a whole without Attach Files.
	attach = removed and (guild.me is None or channel.permissions_for(guild.me).attach_files)
	await send_message(channel, _summary(cleanup), files=[_list_file(cleanup)] if attach else None,
	                   error_mode="ignore" if cleanup.automatic else "error")


# ============================================================
async def clean(guild: discord.Guild, channel: discord.abc.Messageable | None = None) -> None :
	"""Finds the deleted accounts of a server and queues their removal and the report.

	channel: where the command was used. Left out for the daily run."""
	cleanup = Cleanup(guild, channel)
	await _find(cleanup)
	if cleanup.automatic and not cleanup.pending :
		return
	queue().add(_work(cleanup), cleanup.priority)


# ============================================================
async def clean_all(bot) -> None :
	"""Daily: cleans every server with premium and the setting on. One server's failure never stops the others."""
	# The list is otherwise up to 12 hours old, and premium may have ended since.
	await asyncio.to_thread(AccessControl().reload_premium)
	for guild_id in list(AccessControl().premium) :
		try :
			if not enabled(guild_id) :
				continue
			guild = bot.get_guild(guild_id)
			if guild is None or guild.unavailable :
				logging.info(f"[deleted accounts] Server {guild_id} is not available, skipped")
				continue
			await clean(guild)
		except Exception as e :
			logging.error(f"Removing deleted accounts failed for {guild_id}: {e}", exc_info=True)
