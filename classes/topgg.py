"""BanWatch's listing on top.gg.

Posts the server and shard count to the listing and builds the vote link. Only these two totals are sent,
never anything about a server or member. Everything here is off until TOPGG_TOKEN is set (the project token from
the listing's "Integrations & API" page), so test bots don't overwrite the live count.
"""
import asyncio
import logging
import os

import aiohttp

METRICS_URL = "https://top.gg/api/v1/projects/@me/metrics"


# ============================================================
def vote_url(bot) -> str | None :
	"""The bot's vote page, or None when top.gg isn't set up."""
	if not os.getenv("TOPGG_TOKEN") or not bot.application_id :
		return None
	return f"https://top.gg/bot/{bot.application_id}/vote"


# ============================================================
async def post_stats(bot) -> bool :
	"""Posts the server and shard count. A failed post is logged, not raised; returns whether it was accepted."""
	token = os.getenv("TOPGG_TOKEN")
	if not token :
		return False
	payload = {"server_count" : len(bot.guilds), "shard_count" : bot.shard_count or 1}
	try :
		async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session :
			async with session.patch(METRICS_URL, json=payload,
			                         headers={"Authorization" : f"Bearer {token}"}) as response :
				if response.status >= 300 :
					logging.warning(f"top.gg refused the stats ({response.status}): {(await response.text())[:300]}")
					return False
	except (aiohttp.ClientError, asyncio.TimeoutError) as e :
		logging.warning(f"Could not reach top.gg: {e!r}")
		return False
	logging.info(f"Posted stats to top.gg: {payload}")
	return True
