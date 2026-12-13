import asyncio
import io
import logging
import os
import re
from datetime import datetime
from typing import Coroutine

import discord
from discord import app_commands
from discord.app_commands import Choice
from discord.ext import commands
from discord.utils import get
from discord_py_utilities.messages import send_message, send_response

from classes import announcements
from classes.access import AccessControl
from classes.ban import migrated, retention
from classes.bans import Bans
from classes.configdata import ConfigData
from classes.configer import Configer
from classes.evidence import EvidenceController
from classes.queue import queue
from classes.support import subject_export, weeklyreport
from classes.tasks import pending_bans
from classes.tools.toolbox import Toolbox
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanTransactions import BanTransactions
from database.transactions.FlaggedTermsTransactions import FlaggedTermsTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffTransactions import StaffTransactions
from view.buttons.confirm import Confirm
from view.modals.inputmodal import send_modal
from view.v2.EvidenceSubmission import EvidenceUI

OWNER = int(os.getenv("OWNER"))
GUILD = int(os.getenv("GUILD"))

SUPPORT_GUILD = discord.Object(GUILD)


class DevTools(commands.GroupCog, name="dev") :
	"""
	Developer-only commands for bot maintenance, administration, and debugging.
	"""

	def __init__(self, bot: commands.Bot) :
		self.bot = bot

	# ============================================================
	async def inform_server(self, guild, banembed) :
		modchannel = await ConfigData().get_channel(guild, "modchannel", optional=True)
		await modchannel.send(embed=banembed)

	# ============================================================
	@app_commands.command(name="stats", description="[DEV] View BanWatch's operational statistics.")
	async def dev_stats(self, interaction: discord.Interaction) :
		"""
		[DEV] Displays operational statistics for the bot.

		**Permissions:**
		- `Developer`
		"""
		# await Bans().update(self.bot, override=True)
		stats = {
			"servers_total" : ServerTransactions().count(),
			"bans_total"    : BanTransactions().count(),
			"verified_bans" : BanTransactions().count(result_type="verified"),
			"deleted_bans"  : BanTransactions().count(result_type="deleted"),
			"hidden_bans"   : BanTransactions().count(result_type="hidden"),
			"available"     : BanTransactions().count(result_type="available"),
			"pre-banwatch"  : BanTransactions().count(result_type="prebanwatch"),
			"staff_total"   : len(StaffTransactions().get_all()),
			"bot status"    : self.bot.status,
			"latency"       : self.bot.latency,
			"queue-status"  : queue().status()
		}
		embed = discord.Embed(title="BanWatch's stats")
		for i, v in stats.items() :
			embed.add_field(name=i, value=v, inline=False)
		await send_response(interaction, "Here are the stats!", embed=embed, ephemeral=True)

	# ============================================================
	# @app_commands.command(name="loadflaggedterms",
	#                       description="[DEV] Loads the old watchlist config into the new flagged terms table.")
	# @AccessControl().check_access("dev")
	# async def update_flagged_terms(self, interaction: discord.Interaction) :
	# 	"""
	# 	[DEV] Migrates flagged terms from the old config to the new database table.
	#
	# 	**Permissions:**
	# 	- `Developer`
	# 	"""
	# 	checklist = await Configer.get_checklist()
	# 	for word in checklist :
	# 		try :
	# 			FlaggedTermsTransactions().add(term=word, action='review')
	# 		except Exception as e :
	# 			logging.warning(f"could not load {word} into flagged terms: {e}")
	#
	# 	await send_response(interaction,
	# 	                    f"Old watchlist flagged terms have been successfully loaded. loaded: ||{', '.join(checklist)}||")

	# ============================================================
	@app_commands.command(name="announce", description="[DEV] Sends an announcement to the mod channel of all servers.")
	@AccessControl().check_access("dev")
	async def announce(self, interaction: discord.Interaction) :
		"""
		[DEV] Sends an announcement to the designated mod channel of every server the bot is in. Servers that already got the same announcement today (in the mod channel, or the owner's DMs) are skipped, so a stopped run can be started again.

		**Permissions:**
		- `Developer`
		"""
		message = await send_modal(interaction, "What is the announcement?", "Announcement", 1700)
		if message is None :
			return
		bot = self.bot
		supportguild = bot.get_guild(bot.SUPPORTGUILD)
		support_invite = await Bans().create_invite(bot, supportguild)
		announcement = (f"{announcements.HEADER}"
		                f"\n{message}"
		                f"\n-# You can join our support server by [clicking here to join]({support_invite}). If you have any questions, errors or concerns, please open a ticket in the support server.")
		since = announcements.start_of_day()
		sent = skipped = failed = 0

		for guild in self.bot.guilds :
			channel = None
			try :
				channel = self.bot.get_channel(int(ConfigData().get_key(guild.id, "modchannel")))
			except Exception :
				pass
			done = await announcements.already_sent(channel, bot.user.id, message, since)
			if not done and guild.owner is not None :
				# The fallback when the mod channel failed last time. After a restart the DM channel isn't cached.
				try :
					owner_dm = guild.owner.dm_channel or await guild.owner.create_dm()
					done = await announcements.already_sent(owner_dm, bot.user.id, message, since)
				except Exception :
					pass
			if done :
				skipped += 1
				continue
			await asyncio.sleep(1)
			try :
				await channel.send(announcement)
				sent += 1
			except Exception as e :
				try :
					await guild.owner.send(
						f"BanWatch could not send the announcement to your modchannel in {guild.name}, please check the mod channel settings. You can setup your modchannel with: ```/Config change option:Mod channel channel:```")
					await guild.owner.send(announcement)
					sent += 1
				except Exception as e :
					failed += 1
					await interaction.channel.send(f"Error sending to {guild}({guild.owner}): {e}")
		await interaction.channel.send(f"Announcement done: sent to {sent} servers, skipped {skipped} that already "
		                               f"had it today, {failed} failed.")

	# ============================================================
	@app_commands.command(name="leave_server", description="[DEV] Forces the bot to leave a specified server.")
	@AccessControl().check_access("dev")
	async def leave_server(self, interaction: discord.Interaction, guildid: int) :
		"""
		[DEV] Makes the bot leave a server specified by its ID.

		**Permissions:**
		- `Developer`
		"""
		guild = self.bot.get_guild(guildid)
		if guild is None :
			return await send_response(interaction, "Guild not found")
		await guild.leave()
		await send_response(interaction, f"Left {guild}")

	# ============================================================
	@app_commands.command(name="blacklist_server", description="[DEV] Adds a server to the blacklist and leaves it.")
	@AccessControl().check_access("dev")
	async def blacklist_server(self, interaction: discord.Interaction, guildid: str) :
		"""
		[DEV] Adds a server to the blacklist, preventing future joins, and leaves it.

		**Permissions:**
		- `Developer`
		"""
		guildid = int(guildid)
		guild = self.bot.get_guild(guildid)
		await Configer.add_to_blacklist(guildid)
		await guild.leave()
		await send_response(interaction, f"Blacklisted {guild}")

	# ============================================================
	@app_commands.command(name="unblacklist_server", description="[DEV] Removes a server from the blacklist.")
	@AccessControl().check_access("dev")
	async def unblacklist_server(self, interaction: discord.Interaction, guildid: str) :
		"""
		[DEV] Removes a server from the blacklist.

		**Permissions:**
		- `Developer`
		"""
		guildid = int(guildid)
		await Configer.remove_from_blacklist(guildid)
		await send_response(interaction, f"Unblacklisted {guildid}")

	# ============================================================
	# blacklist user goes here
	@app_commands.command(name="blacklist_user",
	                      description="[DEV] Adds a user to the blacklist, blocking bot interaction.")
	@AccessControl().check_access("dev")
	async def blacklist_user(self, interaction: discord.Interaction, userid: str) :
		"""
		[DEV] Adds a user to the global blacklist, blocking all interactions with the bot.

		**Permissions:**
		- `Developer`
		"""
		userid = int(userid)
		await Configer.add_to_user_blacklist(userid)
		await send_response(interaction, f"Blacklisted {userid}")

	# ============================================================
	@app_commands.command(name="unblacklist_user", description="[DEV] Removes a user from the blacklist.")
	@AccessControl().check_access("dev")
	async def unblacklist_user(self, interaction: discord.Interaction, userid: str) :
		"""
		[DEV] Removes a user from the global blacklist.

		**Permissions:**
		- `Developer`
		"""
		userid = int(userid)
		await Configer.remove_from_user_blacklist(userid)
		await send_response(interaction, f"Unblacklisted {userid}")

	# ============================================================
	@app_commands.command(name="checklist",
	                      description="[DEV] Manage flagged terms for content moderation.")
	@app_commands.choices(operation=[
		Choice(name="add", value="add"),
		Choice(name="remove", value="remove"),
		Choice(name="list", value="list")
	], action=[
		Choice(name="review: hold the ban for staff review", value="review"),
		Choice(name="block: refuse the ban", value="block"),
		Choice(name="redact: conviction language, review + daily rewrite", value="redact"),
		Choice(name="countreview: review at 3+ matches", value="countreview"),
		Choice(name="countblock: refuse at 3+ matches", value="countblock"),
	])
	@app_commands.describe(action="What a match does (add only; default review)",
	                       regex="Treat the term as a regular expression, e.g. \\bword\\b (add only)")
	@AccessControl().check_access("dev")
	async def checklist(self, interaction: discord.Interaction, operation: Choice[str], word: str = None,
	                    action: Choice[str] = None, regex: bool = False) :
		"""
		[DEV] Manages the list of flagged terms for controversial content. When adding, `action` sets what a match
		does (default review) and `regex` treats the term as a regular expression.

		**Permissions:**
		- `Developer`
		"""
		if operation.value == "add" :
			if word is None :
				return await send_response(interaction, "Please provide a word to add")
			term_action = action.value if action else "review"
			if regex :
				try :
					re.compile(word)
				except re.error as e :
					return await send_response(interaction, f"That is not a valid regular expression: {e}",
					                           ephemeral=True)
			result = FlaggedTermsTransactions().add(term=word, action=term_action, regex=regex)
			if not result :
				return await send_response(interaction, f"Failed to add {word} to the checklist")
			return await send_response(interaction, f"Added {word} to the flagged terms list "
			                                        f"(action: {term_action}{', regex' if regex else ''})",
			                           ephemeral=True)

		if operation.value == "remove" :
			if word is None :
				return await send_response(interaction, "Please provide a word to remove")
			result = FlaggedTermsTransactions().delete(word)
			if not result :
				return await send_response(interaction, f"Failed to remove {word} from the checklist")
			return await send_response(interaction, f"Removed {word} from the checklist", ephemeral=True)

		if operation.value == "list" :
			await send_response(interaction, "Fetching flagged words", )
			flaggedWords = FlaggedTermsTransactions().get_all()
			result = ""
			for word in flaggedWords :
				# Inactive terms are listed too but skipped by ban vetting, so say which is which.
				result += f"Term: {word.term} Action: {word.action} Regex: {word.regex} Active: {word.active is not False}\n"

			with open('flaggedwords.txt', 'w') as file :
				file.write("All flagged words:\n")
				file.write(result)

			return await send_message(interaction.channel, "Here is a list of all flagged words:",
			                          files=[discord.File(file.name)])
		return None

	# ============================================================
	# @app_commands.command(name="backup", description="[DEV] Backs up ban and evidence channels to the backup server.")
	# @AccessControl().check_access("dev")
	# async def copy(self, interaction: discord.Interaction, evidence_only: bool = False) :
	# 	"""
	# 	[DEV] Backs up ban and evidence channels to a private backup server.
	#
	# 	**Permissions:**
	# 	- `Developer`
	# 	"""
	# 	await send_response(interaction, "Backup Started", ephemeral=True)
	# 	backup_server = self.bot.get_guild(int(os.getenv("BACKUP_SERVER")))
	# 	if not evidence_only :
	# 		ban_channel = self.bot.get_channel(int(os.getenv("APPROVED")))
	# 		evidence_channel = self.bot.get_channel(int(os.getenv("EVIDENCE")))
	# 		backupsection = get(backup_server.categories, name="backup")
	# 		if backupsection is None :
	# 			backupsection = await backup_server.create_category_channel("backup",
	# 			                                                            overwrites={
	# 				                                                            backup_server.default_role : discord.PermissionOverwrite(
	# 					                                                            read_messages=False)})
	#
	# 		pending_removal: list[Coroutine] = [channel.delete() for channel in backupsection.channels]
	#
	# 		# Instead of static channels, we will now make channels when the bot is ran.
	#
	# 		backupevidence = await backup_server.create_text_channel(f"evidence-{datetime.now().strftime('%m-%d-%Y')}",
	# 		                                                         category=backupsection)
	# 		ban_history = ban_channel.history(limit=None, oldest_first=True)
	# 		evidence_history = evidence_channel.history(limit=None, oldest_first=True)
	# 		bans = BanTransactions().get_all(override=True)
	# 		async for message in evidence_history :
	# 			if message.content.startswith("Evidence") is False :
	# 				continue
	# 			queue().add(self.backup_message(backupevidence, message), 0)
	#
	# 		for channel in pending_removal :
	# 			await channel
	# 		if evidence_only is True :
	# 			return
	# 		backupbans = await backup_server.create_text_channel(f"bans-{datetime.now().strftime('%m-%d-%Y')}",
	# 		                                                     category=backupsection)
	# 		async for message in ban_history :
	# 			if len(message.embeds) < 1 :
	# 				continue
	# 			queue().add(
	# 				self.backup_message(backupbans, message), 0)

	# ============================================================
	@app_commands.command(name="rebuild_evidence",
	                      description="[DEV] Rebuilds the evidence database from a channel's history.")
	@AccessControl().check_access("dev")
	async def rebuild_evidence(self, interaction: discord.Interaction, channel: discord.TextChannel, log: bool = False) :
		"""
		[DEV] Rebuilds the evidence database by scanning messages in a given channel.

		**Permissions:**
		- `Developer`
		"""
		await send_response(interaction, "Rebuilding evidence channel", ephemeral=True)
		async for message in channel.history(limit=None, oldest_first=True) :
			if len(message.embeds) == 0 :
				continue
			try :
				id = int(message.content.replace(":", "").split(" ")[2])
			except :
				logging.warning(f"Failed to extract id from {message.content}")
				continue
			ban = BanTransactions().get(id, override=True)
			if ban is None :
				continue
			try :
				match = re.search(r"```(.*?)```", message.content, flags=re.DOTALL).group(1)
				message.content = match
			except :
				logging.warning(f"Failed to extract message content from {message.content}")
				message.content = ""

			queue().add(
				EvidenceController.create_evidence_entry(ban.ban_id, message, interaction, int(ban.uid), log_evidence=log),
				priority=0)
		queue().add(send_message(interaction.channel, "Rebuilding evidence complete"), priority=0)

	# ============================================================
	@app_commands.command(name="rebuild_bans", description="[DEV] Rebuilds ban database entries from channel history.")
	@AccessControl().check_access("dev")
	async def rebuild_bans(self, interaction: discord.Interaction, channel: discord.TextChannel = None,
	                       only_messages: bool = False) :
		"""
		[DEV] Rebuilds the bans database by scanning messages in a channel or all server audit logs.

		**Permissions:**
		- `Developer`
		"""
		if channel is None :
			channel = self.bot.get_channel(int(os.getenv("BANS")))
		await send_response(interaction, f"Rebuilding bans channel", ephemeral=True)
		if only_messages is False :
			await self.find_ban_id(channel)
		logging.info("Rebuilding ban messages from all guilds")

		for guild in self.bot.guilds :
			queue().add(self.inspect_guild_messages(guild), 0)

		await interaction.followup.send(f"Rebuilding bans channel complete", ephemeral=True)

	# ============================================================
	async def inspect_guild_messages(self, g: discord.Guild) :
		logging.info(f"Rebuilding ban messages from guild: {g.name}")
		modchannel = await ConfigData().get_channel(g, "modchannel")
		if modchannel is None :
			logging.info(f"[rebuild ban] No mod channel set for guild {g.name}, skipping")
			return
		count = 0
		async for message in modchannel.history(limit=None, oldest_first=True) :
			if count % 50 == 0 :
				await asyncio.sleep(0)

			try :
				if message.author.id != self.bot.user.id :
					continue
				if message.content.startswith("Rebuilt") :
					queue().add(message.delete())

				# We search for ANY embed with a ban ID in the footer, and then add it to the BanMessages if it's missing
				if len(message.embeds) < 1 :
					continue
				embed = message.embeds[0]
				try :
					match = re.search(r'ban ID: (\d+)', embed.footer.text)
				except AttributeError :
					match = None
				if not match :
					continue
				ban_id = int(match.group(1))
				ban = BanTransactions().get(ban_id, override=True)
				if ban is None :
					logging.warning(
						f"[rebuild ban] Ban ID {ban_id} not found in database, deleting message {message.id} in guild {g.name}")
					queue().add(message.delete(), 0)
					continue
				logging.info(f"[rebuild ban] Adding ban message {message.id} for ban ID {ban_id} in guild {g.name}")
				BanMessageTransactions().add_ban_message(ban_id, g.id, message.id)
				count += 1
			except Exception as e :
				logging.warning(f"Error processing message {message.id} in guild {g.name}: {e}", exc_info=True)
		logging.info(f"Rebuilt {count} ban messages for guild {g.name}")

	# ============================================================
	@app_commands.command(name="stats_report",
	                      description="[DEV] Posts the weekly stats report for the last 7 days to the stats channel now.")
	@AccessControl().check_access("dev")
	async def stats_report(self, interaction: discord.Interaction) :
		"""
		[DEV] Posts the weekly developer stats report now, covering the last 7 days, instead of waiting for Sunday.

		**Permissions:**
		- `Developer`
		"""
		await send_response(interaction, "Building the weekly stats report.", ephemeral=True)
		sent = await weeklyreport.send(self.bot)
		await interaction.followup.send(f"Report posted to <#{self.bot.STATSCHANNEL}>." if sent else
		                                "The report could not be posted, check the logs.", ephemeral=True)

	# ============================================================
	@app_commands.command(name="testban", description="[DEV] Unbans and re-bans the test account in the current server.")
	@AccessControl().check_access("dev")
	async def testban(self, interaction: discord.Interaction, checklist: bool = True) :
		"""
		[DEV] Unbans and re-bans the test account for testing purposes.

		**Permissions:**
		- `Developer`
		"""
		user = self.bot.get_user(474365489670389771)
		if not user :
			try :
				user = await self.bot.fetch_user(474365489670389771)
			except Exception as e :
				await send_message(interaction.channel, f"Failed to fetch test account with reason: {e}")
				return
		try :
			await interaction.guild.unban(user)
		except Exception as e :
			await send_message(interaction.channel, f"Failed to unban test account with reason: {e}")
			pass
		try :
			await interaction.guild.ban(user,
			                            reason=f"{'Test Ban that is longer than four words' if checklist else 'dev ban that is longer than four words'}")
		except AttributeError :
			user = await self.bot.fetch_user(474365489670389771)
			await interaction.guild.ban(user,
			                            reason=f"{'Test Ban that is longer than four words' if checklist else 'dev ban that is longer than four words'}")
		# if checklist :
		# 	ui = EvidenceUI(user, interaction.guild, interaction.guild.id + user.id,
		# 	                reason="Test Ban that is longer than four words")
		# 	await ui.send_embed(interaction.channel)

		await send_response(interaction, "Test ban complete", ephemeral=True)

	# ============================================================
	@app_commands.command(name="pendingbans", description="[DEV] Manually triggers a check for all pending bans.")
	@AccessControl().check_access("dev")
	async def pendingbans(self, interaction: discord.Interaction, limit: int = None) :
		"""
		[DEV] Manually triggers the background task to check for pending bans.

		**Permissions:**
		- `Developer`
		"""
		await pending_bans(self.bot, limit=limit)
		await send_response(interaction, "Checking for pending bans", ephemeral=True)

	# ============================================================
	@app_commands.command(name="refreshbans",
	                      description="[DEV] Manually triggers a refresh of all bans from all servers.")
	@AccessControl().check_access("dev")
	async def refreshbans(self, interaction: discord.Interaction) :
		"""
		[DEV] Manually triggers a refresh of all bans from all connected servers.

		**Permissions:**
		- `Developer`
		"""
		await Bans().update(self.bot, override=True)
		await send_response(interaction, "Bans refresh queued", ephemeral=True)

	# ============================================================
	@app_commands.command(name="add_staff", description="[DEV] Adds a user to the BanWatch staff team.")
	@app_commands.choices(role=[Choice(name=x, value=x.lower()) for x in ["Dev", "Rep"]])
	async def add_staff(self, interaction: discord.Interaction, user: discord.User, role: Choice[str]) :
		"""
		[DEV] Adds a user to the BanWatch staff with a specified role.

		**Permissions:**
		- `Bot Owner`
		"""
		if interaction.user.id != int(os.getenv("OWNER")) :
			return await send_response(interaction, "You do not have permission to add staff members")
		StaffTransactions().add(user.id, role.value)
		await send_response(interaction, f"Staff member {user.mention} successfully added as a `{role.name}`!")
		AccessControl().reload()

	# ============================================================
	@app_commands.command(name="stop", description="[DEV] Shuts down the bot. Only the bot owner can use this.")
	async def quit(self, interaction: discord.Interaction) :
		"""
		[DEV] Shuts down the bot.

		**Permissions:**
		- `Bot Owner`
		"""
		if interaction.user.id != int(os.getenv("OWNER")) :
			return await send_response(interaction, "You do not have permission to add staff members")
		await send_response(interaction, "Shutting down", ephemeral=True)
		await self.bot.close()
		quit(0)

	# ============================================================
	@app_commands.command(name="remove_staff", description="[DEV] Removes a staff member from the BanWatch team.")
	@AccessControl().check_access("dev")
	async def remove_staff(self, interaction: discord.Interaction, user: discord.User) :
		"""
		[DEV] Removes a user from the BanWatch staff.

		**Permissions:**
		- `Developer`
		"""
		StaffTransactions().delete(user.id)
		await send_response(interaction, f"Staff member {user.mention} successfully removed!")
		AccessControl().reload()

	# ============================================================
	@app_commands.command(name="test_config",
	                      description="[DEV] Tests if the configuration and channel retrieval are working.")
	@AccessControl().check_access("dev")
	async def test_config(self, interaction: discord.Interaction) :
		"""
		[DEV] Tests the server configuration and channel retrieval.

		**Permissions:**
		- `Developer`
		"""
		await send_response(interaction, "Starting test.", ephemeral=True)
		try :
			config = ConfigData().get_key(interaction.guild.id, "modchannel")
		except Exception as e :
			logging.error(e, exc_info=True)
			config = None
		if config is None :
			await send_message(interaction.channel, "Failed to retrieve channel")
			return
		await send_message(interaction.channel, "successfully tested Config, no errors found")

	# ============================================================
	@app_commands.command(name="reload_access", description="[DEV] Reloads the access control lists from the database.")
	@AccessControl().check_access("dev")
	async def reload_access(self, interaction: discord.Interaction) :
		"""
		[DEV] Reloads the access control lists (staff, blacklists) from the database.

		**Permissions:**
		- `Developer`
		"""
		AccessControl().reload()
		await send_response(interaction, "Access control reloaded.", ephemeral=True)

	# ============================================================
	@app_commands.command(name="inspect_queue",
	                      description="[DEV] Looks at the current state of the task queue for debugging purposes.")
	@AccessControl().check_access("dev")
	async def inspect_queue(self, interaction: discord.Interaction, guild: str = None) :
		"""
		[DEV] Inspects the current state of the task queue for debugging.

		**Permissions:**
		- `Developer`
		"""
		queue_data = queue().export_queue()
		queue_text = "Current Queue items:"
		for item, amount in queue_data.items() :
			queue_text += f"\n- Task: {item}, Count: {amount} eta: {amount * 0.4} seconds"

		await send_response(interaction, queue_text, ephemeral=True)

	# @app_commands.command(name="set_audit_message",
	#                       description="[DEV] sets date override for bans affected by the audit to show these were inspected.")
	# @AccessControl().check_access("dev")
	# async def set_audit_message(self, interaction: discord.Interaction, days: int) :
	# 	"""
	# 	[DEV] sets date override for bans affected by the audit to show these were inspected.
	# 	"""
	# 	await interaction.response.defer(ephemeral=True)
	# 	channel = self.bot.get_channel(int(os.getenv("APPROVED")))
	#
	# 	from datetime import timedelta
	# 	import re
	#
	# 	cutoff = discord.utils.utcnow() - timedelta(days=days)
	# 	updated_count = 0
	# 	processed_count = 0
	#
	# 	async for message in channel.history(limit=None, oldest_first=True, after=cutoff) :
	# 		processed_count += 1
	#
	# 		# Provide a status update every 500 messages
	# 		if processed_count % 500 == 0 :
	# 			await interaction.edit_original_response(
	# 				content=f"Processing... Checked {processed_count} messages, updated {updated_count} bans so far."
	# 			)
	#
	# 		if not message.embeds :
	# 			continue
	# 		embed = message.embeds[0]
	# 		if not embed.footer or not embed.footer.text :
	# 			continue
	#
	# 		match = re.search(r'ban ID: (\d+)', embed.footer.text, re.IGNORECASE)
	# 		if not match :
	# 			match = re.search(r'ID: (\d+)', embed.footer.text, re.IGNORECASE)
	#
	# 		if match :
	# 			try :
	# 				ban_id = int(match.group(1))
	# 				ban = BanTransactions().get(ban_id, override=True)
	# 				if ban and ban.created_at and ban.created_at.year < 2026 :
	# 					date = message.created_at.strftime("%m/%d/%Y")
	# 					BanTransactions().update(ban_id,
	# 					                         date_override=f"Imported {date} (Pre-BanWatch record; actual date unknown. Contact server for details.)")
	# 					updated_count += 1
	# 			except ValueError :
	# 				logging.info(f"Failed to parse ban ID from message {embed.footer.text} with result {match.group(1)}")
	# 				continue
	#
	# 	await interaction.edit_original_response(
	# 		content=f"Finished! Scanned {processed_count} messages and updated {updated_count} bans.")

	# ============================================================
	@app_commands.command(name="sync",
	                      description="[DEV] Syncs the bans")
	@AccessControl().check_access("dev")
	async def sync(self, interaction: discord.Interaction, reason: bool = False) :
		"""
		[DEV] Inspects the current state of the task queue for debugging.

		**Permissions:**
		- `Developer`
		"""
		await send_response(interaction, "Syncing bans", ephemeral=True)
		msg = await send_message(interaction.channel, f"Starting ban sync, please be patient!")
		count: int = 0
		for guild in self.bot.guilds :
			try :
				async for ban in guild.bans() :
					if count % 200 == 0 :
						await asyncio.sleep(0)
						logging.info(f"Found {count} bans")
					if reason :
						queue().add(asyncio.to_thread(
							BanTransactions().update,
							guild.id + ban.user.id,
							gid=guild.id,
							uid=ban.user.id,
							reason=ban.reason,
							override=False
						), priority=0)
					queue().add(asyncio.to_thread(
						BanTransactions().update,
						guild.id + ban.user.id,
						gid=guild.id,
						uid=ban.user.id,
						override=False
					), priority=0)
					count += 1
			except Exception as e :
				logging.info(f"Failed to sync {guild.id} bans: {e}")
				continue
		await send_message(interaction.channel, f"Finished ban sync of {count} bans.")

	# ============================================================
	async def backup_message(self, channel, message) :
		"""
			Sends the message to the designated channel.
		"""
		channel.send(message.content, files=[await attachment.to_file() for attachment in message.attachments],
		             embeds=message.embeds)

	@app_commands.command(name="toolbox", description="[DEV] developer toolbox")
	@app_commands.choices(tool=[Choice(name=tool_name, value=tool_func) for tool_name, tool_func in Toolbox().TOOLS_LIST.items()])
	@AccessControl().check_access("dev")
	async def toolbox(self, interaction: discord.Interaction, tool: Choice['str']) :
		result = await Toolbox().run(interaction, tool.value)
		await send_response(interaction, result)

	# ============================================================
	@app_commands.command(name="erase_ban", description="[DEV] Permanently erase a ban from Banwatch (irreversible)")
	@app_commands.choices(reason=[
		Choice(name="Erasure request upheld", value="erasure"),
		Choice(name="The user is under 18", value="minor"),
		Choice(name="The record is inaccurate", value="inaccurate"),
	])
	@AccessControl().check_access("dev")
	async def erase_ban(self, interaction: discord.Interaction, ban_id: str, reason: Choice[str]) :
		"""
		[DEV] Permanently removes a ban from Banwatch: delivered copies, staff copies, the record, its evidence and appeals. The origin server is told why (for a minor, only that it was removed), and the ban is suppressed so the sweep does not re-import it while it stands on Discord. Irreversible; asks for confirmation.

		**Permissions:**
		- `Developer`
		"""
		ban = BanTransactions().get(int(ban_id), override=True) if ban_id.isdigit() else None
		if ban is None :
			return await send_response(interaction, f"Ban `{ban_id}` was not found.", ephemeral=True)
		if ban.minor_status or reason.value in retention.MINOR_CODES :
			told = "that the ban was removed, without a reason (minors policy)"
		else :
			told = f"*removed from Banwatch: {retention.reason_text(reason.value)}*"
		if not await Confirm(timeout=120).send_confirm(
				interaction, f"Erase ban `{ban_id}` from Banwatch? This cannot be undone. The origin server will be "
				             f"told {told}.") :
			return
		await retention.remove_ban(self.bot, int(ban_id), reason.value)
		logging.info(f"[retention] {interaction.user.id} erased ban {ban_id} ({reason.value})")
		await interaction.followup.send(f"Ban `{ban_id}` was erased ({reason.name}).", ephemeral=True)

	# ============================================================
	@app_commands.command(name="export_user",
	                      description="[DEV] Export everything BanWatch stores about a user (JSON and CSV)")
	@AccessControl().check_access("dev")
	async def export_user(self, interaction: discord.Interaction, user_id: str) :
		"""
		[DEV] For a data subject request: collects every record BanWatch stores about one user (bans of every status, evidence, appeals, warnings, delivered copies, suppressions, staff-channel posts, blacklist) and the evidence attachments, one folder per ban, into a single zip. Delivered as a one-time, password-protected link from the download service, or as an attachment when the service is not set up. Shown only to you. Read-only. The export also holds other people's data: redact it before sending anything on (compliance/06).

		**Permissions:**
		- `Developer`
		"""
		user_id = user_id.strip()
		if not user_id.isdigit() :
			return await send_response(interaction, "Give the user's Discord ID (digits only).", ephemeral=True)
		await interaction.response.defer(ephemeral=True, thinking=True)
		export = await subject_export.build(int(user_id))
		files = subject_export.evidence_files(export)
		contents = await subject_export.download_evidence(self.bot, files)
		data = await asyncio.to_thread(subject_export.to_zip, export, files, contents)
		logging.info(f"[export] {interaction.user.id} exported the data of user {user_id}")
		counts = ", ".join(f"{name} {len(rows)}" for name, rows in export["sections"].items() if rows) or "nothing"
		downloaded = sum(1 for file in files if file.status == "downloaded")
		missing = (f" {len(files) - downloaded} could not be fetched: see evidence/manifest.csv."
		           if downloaded < len(files) else "")
		summary = (f"Export for `{user_id}`: {counts}. Evidence attachments: {downloaded} of {len(files)} downloaded."
		           f"{missing} Internal working copy: it holds other people's data too, so redact before sending "
		           f"anything on.")
		uploaded = await subject_export.upload(data, interaction.guild_id)
		if uploaded :
			return await interaction.followup.send(
				f"{summary}\n\nOne-time download (works once): {uploaded['link']}\nPassword: `{uploaded['password']}`",
				ephemeral=True)
		limit = interaction.guild.filesize_limit if interaction.guild else 10 * 1024 * 1024
		if len(data) > limit :
			reason = "the upload failed" if subject_export.upload_configured() else "the download service is not set up"
			return await interaction.followup.send(
				f"{summary}\n\nThe export is {len(data) / (1024 * 1024):.1f} MB, over Discord's "
				f"{limit // (1024 * 1024)} MB limit, and {reason} (DOWNLOAD_URL_BACKEND, DOWNLOAD_URL_FRONTEND, "
				f"DOWNLOAD_API). Nothing was sent; fix that and run it again.", ephemeral=True)
		await interaction.followup.send(summary, file=discord.File(io.BytesIO(data), subject_export.filename(int(user_id))),
		                                ephemeral=True)

	# ============================================================
	@app_commands.command(name="retention_confirm",
	                      description="[DEV] Review what retention would delete, and confirm the first batch once")
	@AccessControl().check_access("dev")
	async def retention_confirm(self, interaction: discord.Interaction) :
		"""
		[DEV] Shows every ban past its retention period and, after confirmation, starts the automatic deletions: the first batch now, the rest by the daily job. Needed once; until then the daily job only counts.

		**Permissions:**
		- `Developer`
		"""
		# Reading every ban takes longer than Discord's 3-second window.
		await interaction.response.defer(ephemeral=True, thinking=True)
		expired = retention.find_expired(await asyncio.to_thread(BanTransactions().get_retention_rows))
		if retention.is_confirmed() :
			return await interaction.followup.send(f"Already confirmed; the daily job handles the {len(expired)} expired "
			                                       f"bans.", ephemeral=True)
		if not expired :
			return await interaction.followup.send("No bans are past their retention period yet.", ephemeral=True)
		by_category = {}
		for expiry in expired :
			by_category[expiry.category] = by_category.get(expiry.category, 0) + 1
		counts = ", ".join(f"{category}: {count}" for category, count in sorted(by_category.items()))
		content = "ban_id | category | period | expired on\n" + "\n".join(
			f"{e.ban_id} | {e.category} | {e.period} | {e.expires_at:%Y-%m-%d}" for e in expired) + "\n"
		view = Confirm(timeout=300)
		await interaction.followup.send(
			f"**{len(expired)}** bans are past their retention period ({counts}). Confirming removes them for good: "
			f"up to {retention.MAX_PER_RUN} now, the rest by the daily job, and every origin server is told. "
			f"From then on expired bans are removed automatically. Continue?",
			view=view, ephemeral=True, file=discord.File(io.BytesIO(content.encode("utf-8")), "retention.txt"))
		await view.wait()
		if not view.value :
			return await interaction.followup.send("Retention not started.", ephemeral=True)
		retention.confirm(BanTransactions.approver(interaction.user))
		removed = await retention.apply(self.bot)
		logging.info(f"[retention] {interaction.user.id} confirmed retention; first batch removed {removed}")
		await interaction.followup.send(f"Retention started: {removed} bans removed now; the daily job continues "
		                                f"with the rest.", ephemeral=True)


	# ============================================================
	@app_commands.command(name="fix_migrated",
	                      description="[DEV] List the /copy_bans copies today's ban rules would hide, then hide them")
	@AccessControl().check_access("dev")
	async def fix_migrated(self, interaction: discord.Interaction) :
		"""
		[DEV] One-off clean-up for bans copied with /copy_bans before copies were vetted on their original reason. Lists every visible copy with its source record and verdict (dry run, attached as a file), and hides the ones that fail only after confirmation: a copy whose original reason is a cross-ban or has no value, or whose source record is hidden, pending, deleted or not found. Delivered messages are left alone, as with /staff hide_flagged.

		**Permissions:**
		- `Developer`
		"""
		await interaction.response.defer(ephemeral=True, thinking=True)
		plan = await migrated.find_copies()
		targets = migrated.to_hide(plan)
		file = discord.File(io.BytesIO(migrated.report(plan).encode("utf-8")), "fix-migrated.txt")
		if not targets :
			return await interaction.followup.send(
				f"Nothing to hide: {len(plan)} visible migrated bans, none fail today's rules.", ephemeral=True,
				file=file)
		by_verdict = {}
		for copy in targets :
			by_verdict[copy.verdict] = by_verdict.get(copy.verdict, 0) + 1
		counts = ", ".join(f"{verdict}: {count}" for verdict, count in sorted(by_verdict.items()))
		view = Confirm(timeout=300)
		await interaction.followup.send(
			f"Dry run: **{len(targets)}** of {len(plan)} visible migrated bans would be hidden ({counts}). Nothing "
			f"has changed yet; the attached file lists them. Hide them?", view=view, ephemeral=True, file=file)
		await view.wait()
		if not view.value :
			return await interaction.followup.send("Nothing was hidden.", ephemeral=True)
		hidden = await migrated.hide(targets)
		logging.info(f"[fix_migrated] {interaction.user.id} hid {hidden} migrated bans")
		await interaction.followup.send(f"Hid {hidden} migrated bans.", ephemeral=True)


async def setup(bot: commands.Bot) :
	# Registered as guild commands so /dev only shows up in the support server.
	await bot.add_cog(DevTools(bot), guilds=[SUPPORT_GUILD])
