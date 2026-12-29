"""Server groups: the premium cross-ban and unban sync between servers of one owner.

A server's group is every other server BanWatch is in with the same owner, minus the ones the owner left out with
/premium server_group. Leaving out is stored, not joining: a server that never opened the menu keeps sharing with all
of them, as before the menu existed.

The group is read from Discord's own state (bot.guilds), not from the servers table: servers.owner_id is only refreshed
every 12 hours, so it misses new servers and keeps a transferred one. The owner is compared again right before every
ban and unban, because the whole basis for doing this automatically is that one owner applies their own decision to
their own servers (compliance/04-dpia.md, 5.5).

The unban sync only lifts a ban whose Discord reason says that this feature made it from that exact ban (copy_reason).
A server's own ban, and one its moderators made with a Cross-Ban button, stay.
"""
import logging

import discord
from discord.utils import escape_markdown, escape_mentions
from discord_py_utilities.messages import send_message

from classes.ban.ban_channel import resolve_ban_channel
from classes.configdata import ConfigData

EXCLUDED_KEY = "CROSS_BAN_EXCLUDED"
# config.value holds 1980 characters; an id takes at most 19, plus the comma.
MAX_EXCLUDED = 98
# Tells an automatic copy from a cross-ban a moderator made with a button, which has the same text before it.
GROUP_MARK = " (server group)"

NO_BAN_PERMISSION = "I need the Ban Members permission there"
ROLE_TOO_LOW = "their role is above mine there"
OWNER_CHANGED = "it no longer has the same owner"
DISCORD_ERROR = "Discord returned an error"


# ============================================================
def copy_reason(source: discord.Guild, user_id: int) -> str :
	"""The Discord ban reason of a copy. BanChecker reads the ban id from it (bans.cross_ban_id)."""
	return f"Cross-ban from {source.name} with ban id: {user_id + source.id}{GROUP_MARK}"


# ============================================================
def is_copy_of(reason: str | None, source: discord.Guild, user_id: int) -> bool :
	"""Whether a Discord ban reason is that of a copy of this very ban. The end is compared, not the server's name: it
	may have been renamed since."""
	return bool(reason) and reason.startswith("Cross-ban from ") \
		and reason.endswith(f" with ban id: {user_id + source.id}{GROUP_MARK}")


# ============================================================
def same_owner(source: discord.Guild, target: discord.Guild) -> bool :
	"""An unavailable server can have no owner_id; that never counts as a match."""
	return source.owner_id is not None and source.owner_id == target.owner_id


# ============================================================
def owned_servers(bot, source: discord.Guild) -> list[discord.Guild] :
	"""The other servers of the same owner, excluded ones included, by name."""
	return sorted((guild for guild in bot.guilds if guild.id != source.id and same_owner(source, guild)),
	              key=lambda guild : (guild.name or "").lower())


# ============================================================
def excluded_ids(guild_id: int) -> set[int] :
	# A single id comes back from get_key as an int.
	stored = str(ConfigData().get_key(guild_id, EXCLUDED_KEY, "") or "")
	return {int(part) for part in stored.split(",") if part.strip().isdigit()}


# ============================================================
def set_included(guild_id: int, shown: set[int], included: set[int]) -> set[int] :
	"""Stores a choice made for the servers in `shown`; what was stored for any other server stays.

	:return: every excluded id, as stored."""
	kept = excluded_ids(guild_id) - shown
	# This choice first: if the column is full, old entries for servers that are not in the menu go.
	stored = (sorted(shown - included) + sorted(kept))[:MAX_EXCLUDED]
	if stored :
		ConfigData().add_key(guild_id, EXCLUDED_KEY, ",".join(map(str, stored)), overwrite=True)
	else :
		ConfigData().remove_key(guild_id, EXCLUDED_KEY)
	return set(stored)


# ============================================================
def group_servers(bot, source: discord.Guild) -> list[discord.Guild] :
	excluded = excluded_ids(source.id)
	return [guild for guild in owned_servers(bot, source) if guild.id not in excluded]


