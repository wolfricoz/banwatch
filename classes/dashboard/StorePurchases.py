"""Premium bought in this bot's Discord store.

Discord sells the subscription and is the only one who knows whether it still runs. This module reads every running
one from Discord and sends the whole list to the dashboard, which keeps the premium date of each server for all our
bots. A purchase that is missing from the list has ended, so nothing is sent when Discord could not be read.

listeners/StorePurchases.py calls report() after a purchase, after a change, and every hour. Discord sends no event
when a subscription renews, so the hourly report is what keeps premium going.
"""
import asyncio
import logging
import os

import aiohttp
import discord

BOT = "banwatch"

# What each premium command does, for the reply in a server without premium. The key is the command's full name.
FEATURES = {
	"premium remove_deleted"  : "**Remove deleted accounts** clears deleted Discord accounts from your members and ban list, in one go or every day by itself.",
	"premium bot_trap_button" : "**The bot trap button** bans spam bots the moment they click it.",
	"premium bot_trap_role"   : "**The bot trap role** bans bots that grab every role they can.",
	"premium toggle_feature"  : "**Premium features** share your bans, unbans and warnings with your other servers, remove deleted accounts every day, or send you every ban in the network.",
	"premium server_group"    : "**Server groups** let one ban count in all your servers, and you choose which ones.",
	"premium ban_presets"     : "**Ban presets** put your own reasons on top of the ban menu. One preset is free, premium has no limit.",
	"premium search_bans"     : "**Search bans** finds every ban in your server with a certain word in the reason.",
	"premium copy_bans"       : "**Copy bans** brings the whole ban list of another server you own to this one.",
	"warnings punishments"    : "**Automatic punishments** time out, kick or ban a member who reaches the number of warnings you choose.",
	"ban"                     : "**Temporary bans** lift themselves after the number of days you choose, in all your servers.",
}
TRIAL = "Your first subscription on our website starts with a **30-day free trial**, and covers all our bots in this server."

# The dashboard passes the new dates on to every bot before it answers.
TIMEOUT = aiohttp.ClientTimeout(total=60)

_lock = asyncio.Lock()
# The id of the subscription people can buy now, or None when the store has none.
_for_sale: int | None = None


async def report(bot: discord.Client) -> bool :
	"""Sends every running purchase to the dashboard. Returns whether the dashboard took the list."""
	async with _lock :
		try :
			purchases = await _running(bot)
		except discord.HTTPException as e :
			logging.warning(f"Could not read the store purchases from Discord: {e}")
			return False
		if purchases is None :
			return False
		answer = await _send({"bot" : BOT, "application_id" : str(bot.application_id), "purchases" : purchases})
	if answer is None :
		return False
	for purchase in answer.get("paid_twice", []) :
		await _tell_buyer(bot, purchase)
	return True


async def _running(bot: discord.Client) -> list[dict] | None :
	"""The running server subscriptions, or None when the store doesn't have any subscription for servers."""
	global _for_sale
	skus = [sku for sku in await bot.fetch_skus()
	        if sku.type is discord.SKUType.subscription and sku.flags.guild_subscription]
	_for_sale = next((sku.id for sku in skus if sku.flags.available), None)
	if not skus :
		return None

	purchases = []
	# after: without it, Discord doesn't promise to start at the oldest one, and more than 100 would be cut off.
	async for entitlement in bot.entitlements(limit=None, after=discord.Object(id=0), skus=skus, exclude_ended=True) :
		if entitlement.guild_id is None or entitlement.deleted or entitlement.is_expired() :
			continue
		purchases.append({
			"id"       : str(entitlement.id),
			"guild_id" : str(entitlement.guild_id),
			"user_id"  : str(entitlement.user_id) if entitlement.user_id else None,
			"ends_at"  : entitlement.ends_at.isoformat() if entitlement.ends_at else None,
		})
	return purchases


async def _send(report_data: dict) -> dict | None :
	"""Posts the list to the dashboard. None when it didn't arrive; the next report tries again."""
	url, key = os.getenv("DASHBOARD_URL"), os.getenv("DASHBOARD_KEY")
	if not url or not key :
		logging.warning("DASHBOARD_URL or DASHBOARD_KEY is not set, so store purchases don't give premium.")
		return None
	headers = {"Authorization" : f"Bearer {key}", "Accept" : "application/json"}
	try :
		async with aiohttp.ClientSession() as session :
			async with session.post(f"{url.rstrip('/')}/api/premium/discord", headers=headers, json=report_data,
			                        timeout=TIMEOUT) as response :
				if response.status != 200 :
					logging.warning(f"The dashboard refused the store purchases: {response.status}")
					return None
				return await response.json()
	except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e :
		logging.warning(f"Could not send the store purchases to the dashboard: {type(e).__name__}")
		return None


async def _tell_buyer(bot: discord.Client, purchase: dict) -> None :
	"""Tells someone who bought premium for a server that already had it. Support hears it from the dashboard."""
	if not purchase.get("user_id") :
		return
	name = discord.utils.escape_markdown(purchase.get("server_name") or "your server")
	embed = discord.Embed(
		title="This server already had premium",
		description=f"Thank you for buying premium for **{name}**! It was already paid for, on our website or in the "
		            f"store of another bot of ours, so it is now paid for twice.\n\n"
		            f"You only need one of the two. You can cancel this one in Discord, under "
		            f"**User Settings > Subscriptions**. For a refund, ask Discord's support.",
		color=discord.Color.orange())
	try :
		user = await bot.fetch_user(int(purchase["user_id"]))
		await user.send(embed=embed)
	except discord.HTTPException as e :
		logging.info(f"Could not tell the buyer of purchase {purchase.get('id')} that it was paid for twice: {e}")


def premium_embed(command: str | None = None) -> discord.Embed :
	"""What a server without premium gets to see. command: the full name of the command they tried."""
	feature = FEATURES.get(command, "This command is only for premium servers.")
	return discord.Embed(title="Premium only", description=f"{feature}\n\n{TRIAL}", color=discord.Color.gold())


def premium_buttons(guild_id: int | None = None) -> discord.ui.View :
	"""The ways to get premium: Discord's own buy button when there is something for sale, and the dashboard: the
	server's own premium page when guild_id is given."""
	view = discord.ui.View(timeout=None)
	if _for_sale :
		view.add_item(discord.ui.Button(style=discord.ButtonStyle.premium, sku_id=_for_sale))
	url = os.getenv("DASHBOARD_URL") or ""
	if url.startswith(("http://", "https://")) :
		if guild_id :
			url = f"{url.rstrip('/')}/banwatch/{guild_id}/premium"
		view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Get premium on our website", url=url))
	return view
