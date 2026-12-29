"""Shared warnings (premium): moderators see the warnings a member got in the owner's other servers.

Set on the server that gives the warnings, like cross_ban: with shared_warnings on, its warnings can be read in the servers
of its group (classes/ban/server_group.py). They are read-only there and never count towards that server's punishments.
Nothing is copied, so a warning that is deleted, or a setting that is turned off, is gone everywhere at once.
"""
import discord
from discord.utils import escape_markdown, escape_mentions

from classes.access import AccessControl
from classes.ban import server_group
from classes.configdata import ConfigData
from database.current import Warnings
from database.transactions.WarningTransactions import WarningTransactions

KEY = "shared_warnings"


# ============================================================
def sources(bot, guild: discord.Guild) -> list[discord.Guild] :
	"""The servers whose warnings this server may read."""
	return [source for source in server_group.owned_servers(bot, guild)
	        if AccessControl().is_premium(source.id)
	        and ConfigData().get_toggle(source.id, KEY)
	        and guild.id not in server_group.excluded_ids(source.id)]


# ============================================================
def warnings_elsewhere(bot, guild: discord.Guild, user_id: int) -> list[tuple[str, list[Warnings]]] :
	"""Per server that has any: its name, and the user's warnings there."""
	found = []
	for source in sources(bot, guild) :
		warnings = WarningTransactions().get_all(user_id=user_id, guild_id=source.id)
		if warnings :
			found.append((escape_mentions(escape_markdown(source.name)), list(warnings)))
	return found


# ============================================================
def summary(elsewhere: list[tuple[str, list[Warnings]]]) -> str :
	total = sum(len(warnings) for _, warnings in elsewhere)
	servers = ", ".join(f"{name} ({len(warnings)})" for name, warnings in elsewhere)
	return f"{total} warning{'' if total == 1 else 's'} in this owner's other servers: {servers}"
