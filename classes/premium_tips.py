"""Messages about premium in a server's mod channel: at a ban that premium could copy, a week after BanWatch joined, and
before a free trial ends.

All of them stop with /config toggles key:premium_tips. The first two only go to servers without premium, and an owner gets
at most one of those in TIP_EVERY, over all their servers together. The times are config rows, so a restart sends nothing
twice.
"""
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord_py_utilities.messages import send_message

from classes.access import AccessControl
from classes.ban import server_group
from classes.configdata import ConfigData
from classes.dashboard import StorePurchases
from data.config.mappings import Channels
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StatsTransactions import StatsTransactions

TOGGLE = "premium_tips"
OFF_HINT = f"-# Turn these messages off with `/config toggles key:{TOGGLE} action:disabled`"
TIP_AT = "PREMIUM_TIP_AT"
INTRO_AT = "PREMIUM_INTRO_AT"
TRIAL_ENDS = "PREMIUM_TRIAL_ENDS"
TRIAL_TOLD = "PREMIUM_TRIAL_TOLD"
# What premium did in a server, for the message before a trial ends.
BANS_SHARED = "PREMIUM_BANS_SHARED"
ACCOUNTS_REMOVED = "PREMIUM_ACCOUNTS_REMOVED"

TIP_EVERY = timedelta(days=30)
INTRO_AFTER = timedelta(days=7)
# Servers that joined longer ago get no welcome-week message, so the first run does not message every server.
INTRO_UNTIL = timedelta(days=14)
TRIAL_NOTICE = timedelta(days=3)
# From this many servers, Unlimited (every server of the owner for one price) is worth a mention.
UNLIMITED_FROM = 4


# ============================================================
def _now() -> int :
	return int(datetime.now(tz=timezone.utc).timestamp())


# ============================================================
def _number(guild_id: int, key: str) -> int :
	# get_key reads a stored "1" as True and "0" as False.
	value = ConfigData().get_key(guild_id, key, 0)
	return int(value) if isinstance(value, (bool, int)) else 0


# ============================================================
def _store(guild_id: int, key: str, value: int) -> None :
	ConfigData().add_key(guild_id, key, value, overwrite=True)


# ============================================================
def wanted(guild_id: int) -> bool :
	return ConfigData().get_toggle(guild_id, TOGGLE, default="ENABLED")


# ============================================================
def count(guild_id: int, key: str, amount: int) -> None :
	"""Adds to BANS_SHARED or ACCOUNTS_REMOVED. Never raises: a counter must not break what it counts."""
	if amount < 1 :
		return
	try :
		_store(guild_id, key, _number(guild_id, key) + amount)
	except Exception as e :
		logging.error(f"Could not count {key} for {guild_id}: {e}", exc_info=True)


# ============================================================
async def _send(guild: discord.Guild, title: str, text: str) -> bool :
	channel = await ConfigData().get_channel(guild, Channels.MOD_CHANNEL, optional=True)
	if channel is None :
		return False
	embed = discord.Embed(title=title, description=f"{text}\n\n{OFF_HINT}", color=discord.Color.gold())
	return await send_message(channel, embed=embed, view=StorePurchases.premium_buttons(guild.id),
	                          error_mode="ignore") is not None


# ============================================================
def _unlimited(servers: int) -> str :
	if servers < UNLIMITED_FROM :
		return ""
	return f"\n\nWith {servers} servers, look at **Premium Unlimited**: one price for all of them."


# ============================================================
def _tip_due(guild: discord.Guild, others: list[discord.Guild]) -> bool :
	since = _now() - int(TIP_EVERY.total_seconds())
	return all(_number(server.id, TIP_AT) <= since for server in (guild, *others))


