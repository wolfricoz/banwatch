"""Temporary bans (premium): /ban with a number of days, lifted by a task in modules/tasks.py.

A temporary ban is always hidden from other communities: it is over before it could help them. With cross_ban on it is
copied to the owner's server group, and those copies are lifted with it, whether unban_sync is on or not.

The Discord ban reason ends with the end date (mark). It is compared right before the unban: if someone lifted the ban and
banned the user again while the bot was offline, that new ban has another reason and stays.

Premium is needed to make a temporary ban, not to end one: a server whose premium ran out still gets its bans lifted.
"""
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.utils import escape_markdown, escape_mentions
from discord_py_utilities.bans import ban_user
from discord_py_utilities.messages import send_message

from classes.ban import server_group
from classes.bans import Bans
from classes.configdata import ConfigData
from classes.queue import queue
from data.config.mappings import Channels
from database.transactions.TempBanTransactions import TempBanTransactions

HIDDEN = "[hidden]"
MAX_DAYS = 365
# Discord's limit for a ban reason.
MAX_REASON = 512
# A ban we never got to lift, because the bot left the server, is forgotten after this long.
KEEP_OVERDUE = timedelta(days=30)


# ============================================================
def utc(moment: datetime) -> datetime :
	"""Expiry dates are stored in UTC; the MySQL test database returns them without a time zone."""
	return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# ============================================================
def mark(expires_at: datetime) -> str :
	return f" (temporary ban until {utc(expires_at).astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC)"


# ============================================================
async def ban(interaction: discord.Interaction, user: discord.User, reason: str, days: int, inform: bool = True,
              clean: bool = False) -> bool :
	"""Bans the user until `days` days from now. Returns whether it did."""
	guild = interaction.guild
	try :
		await guild.fetch_ban(user)
		# Discord keeps the old ban and its reason, and lifting that one later would end a permanent ban.
		await send_message(interaction.channel, f"{user.mention} is already banned. Unban them first to make it temporary.")
		return False
	except discord.NotFound :
		pass

	# Whole seconds: a database that rounds could otherwise store another minute than the one in the ban reason.
	expires_at = (datetime.now(tz=timezone.utc) + timedelta(days=days)).replace(microsecond=0)
	end = mark(expires_at)
	reason = reason[:MAX_REASON - len(HIDDEN) - len(end)] + end
	# Stored first: if the bot stops halfway, the ban still ends. A row without its ban does no harm.
	TempBanTransactions().add(user.id, guild.id, expires_at)
	banned = False
	try :
		await ban_user(interaction, user, HIDDEN, reason, inform=False, clean=clean, ban_class=Bans())
		# ban_user refuses some users (yourself, the owner) with only a message, so ask Discord.
		await guild.fetch_ban(user)
		banned = True
	except discord.NotFound :
		return False
	finally :
		if not banned :
			TempBanTransactions().remove(user.id, guild.id)

	if inform :
		try :
			await user.send(f"You have been banned from {guild.name} for `{reason}`. "
			                f"The ban ends {discord.utils.format_dt(expires_at, 'R')}.")
		except discord.HTTPException :
			logging.info(f"Could not tell {user.id} about their temporary ban in {guild.id}")
	if ConfigData().get_toggle(guild.id, "cross_ban") :
		queue().add(server_group.share_ban(interaction.client, guild, user))
	return True


# ============================================================
async def _tell(guild: discord.Guild, text: str) -> None :
	"""Names the user, so mod channel or nowhere."""
	channel = await ConfigData().get_channel(guild, Channels.MOD_CHANNEL, optional=True)
	if channel is not None :
		await send_message(channel, text, error_mode="ignore")


# ============================================================
async def _end(bot, row) -> None :
	guild = bot.get_guild(row.guild_id)
	if guild is None :
		if utc(row.expires_at) < datetime.now(tz=timezone.utc) - KEEP_OVERDUE :
			TempBanTransactions().remove(row.user_id, row.guild_id)
		return
	user = discord.Object(id=row.user_id)
	name = f"user {row.user_id}"
	try :
		entry = await guild.fetch_ban(user)
		user, name = entry.user, f"{escape_mentions(escape_markdown(str(entry.user)))} ({row.user_id})"
		if not (entry.reason or "").endswith(mark(row.expires_at)) :
			logging.info(f"Temporary ban of {row.user_id} in {row.guild_id} was replaced by another ban, which stays")
			TempBanTransactions().remove(row.user_id, row.guild_id)
			return
		# on_member_unban does the rest: the ban record, this row and the copies in the server group.
		await guild.unban(user, reason="The temporary ban ended")
		logging.info(f"Temporary ban of {row.user_id} in {row.guild_id} ended")
		await _tell(guild, f"⏱️ The temporary ban of {name} has ended, they can join again.")
	except discord.NotFound :
		# Lifted while the bot was offline, so no unban event took care of the copies.
		TempBanTransactions().remove(row.user_id, row.guild_id)
		try :
			# The report names the user.
			user = await bot.fetch_user(row.user_id)
		except discord.HTTPException :
			pass
		queue().add(server_group.share_unban(bot, guild, user))
	except discord.Forbidden :
		TempBanTransactions().remove(row.user_id, row.guild_id)
		await _tell(guild, f"⚠️ The temporary ban of {name} has ended, but I can't lift it: I need the **Ban Members** "
		                   f"permission. Please unban them yourself.")


# ============================================================
async def end_expired(bot) -> None :
	"""Lifts every temporary ban that is over. One that fails is tried again on the next run."""
	for row in TempBanTransactions().expired(datetime.now(tz=timezone.utc)) :
		try :
			await _end(bot, row)
		except Exception as e :
			logging.error(f"Could not end the temporary ban of {row.user_id} in {row.guild_id}: {e}", exc_info=True)
