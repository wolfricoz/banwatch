import asyncio
import io

import discord
from discord import app_commands
from discord.app_commands import Choice
from discord.ext import commands
from discord_py_utilities.bans import ban_user, dm_user
from discord_py_utilities.messages import send_message, send_response

from classes.access import AccessControl
from classes.ban import temp_ban
from classes.bans import Bans
from classes.replies import reply
from database.transactions.BanTransactions import BanTransactions
from view.modals.inputmodal import send_modal
from view.multiselect.selectreason import SelectReason
from view.v2.BanInfo import BanInfo


class Tools(commands.Cog, description="Moderation tools for managing bans, kicks, and server members.") :

	def __init__(self, bot: commands.Bot) :
		self.bot = bot

	# ============================================================
	@app_commands.command(name="ban", description="Ban a user with an optional reason and notification.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.choices(ban_type=[
		Choice(name="Normal", value=""),
		Choice(name="Silent", value="[silent]"),
		Choice(name="Hidden", value="[hidden]")
	])
	@app_commands.describe(days="[PREMIUM] Lift the ban after this many days. Leave empty for a permanent ban.")
	async def ban(self, interaction: discord.Interaction, user: discord.User, ban_type: Choice[str] = "",
	              inform: bool = True, clean: bool = False, days: app_commands.Range[int, 1, temp_ban.MAX_DAYS] = None) :
		"""
		Bans a specified user from the server. This command offers options for silent bans, message cleaning, and whether to notify the user. A reason for the ban will be requested.

		Premium: fill in `days` for a temporary ban. BanWatch lifts it after that many days, here and in the servers it was cross-banned to. Temporary bans are always hidden from other communities.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		# await interaction.response.defer(ephemeral=True)
		if days and not AccessControl().is_premium(interaction.guild.id) :
			return await AccessControl().offer_premium(interaction)
		view = SelectReason(guild_id=interaction.guild.id, include_presets=True)
		await send_message(interaction.channel, "Select your reason.", view=view)
		await view.wait()
		reason = view.get_reason()
		if isinstance(ban_type, Choice) :
			ban_type = ban_type.value
		if reason == "custom" :
			reason = await send_modal(view.interaction, "What is the reason for the ban?", "Ban Reason")
		if days :
			await temp_ban.ban(interaction, user, reason, days, inform=inform, clean=clean)
			return None
		await ban_user(interaction, user, ban_type, reason, inform=inform, clean=clean, ban_class=Bans())

	# ============================================================
	@app_commands.command(name="mass_ban", description="Ban multiple users with an optional reason.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.choices(ban_type=[
		Choice(name="Normal", value=""),
		Choice(name="Silent", value="[silent]"),
		Choice(name="Hidden", value="[hidden]")
	])
	async def mass_ban(self, interaction: discord.Interaction, users: str, ban_type: Choice[str] = "",
	                   inform: bool = True, clean: bool = False) :
		"""
		Bans multiple users from the server simultaneously. This is an efficient tool for handling raids or removing multiple disruptive users at once. A single reason will apply to all.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		view = SelectReason(guild_id=interaction.guild.id, include_presets=True)
		await send_message(interaction.channel, "Select your reason.", view=view)
		await view.wait()
		reason = view.get_reason()

		if isinstance(ban_type, Choice) :
			ban_type = ban_type.value

		if reason == "custom" :
			reason = await send_modal(view.interaction, "What is the reason for the ban?", "Ban Reason")
		user_list = users.split(" ")
		for user_id in user_list :
			await asyncio.sleep(1)
			try :
				user = await self.bot.fetch_user(int(user_id))
			except discord.errors.NotFound :
				await interaction.channel.send(f"User with id {user_id} not found")
				continue
			except Exception as e:
				await interaction.channel.send(
					f"An error occurred while fetching user with id {user_id}, please ban them manually")
				continue
			await ban_user(interaction, user, ban_type, reason, inform=inform, clean=clean, ban_class=Bans())

	# ============================================================
	@app_commands.command(name="unban", description="Unban a user from the server.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.checks.bot_has_permissions(ban_members=True)
	async def unban(self, interaction: discord.Interaction, user: discord.User) :
		"""
		Revokes a ban for a specified user, allowing them to rejoin the server. This is essential for correcting banning mistakes or allowing users to return after an appeal.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""

		try :
			await interaction.guild.unban(user)
		except discord.NotFound :
			return await reply(interaction, f"{user.mention} is not banned in this server.")
		embed = discord.Embed(title=f"{user.name} unbanned", color=discord.Color.green())
		await reply(interaction, embed=embed, ephemeral=False)

	# ============================================================
	@app_commands.command(name="mass_unban", description="Unban multiple users from the server.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.checks.bot_has_permissions(ban_members=True)
	async def mass_unban(self, interaction: discord.Interaction, users: str) :
		"""
		Revokes bans for multiple users simultaneously. This is useful for processing multiple successful appeals at once or reversing a mass ban action.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		await interaction.response.send_message(f"Unbanning {users}", ephemeral=True)
		user_list = users.split(" ")
		for user_id in user_list :
			await asyncio.sleep(1)
			try :
				user = await self.bot.fetch_user(int(user_id))
			except discord.errors.NotFound :
				await interaction.channel.send(f"User with id {user_id} not found")
				continue
			except Exception :
				await interaction.channel.send(
					f"An error occurred while fetching user with id {user_id}, please unban them manually")
				continue
			try :
				await interaction.guild.unban(user)
			except discord.errors.NotFound :
				await interaction.channel.send(f"user with id {user_id} is not banned")
				continue
			embed = discord.Embed(title=f"{user.name} unbanned", color=discord.Color.green())
			await interaction.channel.send(embed=embed)

	# ============================================================
	@app_commands.command(name="ban_status", description="View the status of a user's ban and manage it.")
	@app_commands.checks.has_permissions(ban_members=True)
	async def ban_status(self, interaction: discord.Interaction, user: discord.User) :
		"""
		Check the ban status of a user and manage it. You can update the ban reason, unban them and hide their ban.

		We recommend using user ID's to search, this is more reliable!
		**Permissions:**
			- Requires `Ban Members` permission.
		"""
		ban_id = interaction.guild.id + user.id

		ban = BanTransactions().get(ban_id, override=True)
		view = BanInfo(user, ban)
		await send_response(interaction, " ", view=view, ephemeral=True)


	# ============================================================
	@app_commands.command(name="reban", description="Unban and reban a user to update the reason.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.choices(ban_type=[
		Choice(name="Normal", value=""),
		Choice(name="Silent", value="[silent]"),
		Choice(name="Hidden", value="[hidden]")
	])
	async def reban(self, interaction: discord.Interaction, user: discord.User, ban_type: Choice[str] = "",
	                reason: str = "Ban being updated using /reban") :
		"""
		Updates a user's ban reason by unbanning and immediately re-banning them with a new reason. This is useful for correcting or updating ban records without requiring the user to be present.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		if isinstance(ban_type, Choice) :
			ban_type = ban_type.value
		reason_modal = await send_modal(interaction, "What is the new reason for the ban?", "Ban Reason")
		try :
			await interaction.guild.unban(user, reason=reason)
		except discord.errors.NotFound :
			pass
		await asyncio.sleep(3)
		try :
			await ban_user(interaction, user, ban_type, reason_modal, inform=False, ban_class=Bans())
		except discord.Forbidden :
			await send_response(interaction, "I don't have permission to ban this user")

	# ============================================================
	@app_commands.command(name="kick", description="Kick a user with an optional reinvite link.")
	@app_commands.checks.has_permissions(kick_members=True)
	async def kick(self, interaction: discord.Interaction, user: discord.User, reinvite: bool = False) :
		"""
		Removes a user from the server. Unlike a ban, a kicked user can rejoin immediately if they have a valid invite. This is a less severe moderation action.

		**Permissions:**
		- Requires `Kick Members` permission.
		"""
		await interaction.guild.kick(user)

		reason_modal = await send_modal(interaction, "What is the reason for the kick?", "Kick Reason")
		reason = reason_modal
		if reinvite :
			invite = await Bans().create_invite(interaction.client, interaction.guild)
			reason = f"{reason}\n\nReinvite link: {invite}"

		await dm_user(interaction, reason, user)
		embed = discord.Embed(title=f"{user.name} kicked", description=reason, color=discord.Color.green())
		await interaction.channel.send(embed=embed)

	# ============================================================
	@app_commands.command(name="export_bans", description="Export all guild bans to a text file.")
	@app_commands.checks.has_permissions(ban_members=True)
	@app_commands.checks.bot_has_permissions(ban_members=True)
	async def export_bans(self, interaction: discord.Interaction) :
		"""
		Fetches the entire ban list for the server and compiles it into a text file. This is extremely useful for auditing, backup, or migrating bans to another server or bot.

		**Permissions:**
		- Requires `Ban Members` permission.
		"""
		await interaction.response.defer(ephemeral=True)

		lines = []
		async for ban_entry in interaction.guild.bans() :
			user = ban_entry.user
			reason = ban_entry.reason if ban_entry.reason else "No reason provided"
			lines.append(f"User: {user} (ID: {user.id}) - Reason: {reason}\n")

		# Built in memory: a shared bans.txt on disk raced between servers and left ban data in the working directory.
		file = discord.File(io.BytesIO("".join(lines).encode("utf-8")), filename="bans.txt")
		await interaction.followup.send("Here are all your bans!", file=file, ephemeral=True)


async def setup(bot: commands.Bot) :
	await bot.add_cog(Tools(bot))
