"""The developer's channels in the support server.

DEV (#status) is readable by anyone in the support server, so it only gets notices without personal data:
the server count, start-ups. Anything naming a user, a server or its owner goes to AUDIT, a staff-only
channel: server joins and leaves, blacklist leaves and error reports. With AUDIT unset those notices are
logged and dropped; they never fall back to DEV.

bot.get_channel only reads the cache, which can be missing the channel (right after a reconnect, for
instance), so these helpers fall back to the API and never raise.
"""
import logging

import discord


# ============================================================
async def _get_channel(bot, channel_id: int | None, label: str) -> discord.abc.Messageable | None :
	if not channel_id :
		logging.warning(f"{label} channel is not set in main.env")
		return None
	channel = bot.get_channel(channel_id)
	if channel is not None :
		return channel
	try :
		return await bot.fetch_channel(channel_id)
	except (discord.HTTPException, discord.InvalidData) as e :
		logging.warning(f"{label} channel {channel_id} is unavailable: {e}")
		return None


# ============================================================
async def _notify(channel_getter, bot, label: str, text: str, file: discord.File | None = None) -> None :
	try :
		channel = await channel_getter(bot)
		if channel is None :
			logging.info(f"{label} notice not delivered: {text}")
			return
		if file is None :
			await channel.send(text)
		else :
			await channel.send(text, file=file)
	except Exception as e :
		logging.warning(f"{label} notice failed ({e}): {text}")


# ============================================================
async def get_dev_channel(bot) -> discord.abc.Messageable | None :
	"""The public DEV (#status) channel from the cache, else from the API. None when it can't be reached."""
	return await _get_channel(bot, getattr(bot, "DEV", None), "DEV")


# ============================================================
async def get_audit_channel(bot) -> discord.abc.Messageable | None :
	"""The staff-only AUDIT channel from the cache, else from the API. None when unset or unreachable."""
	return await _get_channel(bot, getattr(bot, "AUDIT", None), "AUDIT")


# ============================================================
async def notify_dev(bot, text: str) -> None :
	"""Posts a notice in the public DEV channel. Never put user, server or owner details in it."""
	await _notify(get_dev_channel, bot, "DEV", text)


# ============================================================
async def notify_audit(bot, text: str, file: discord.File | None = None) -> None :
	"""Posts a notice with personal data in the staff-only AUDIT channel. Logged, not raised, on failure."""
	await _notify(get_audit_channel, bot, "AUDIT", text, file)
