import asyncio
import logging
from datetime import datetime, time, timezone

import discord
from discord.ext import commands, tasks

from classes.access import AccessControl
from classes import deleted_accounts, evidencereview, premium_tips, staffcopies, topgg
from classes.ban import recheck, redaction, retention, temp_ban
from classes.blacklist import blacklist_check
from classes.configdata import ConfigData
from classes.dashboard.Servers import Servers
from classes.queue import queue
from classes.support import quickleaves, weeklyreport
from classes.tasks import pending_bans
from database.transactions.ServerTransactions import ServerTransactions


class Tasks(commands.Cog) :
	def __init__(self, bot: commands.Bot) :
		self.bot = bot
		self.check_blacklist.start()
		self.check_active_servers.start()
		self.check_pending_bans.start()
		self.purge_bot_roles.start()
		self.clean_convict_bans.start()
		self.weekly_report.start()
		self.recheck_bans.start()
		self.purge_staff_channels.start()
		self.apply_retention.start()
		self.post_topgg_stats.start()
		self.clear_unshared_evidence.start()
		self.end_temporary_bans.start()
		self.send_premium_tips.start()
		self.remove_deleted_accounts.start()

	# ============================================================
	def cog_unload(self) :
		self.check_blacklist.cancel()
		self.check_active_servers.cancel()
		self.check_pending_bans.cancel()
		self.purge_bot_roles.cancel()
		self.clean_convict_bans.cancel()
		self.weekly_report.cancel()
		self.recheck_bans.cancel()
		self.purge_staff_channels.cancel()
		self.apply_retention.cancel()
		self.post_topgg_stats.cancel()
		self.clear_unshared_evidence.cancel()
		self.end_temporary_bans.cancel()
		self.send_premium_tips.cancel()
		self.remove_deleted_accounts.cancel()


	# ============================================================
	@tasks.loop(minutes=1)
	async def clear_unshared_evidence(self) :
		"""Every minute: takes evidence out of the threads of bans that are no longer shared."""
		try :
			await evidencereview.clear_unshared(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; the next run tries again.
			logging.error(f"Clearing evidence of unshared bans failed: {e}", exc_info=True)

	# ============================================================
	@clear_unshared_evidence.before_loop
	async def before_clear_unshared_evidence(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@tasks.loop(minutes=5)
	async def end_temporary_bans(self) :
		"""Every five minutes: lifts the temporary bans that are over."""
		try :
			await temp_ban.end_expired(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; the next run tries again.
			logging.error(f"Ending temporary bans failed: {e}", exc_info=True)

	# ============================================================
	@end_temporary_bans.before_loop
	async def before_end_temporary_bans(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@tasks.loop(time=time(hour=16, tzinfo=timezone.utc))
	async def send_premium_tips(self) :
		"""Daily: the premium messages a week after joining and before a free trial ends."""
		try :
			await premium_tips.send_due(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Sending the premium messages failed: {e}", exc_info=True)

	# ============================================================
	@send_premium_tips.before_loop
	async def before_send_premium_tips(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@tasks.loop(time=time(hour=17, tzinfo=timezone.utc))
	async def remove_deleted_accounts(self) :
		"""Daily: removes deleted accounts from premium servers that turned on auto_remove_deleted."""
		try :
			await deleted_accounts.clean_all(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Removing deleted accounts failed: {e}", exc_info=True)

	# ============================================================
	@remove_deleted_accounts.before_loop
	async def before_remove_deleted_accounts(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@tasks.loop(hours=1)
	async def check_blacklist(self) :
		if self.check_blacklist.current_loop == 0 :
			return
		logging.info("[blacklist check] Checking for blacklisted servers")
		for guild in self.bot.guilds :
			if guild.id == self.bot.SUPPORTGUILD :
				continue
			if await blacklist_check(guild, self.bot) :
				continue

	# ============================================================
	@tasks.loop(hours=24)
	async def check_pending_bans(self) :
		if self.check_pending_bans.current_loop == 0 :
			return
		await pending_bans(self.bot, limit=100)

	# ============================================================
	@check_pending_bans.before_loop
	async def before_check_pending_bans(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@check_blacklist.before_loop
	async def before_check_blacklist(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@tasks.loop(hours=12)
	async def check_active_servers(self) :
		logging.info(f"Checking active servers")
		guild_ids = ServerTransactions().get_all()
		for guild in self.bot.guilds :

			if guild.id in guild_ids :
				guild_ids.remove(guild.id)
				ServerTransactions().update(guild.id, owner=guild.owner.name, owner_id=guild.owner.id, member_count=guild.member_count, name=guild.name,  active=True)
				continue
			ServerTransactions().add(guild.id, guild.owner.name, guild.name, len(guild.members), "")
		for gid in guild_ids :
			ServerTransactions().update(gid,  active=False)
		guilds = ServerTransactions().get_all(id_only=False)
		servers = Servers()
		servers.skip = False
		guild_list= []
		for guild in guilds :
			guild_list.append(guild)
			if len(guild_list) >= 100  :
				queue().add(Servers().update_servers(guild_list), 0)
				guild_list.clear()
				await asyncio.sleep(0)
		else:
			queue().add(Servers().update_servers(guilds), 0)
			guild_list.clear()
		AccessControl().reload_premium()

	# ============================================================
	@tasks.loop(hours=1)
	async def purge_bot_roles(self) :
		# if self.purge_bot_roles.current_loop == 0 :
		# 	return
		logging.info(f"Purging bot roles from servers")
		for guild in AccessControl().premium :
			g = self.bot.get_guild(guild)
			if g is None :
				try :
					g = await self.bot.fetch_guild(guild)
				except (discord.NotFound, discord.Forbidden) :
					# Premium guild the bot is no longer in (BANWATCH-HK).
					g = None
			if g is None :
				logging.info(f"Could not fetch guild {guild}")
				continue
			role = g.get_role(ConfigData().get_key(guild, "trap_role", 0))
			# if not role:
			# 	role = await g.fetch_role(ConfigData().get_key(guild, "trap_role", 0))

			if role is None :
				logging.info(f"No trap role in {g.name}({g.id})")
				continue
			if role.is_default() :
				# Every member has @everyone: this would ban the whole server. The command refuses it too.
				logging.warning(f"The trap role in {g.name}({g.id}) is @everyone; skipped")
				continue
			for member in role.members :
				try:
						queue().add(g.ban(member, reason=f"User selected the bot role and has been removed."), 0)
						logging.info(f"Removed bot {member} from trap role in {g.name}({g.id})")
				except Exception as e :
					logging.warning(f"Failed to remove bot {member} from trap role in {g.name}({g.id}): {e}", exc_info=True)

	# ============================================================
	@tasks.loop(hours=24)
	async def clean_convict_bans(self):
		"""Daily backstop: rewrites stored reasons that match a "redact" flagged term (classes/ban/redaction.py).
		New bans with those terms are held for staff review before they are shared."""
		try :
			await redaction.redact_stored_reasons(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Redacting conviction language failed: {e}", exc_info=True)


	# ============================================================
	@tasks.loop(time=time(hour=12, tzinfo=timezone.utc))
	async def weekly_report(self) :
		"""Clears out expired join-leaver files daily, and posts the weekly stats report to the stats channel on Sundays."""
		try :
			removed = await asyncio.to_thread(quickleaves.prune)
			logging.info(f"Deleted {removed} expired join-leaver files")
			if datetime.now(tz=timezone.utc).weekday() == 6 :
				await weeklyreport.send(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Weekly report task failed: {e}", exc_info=True)

	# ============================================================
	@tasks.loop(time=time(hour=13, tzinfo=timezone.utc))
	async def recheck_bans(self) :
		"""Every Monday, re-checks the shared bans against the current ban rules and reports the ones
		that fail them to the stats channel. Report only: staff decide what gets hidden."""
		if datetime.now(tz=timezone.utc).weekday() != 0 :
			return
		try :
			await recheck.send(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; next week's run tries again.
			logging.error(f"Ban re-check task failed: {e}", exc_info=True)

	# ============================================================
	@tasks.loop(time=time(hour=14, tzinfo=timezone.utc))
	async def purge_staff_channels(self) :
		"""Daily: deletes Banwatch's own messages older than 90 days from the review-queue, stats and developer
		channels (classes/staffcopies.py, DPIA action 8). Review messages still awaiting a decision are kept."""
		try :
			await staffcopies.purge_channels(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Staff channel purge failed: {e}", exc_info=True)

	# ============================================================
	@tasks.loop(time=time(hour=15, tzinfo=timezone.utc))
	async def apply_retention(self) :
		"""Daily: removes bans past their retention period (classes/ban/retention.py, DPIA action 12). Deletes
		nothing until the operator has confirmed the first batch with /dev retention_confirm."""
		try :
			await retention.apply(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; tomorrow's run tries again.
			logging.error(f"Retention run failed: {e}", exc_info=True)

	# ============================================================
	@tasks.loop(hours=1)
	async def post_topgg_stats(self) :
		"""Posts the server count to top.gg. Hourly, as top.gg blocks a token for an hour when it is rate limited."""
		try :
			await topgg.post_stats(self.bot)
		except Exception as e :
			# A failing run must not stop the loop; the next run tries again.
			logging.error(f"Posting stats to top.gg failed: {e}", exc_info=True)

	# ============================================================
	@post_topgg_stats.before_loop
	async def before_post_topgg_stats(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@apply_retention.before_loop
	async def before_apply_retention(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@purge_staff_channels.before_loop
	async def before_purge_staff_channels(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@recheck_bans.before_loop
	async def before_recheck_bans(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@weekly_report.before_loop
	async def before_weekly_report(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@check_active_servers.before_loop
	async def before_check_active_servers(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@purge_bot_roles.before_loop
	async def before_purge_bot_roles(self) :
		await self.bot.wait_until_ready()

	# ============================================================
	@clean_convict_bans.before_loop
	async def before_clean_convict_bans(self) :
		await self.bot.wait_until_ready()


async def setup(bot) :
	await bot.add_cog(Tasks(bot))