# ============================================================
async def cross_ban_tip(bot, guild: discord.Guild) -> bool :
	"""After a ban in a server without premium whose owner has more servers. A queue task."""
	if AccessControl().is_premium(guild.id) or not wanted(guild.id) :
		return False
	others = server_group.owned_servers(bot, guild)
	if not others or not _tip_due(guild, others) :
		return False
	# Before sending: a mass ban queues many of these.
	_store(guild.id, TIP_AT, _now())
	one = len(others) == 1
	return await _send(
		guild, "This ban only counts here",
		f"BanWatch is also in {len(others)} other server{'' if one else 's'} of this server's owner. With premium, a ban "
		f"here can ban the user there too, and an unban can lift it again.\n\n{StorePurchases.TRIAL}"
		f"{_unlimited(len(others) + 1)}")


# ============================================================
async def _intro(bot, guild: discord.Guild) -> None :
	others = server_group.owned_servers(bot, guild)
	if not _tip_due(guild, others) :
		return
	_store(guild.id, TIP_AT, _now())
	_store(guild.id, INTRO_AT, _now())
	so_far = StatsTransactions().server_totals(guild.id)
	await _send(
		guild, "One week with BanWatch",
		f"So far in this server:\n"
		f"- **{so_far['bans']}** bans recorded, **{so_far['shared']}** of them shared with other servers\n"
		f"- **{so_far['warnings']}** warnings given\n\n"
		f"All of that stays free. Premium adds bans across all your servers, temporary bans, shared warnings, bot traps and "
		f"your own ban presets.\n\n{StorePurchases.TRIAL}{_unlimited(len(others) + 1)}")


# ============================================================
async def _trial_summary(guild: discord.Guild, ends: int) -> None :
	_store(guild.id, TRIAL_TOLD, ends)
	shared, removed = _number(guild.id, BANS_SHARED), _number(guild.id, ACCOUNTS_REMOVED)
	if shared or removed :
		done = (f"What premium did in this server:\n- **{shared}** bans made in your other servers\n"
		        f"- **{removed}** deleted accounts removed")
	else :
		done = ("You haven't used the biggest premium features yet. Before the trial ends, try `/premium toggle_feature` to "
		        "share bans with your other servers, or `/premium remove_deleted` to clean up deleted accounts.")
	await _send(guild, "Your premium trial ends soon",
	            f"The free trial ends <t:{ends}:D>. After that the subscription starts, unless it is cancelled on our "
	            f"website before then.\n\n{done}")


# ============================================================
def store_trial(guild_id: int, ends_at: str | None) -> None :
	"""What the dashboard says about a server's free trial: when it ends, or None when it has none."""
	try :
		ends = int(datetime.fromisoformat(ends_at).timestamp()) if ends_at else 0
	except ValueError :
		logging.warning(f"The dashboard sent an unreadable trial end for {guild_id}: {ends_at}")
		return
	if ends == _number(guild_id, TRIAL_ENDS) :
		return
	if ends :
		_store(guild_id, TRIAL_ENDS, ends)
	else :
		ConfigData().remove_key(guild_id, TRIAL_ENDS)


# ============================================================
async def send_due(bot) -> None :
	"""Daily: the messages a week after joining and before a trial ends. One server's failure never stops the others."""
	now = datetime.now(tz=timezone.utc)
	for guild_id in ServerTransactions().get_joined_between(now - INTRO_UNTIL, now - INTRO_AFTER) :
		guild = bot.get_guild(guild_id)
		if guild is None or AccessControl().is_premium(guild_id) or _number(guild_id, INTRO_AT) or not wanted(guild_id) :
			continue
		try :
			await _intro(bot, guild)
		except Exception as e :
			logging.error(f"The one-week message failed for {guild_id}: {e}", exc_info=True)

	for guild_id in AccessControl().premium :
		guild, ends = bot.get_guild(guild_id), _number(guild_id, TRIAL_ENDS)
		if guild is None or not ends or _number(guild_id, TRIAL_TOLD) == ends or not wanted(guild_id) :
			continue
		if not 0 < ends - _now() <= TRIAL_NOTICE.total_seconds() :
			continue
		try :
			await _trial_summary(guild, ends)
		except Exception as e :
			logging.error(f"The trial message failed for {guild_id}: {e}", exc_info=True)
