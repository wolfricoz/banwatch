"""Tells the dashboard about premium bought in the bot's Discord store (classes/dashboard/StorePurchases.py)."""
import logging

import discord
from discord.ext import tasks
from discord.ext.commands import Bot, Cog

from classes.dashboard import StorePurchases


class StorePurchaseListener(Cog) :

	def __init__(self, bot: Bot) :
		self.bot = bot
		self.report_purchases.start()

	def cog_unload(self) :
		self.report_purchases.cancel()

	@Cog.listener("on_entitlement_create")
	@Cog.listener("on_entitlement_update")
	@Cog.listener("on_entitlement_delete")
	async def on_entitlement(self, entitlement: discord.Entitlement) :
		"""Bought, ended or refunded. The whole list is sent each time, so a missed event does no harm."""
		await StorePurchases.report(self.bot)

	@tasks.loop(hours=1)
	async def report_purchases(self) :
		"""The first time right after start-up, which also catches what happened while the bot was off."""
		try :
			await StorePurchases.report(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; the next run tries again.
			logging.error(f"Reporting the store purchases failed: {e}", exc_info=True)

	@report_purchases.before_loop
	async def before_report_purchases(self) :
		await self.bot.wait_until_ready()


async def setup(bot: Bot) :
	await bot.add_cog(StorePurchaseListener(bot))
