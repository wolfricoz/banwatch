import logging
import os
import re
import tempfile

import discord
from discord import Interaction, app_commands
from discord.app_commands import Choice
from discord.ext.commands import Bot, GroupCog
from discord_py_utilities.messages import send_message, send_response

from classes import premium_tips
from classes.access import AccessControl
from classes.autocorrect import autocomplete_guild
from classes.ban.BanChecker import BanChecker
from classes.config.utils import ConfigUtils
from classes.configdata import ConfigData
from classes.queue import queue
from data.config.mappings import premium_toggles
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ConfigTransactions import ConfigTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans import ban_status
from view.buttons.bottrap import bottrap
from view.multiselect.selectreason import BAN_PRESET_KEY
from view.multiselect.servergroup import ServerGroupView


# Ban presets a server without premium can add.
FREE_PRESETS = 1


# ============================================================
async def copy_ban(target: discord.Guild, source, user, reason, skip_ids: set[int]) -> bool :
	"""Bans `user` in `target` as a copy of their ban in `source` (/copy_bans). Returns whether it banned.

	Only the Discord ban happens here. The BanWatch record is written by on_member_ban, or by the ban sweep if
	that event is missed, and both run the ban rules first: on the original reason, and with the copy never
	more visible than the source server's record (BanChecker.migrated_ban). This used to go through ban_user,
	which first stored the raw "[Migrated from X]None" as a visible pending ban, and the sweep then skipped
	the user because a record existed.

	skip_ids: users never banned here: the server owner, the moderator running the command and the bot."""
	if user.id in skip_ids :
		return False
	try :
		await target.ban(user, reason=BanChecker.migrated_reason(source, reason), delete_message_days=0)
	except discord.Forbidden :
		logging.info(f"[copy_bans] Missing permission to ban {user.id} in {target.id}")
		return False
	except discord.HTTPException as e :
		logging.info(f"[copy_bans] Could not ban {user.id} in {target.id}: {e}")
		return False
	return True