# ============================================================
async def _ban_in(target: discord.Guild, source: discord.Guild, user) -> str | None :
	"""Bans the user in one server.

	:return: None when banned, "" when they already were, or why it failed."""
	if not same_owner(source, target) :
		return OWNER_CHANGED
	try :
		# Discord accepts a second ban without a word, so ask first: the summary should say what changed.
		await target.fetch_ban(user)
		return ""
	except discord.NotFound :
		pass
	except discord.Forbidden :
		return NO_BAN_PERMISSION
	try :
		await target.ban(user, reason=copy_reason(source, user.id), delete_message_days=0)
	except discord.Forbidden :
		return ROLE_TOO_LOW
	return None


# ============================================================
async def _unban_in(target: discord.Guild, source: discord.Guild, user) -> str | None :
	"""Lifts the copy of the source server's ban in one server.

	:return: None when lifted, "" when there is no copy to lift, or why it failed."""
	if not same_owner(source, target) :
		return OWNER_CHANGED
	try :
		ban = await target.fetch_ban(user)
	except discord.NotFound :
		return ""
	except discord.Forbidden :
		return NO_BAN_PERMISSION
	if not is_copy_of(ban.reason, source, user.id) :
		return ""
	try :
		await target.unban(user, reason=f"Unbanned in {source.name}{GROUP_MARK}")
	except discord.NotFound :
		return ""
	except discord.Forbidden :
		return NO_BAN_PERMISSION
	return None


# ============================================================
async def _for_each(action, bot, source: discord.Guild, user) -> tuple[list[str], list[str], list[str]] :
	"""Runs action in every server of the group. One server's failure never stops the others.

	:return: the names of the servers where it was done, where there was nothing to do, and where it failed (and why)."""
	done, unchanged, failed = [], [], []
	for target in group_servers(bot, source) :
		try :
			problem = await action(target, source, user)
		except Exception as e :
			logging.error(f"Server group: {action.__name__} failed for {user.id} in {target.id}: {e}", exc_info=True)
			problem = DISCORD_ERROR
		name = escape_mentions(escape_markdown(target.name))
		if problem is None :
			logging.info(f"Server group: {action.__name__} done for {user.id} in {target.id}")
			done.append(name)
		elif problem == "" :
			unchanged.append(name)
		else :
			logging.warning(f"Server group: {action.__name__} not done for {user.id} in {target.id}: {problem}")
			failed.append(f"{name}: {problem}")
	return done, unchanged, failed


# ============================================================
async def _report(source: discord.Guild, title: str, sections: list[tuple[str, list[str]]]) -> None :
	"""Names the user, so mod channel or nowhere."""
	channel = await resolve_ban_channel(source)
	if channel is None :
		return
	lines = [f"**{title}**"]
	for label, names in sections :
		if names :
			lines.append(f"{label} ({len(names)}):")
			lines.extend(f"- {name}" for name in names)
	await send_message(channel, "\n".join(lines), error_mode="ignore")


# ============================================================
def _label(user) -> str :
	return f"{escape_mentions(escape_markdown(str(user)))} ({user.id})"


# ============================================================
async def share_ban(bot, source: discord.Guild, user) -> None :
	"""Bans the user in the rest of the group, then posts what happened. A queue task."""
	# premium_tips reads the group from this module.
	from classes import premium_tips
	banned, already, failed = await _for_each(_ban_in, bot, source, user)
	premium_tips.count(source.id, premium_tips.BANS_SHARED, len(banned))
	if banned or already or failed :
		await _report(source, f"Cross-ban of {_label(user)}",
		              [("✅ Banned", banned), ("➖ Already banned", already), ("⚠️ Not banned", failed)])


# ============================================================
async def share_unban(bot, source: discord.Guild, user) -> None :
	"""Lifts the copies of the ban that was just lifted, then posts what happened. A queue task."""
	lifted, _, failed = await _for_each(_unban_in, bot, source, user)
	# Nothing to do is the normal case for a ban that was never copied: no message for that.
	if lifted or failed :
		await _report(source, f"Unban sync for {_label(user)}",
		              [("✅ Unbanned", lifted), ("⚠️ Could not check or unban", failed)])