class Premium(GroupCog, name="premium") :
	"""
	Exclusive commands for servers with a premium subscription.
	"""
	toggles = premium_toggles

	def __init__(self, bot: Bot) :
		self.bot = bot
		self.DELETED_USER_RE = re.compile(r"^deleted_user_[0-9a-f]{11,14}$", re.IGNORECASE)
		self.bot.add_view(bottrap())

	# ============================================================
	async def check_deleted(self, banned_user: discord.User | discord.Member) -> bool :
		"""[skip]"""
		if banned_user.bot :
			return False
		if not (banned_user.name == banned_user.global_name or banned_user.global_name is None) :
			return False
		if not self.DELETED_USER_RE.match(banned_user.name) :
			return False
		if banned_user.avatar :
			return False
		if banned_user.banner :
			return False
		return True

	# ============================================================
	@app_commands.command(name="remove_deleted", description="[PREMIUM] Removes deleted user accounts from your server and ban list.")
	@app_commands.checks.has_permissions(manage_guild=True)
	@AccessControl().check_premium()
	async def remove_deleted(self, interaction: Interaction) :
		"""
		Scans the server's ban list and removes entries for deleted user accounts, and kicks any deleted accounts still present in the server! This will help you clean up IP bans and ensure your server is free of inactive or deleted users.

		Why would you want to remove IP bans for deleted users? In many cases the IP has been reassigned to a new person because most ISPs recycle IP addresses. Keeping bans for deleted users can inadvertently block new users who are assigned those IPs, potentially causing frustration and loss of legitimate members.

		**Permissions:**
		- `Manage Server`
		- `Premium Server`
		"""
		await send_response(interaction, "Removing deleted users from ban list...", ephemeral=True)
		banlist = [entry async for entry in interaction.guild.bans(limit=None)]
		deleted_bans = []
		kicked_users = []

		for ban in banlist :
			banned_user = ban.user
			if not await self.check_deleted(banned_user) :
				continue
			deleted_bans.append(f"{banned_user.name}({banned_user.id})")
			queue().add(interaction.guild.unban(banned_user, reason="Removing deleted account from ban list"))
			logging.info(f"Removed {banned_user.name} ({banned_user.id})")
		for member in interaction.guild.members :

			if not await self.check_deleted(member) :
				continue
			kicked_users.append(f"{member.global_name}({member.id})")
			logging.info(f"Kicked {member.name} ({member.id})")
			try :
				queue().add(interaction.guild.kick(member, reason="Removing deleted account from server"))
			except discord.Forbidden :
				queue().add(
					send_message(interaction.channel, f"⚠️ I do not have permission to kick {member.name} ({member.id})"))

		with open("deleted_removal.txt", "w") as banlist_file :
			banlist_file.write("Removed the following deleted accounts from bans and kicks:\n\n")
			if deleted_bans :
				banlist_file.write("Banned Accounts Removed:\n")
				for entry in deleted_bans :
					banlist_file.write(f"{entry}\n")
				banlist_file.write("\n")
			if kicked_users :
				banlist_file.write("Kicked Members Removed:\n")
				for entry in kicked_users :
					banlist_file.write(f"{entry}\n")

		premium_tips.count(interaction.guild.id, premium_tips.ACCOUNTS_REMOVED, len(deleted_bans) + len(kicked_users))
		await send_message(interaction.channel,
		                   f"Successfully removed deleted {len(deleted_bans) + len(kicked_users)} accounts.",
		                   files=[discord.File(banlist_file.name)]
		                   )
		os.remove(banlist_file.name)


	# ============================================================
	@app_commands.command(name="bot_trap_button", description="[PREMIUM] Creates a button that bans any user who clicks it.")
	@app_commands.checks.has_permissions(manage_guild=True)
	@AccessControl().check_premium()
	async def trapbutton(self, interaction: discord.Interaction):
		"""
		Creates a message with a button that instantly bans any user who clicks it.
		Useful for catching malicious bots. Make sure to warn your members not to click it!

		This feature is currently a test; if you have feedback on how to improve its efficacy, please reach out to the support server.

		**Permissions:**
		- `Manage Server`
		- `Premium Server`
		"""
		view = bottrap()
		await send_response(interaction, "Creating bot trap button...", ephemeral=True)
		embed = discord.Embed(title="Bot Trap", description="The buttons and checkmark below are a trap for bots. **Do not click them**, because they *will* ban you automatically. Yes, really.",
		                      color=0xff0000)
		embed.set_footer(text="Bot Trap Button")
		msg = await send_message(interaction.channel, "-# gain access, for bots!",embed=embed, view=view)
		await msg.add_reaction("✅")

	# ============================================================
	@app_commands.command(name="bot_trap_role", description="[PREMIUM] Designates a role that will ban a user upon receiving it.")
	@app_commands.checks.has_permissions(manage_guild=True)
	@AccessControl().check_premium()
	async def traprole(self, interaction: discord.Interaction, role: discord.Role):
		"""
		[PREMIUM] Designates a 'trap role'. Any user assigned this role will be instantly banned. This is useful for catching bots that assign themselves roles through onboarding or other automated processes; simply assign the trap role to the bot and it will be banned when the task runs (every hour!).

		This feature is currently a test; if you have feedback on how to improve its efficacy, please reach out to the support server.

		**Permissions:**
		- `Manage Server`
		- `Premium Server`
		"""
		if role.is_default() :
			# Every member has @everyone, so the hourly run would ban the whole server.
			return await send_response(interaction, "❌ @everyone can't be the bot trap role: every member has it.",
			                           ephemeral=True)
		# Through ConfigData, which replaces the old role and refreshes the cache the ban listener reads.
		ConfigData().add_key(interaction.guild.id, "TRAP_ROLE", role.id, overwrite=True)
		queue().add(ConfigUtils.log_change(interaction.guild, {"TRAP_ROLE" : role.mention},
		                                   user_name=interaction.user.mention))
		await send_response(interaction, f"Set the bot trap role to {role.mention}. Anyone who has this role now is banned within "
		                                 "the hour, and anyone who gets it later is banned at once.", ephemeral=True)

	# ============================================================
	@app_commands.command(name="toggle_feature", description="[PREMIUM] Toggles a specific premium feature on or off for your server.")
	@app_commands.choices(feature_name=[
		app_commands.Choice(name=feature, value=feature) for feature in toggles.keys()
	])
	@app_commands.checks.has_permissions(manage_guild=True)
	@AccessControl().check_premium()
	async def toggle_feature(self, interaction: discord.Interaction, feature_name: app_commands.Choice[str], enable: bool) :
		"""
		Toggles various premium features on or off for the server. Choose the feature you want to enable or disable from the list.

		**Permissions:**
		- `Manage Server`
		- `Premium Server`
		"""
		await send_response(interaction, f"Toggling feature `{feature_name.value}` to `{'enabled' if enable else 'disabled'}`",
		                    ephemeral=True)
		ConfigTransactions().toggle_add(interaction.guild.id, feature_name.value, enable)
		queue().add(ConfigUtils.log_change(interaction.guild,
		                                   {feature_name.value : "ENABLED" if enable else "DISABLED"},
		                                   user_name=interaction.user.mention))



	# ============================================================
	@app_commands.command(name="server_group", description="[PREMIUM] Choose which of your servers get this server's bans and unbans.")
	@app_commands.checks.has_permissions(manage_guild=True)
	@AccessControl().check_premium()
	async def server_group(self, interaction: discord.Interaction) :
		"""
		Opens a menu with your other servers that use BanWatch. Selected servers get the bans made in this server when `cross_ban` is on, its unbans when `unban_sync` is on, and can see its warnings when `shared_warnings` is on. All your servers are selected until you leave one out.

		Unban sync only lifts bans that `cross_ban` made from that exact ban. A server's own bans always stay.

		**Permissions:**
		- You must own this server and the other servers.
		- `Premium Server`
		"""
		if interaction.user.id != interaction.guild.owner_id :
			return await send_response(interaction, "Only the server owner can change the server group.", ephemeral=True)
		view = ServerGroupView(interaction.client, interaction.guild)
		if not view.servers :
			return await send_response(interaction, "I'm not in any other server that you own. Add me to your other servers "
			                                        "first, then use this command again.", ephemeral=True)
		await send_response(interaction, view.text(), view=view, ephemeral=True)

	# ============================================================
	@app_commands.command(name="ban_presets", description="Manage preset ban reasons. One is free, [PREMIUM] has no limit.")
	@app_commands.checks.has_permissions(manage_guild=True)
	@app_commands.choices(operation=[
		Choice(name="list", value="list"),
		Choice(name="add", value="add"),
		Choice(name="remove", value="remove")
	])
	async def ban_presets(self, interaction: discord.Interaction, operation: Choice[str],
	                      name: app_commands.Range[str, 1, 99] = None) :
		"""
		Manages preset ban reasons for quick moderation. They will appear on the top of the ban reason list when banning a user with the ban command.
		Allows adding, removing, and listing presets.

		**Permissions:**
		- `Manage Server`
		- One preset is free, more need a `Premium Server`.
		"""
		guild_id = interaction.guild.id
		presets = ConfigTransactions().config_key_get(guild_id, BAN_PRESET_KEY)
		if operation.value == "list" :
			if not presets :
				return await send_response(interaction, "No ban presets found.", ephemeral=True)
			# Split over several messages: send_response posts a reply over Discord's 2000 characters in the channel.
			pages = ["Current Ban Presets:"]
			for preset in presets :
				line = f"\n- {preset}"
				if len(pages[-1]) + len(line) > 2000 :
					pages.append("")
				pages[-1] += line
			await send_response(interaction, pages[0], ephemeral=True)
			for page in pages[1 :] :
				await interaction.followup.send(page, ephemeral=True)
			return

		name = (name or "").strip()
		# Matched without case, like the reason menu does, and on the stored spelling when removing.
		existing = next((preset for preset in presets if preset.lower() == name.lower()), None)
		if operation.value == "add" :
			if not name :
				return await send_response(interaction, "Please provide a name for the ban preset.", ephemeral=True)
			if name.lower() == "custom" :
				return await send_response(interaction, "`Custom` is the option for writing your own reason, please pick another name.",
				                           ephemeral=True)
			if len(presets) >= FREE_PRESETS and not existing and not AccessControl().is_premium(guild_id) :
				return await AccessControl().offer_premium(interaction)
			# config_key_add compares in the database, whose collation can also match accented spellings.
			if existing or not ConfigTransactions().config_key_add(guild_id, BAN_PRESET_KEY, name, overwrite=False) :
				return await send_response(interaction, f"Ban preset `{existing or name}` already exists.", ephemeral=True)
			queue().add(ConfigUtils.log_change(interaction.guild, {BAN_PRESET_KEY : f"added preset `{name}`"},
			                                   user_name=interaction.user.mention))
			await send_response(interaction, f"Added ban preset `{name}`.", ephemeral=True)
		elif operation.value == "remove" :
			if not name :
				return await send_response(interaction, "Please provide the name of the ban preset to remove.", ephemeral=True)
			if not existing :
				return await send_response(interaction, f"Ban preset `{name}` does not exist.", ephemeral=True)
			ConfigTransactions().config_key_remove(guild_id, BAN_PRESET_KEY, existing)
			queue().add(ConfigUtils.log_change(interaction.guild, {BAN_PRESET_KEY : f"removed preset `{existing}`"},
			                                   user_name=interaction.user.mention))
			await send_response(interaction, f"Removed ban preset `{existing}`.", ephemeral=True)

	# ============================================================
	@app_commands.command(name="search_bans", description="Search bans for specific words.")
	@app_commands.checks.has_permissions(ban_members=True)
	@AccessControl().check_premium()
	async def search_bans(self, interaction: discord.Interaction, word: str, hide: bool = False) :
		"""
		Searches the server's ban database for entries containing a specific word or phrase in the reason. This helps moderators find patterns or locate specific cases quickly.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		await send_response(interaction, f"Checking bans for the word `{word}`")
		bans = ServerTransactions().get_bans(interaction.guild.id)
		with open("bans.txt", "w", encoding='utf-16') as file :
			for ban_entry in bans :
				if word in ban_entry.reason :
					file.write(f"ban id: {ban_entry.uid} - Reason: {ban_entry.reason}\n")
					if hide :
						BanTransactions().set_status(ban_entry, ban_status.HIDDEN, BanTransactions.approver(interaction.user),
		                             ban_status.HIDDEN_BY_SERVER)
		# Send the file to the channel
		await interaction.followup.send(f"Here are all your bans with `{word}`!", file=discord.File("bans.txt"))

	# ============================================================
	@app_commands.command(name="copy_bans", description="Copy bans from one server to another.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.autocomplete(guild=autocomplete_guild)
	@AccessControl().check_premium()
	async def copy_bans(self, interaction: discord.Interaction, guild: str) :
		"""
		Copies all bans from a specified source server to the current server. This is designed for server owners to synchronize ban lists between servers they manage. Each copy goes through BanWatch's ban rules on its original reason, and is never shared more widely than the original ban's BanWatch record.

		**Permissions:**
		- Requires `Ban Members` permission.
		- User must be the owner of both servers.
		- Premium feature.
		"""

		guild = interaction.client.get_guild(int(guild)) if str(guild).isdigit() else None
		if guild is None :
			return await send_response(interaction, "I could not find that server.")
		if interaction.guild.owner_id != guild.owner_id :
			return await send_response(interaction, "You can only copy bans between servers you own.")
		current_bans = [ban.user.id async for ban in interaction.guild.bans(limit=None)]
		bans = [ban async for ban in guild.bans(limit=None) if ban.user.id not in current_bans]
		await send_response(interaction,
		                    f"Copying {len(bans)} bans, this may take a while! Expected time: {len(bans) * 1} seconds")
		skip_ids = {interaction.guild.owner_id, interaction.user.id, interaction.client.user.id}
		for ban in bans :
			# ban.user is enough to ban by id; no fetch_user per ban.
			queue().add(copy_ban(interaction.guild, guild, ban.user, ban.reason, skip_ids))


async def setup(bot: Bot) :
	await bot.add_cog(
		Premium(bot),
	)
