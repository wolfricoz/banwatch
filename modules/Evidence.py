import discord
from discord import app_commands
from discord.ext import commands
from discord_py_utilities.messages import send_response

from classes.access import AccessControl
from classes.evidence import EvidenceController
from classes.prompts import ask_for_message
from classes.queue import queue
from data.variables.messages import evidence_message_template
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from view.pagination.pagination import Pagination


class Evidence(commands.GroupCog, name="evidence") :
	"""
	Commands to add, retrieve, and manage evidence for user bans.
	"""

	def __init__(self, bot: commands.Bot) :
		self.bot = bot

	# ============================================================
	@staticmethod
	def viewer(interaction: discord.Interaction) -> tuple[bool, int | None] :
		"""(may see all evidence, the asking server's id) for ProofTransactions.get: server moderators see evidence
		of shared bans and of their own server's bans only."""
		return AccessControl().sees_all_evidence(interaction), interaction.guild.id if interaction.guild else None

	# ============================================================
	@app_commands.command(name="add", description="Adds evidence (text or attachments) to a user's ban record.")
	@app_commands.checks.has_permissions(moderate_members=True)
	async def add(self, interaction: discord.Interaction, user: discord.User, ban_id: str = None, info: str = None, attachment1: discord.Attachment= None, attachment2: discord.Attachment= None, attachment3: discord.Attachment= None) :
		"""
		Adds evidence to a user's ban record.
		Can be text, attachments, or both. Only the server that made the ban and BanWatch staff can add
		evidence to it, and `user` must be the user of that ban. Other servers see it once BanWatch staff
		approve it.

		**Permissions:**
		- `Moderate Members`
		"""
		evidence = [info] if info else []
		attachments = [attachment1, attachment2, attachment3]
		evidence.extend([attachment.url for attachment in attachments if attachment])
		ban_entry: discord.Message
		if not ban_id :
			ban_id = interaction.guild.id + user.id
			try :
				await interaction.guild.fetch_ban(user)
			except discord.NotFound :
				await send_response(interaction, f"{user.mention} not found in this servers bans")
				return
		try :
			ban_id = int(ban_id)
		except ValueError :
			return await send_response(interaction, "That is not a valid ban ID.", ephemeral=True)
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			queue().add(send_response(interaction,
			                          f"Ban ID {ban_id} not found, please check if the user is banned. If this error persists please open a ticket in the support server.", ephemeral=True),
			            priority=2)
			return
		staff = AccessControl().access_all(interaction.user.id)
		guild_id = interaction.guild.id if interaction.guild else None
		if refusal := EvidenceController.add_refusal(ban, user.id, guild_id, staff) :
			return await send_response(interaction, refusal, ephemeral=True)
		if info or attachment1 or attachment2 or attachment3  :
			attachments = [attachment1, attachment2, attachment3]
			await send_response(interaction, f"⏳ Processing Evidence, please wait.")
			await EvidenceController.add_evidence_standalone(interaction, ban_id,user,  info, attachments)
			return

		evidence = await ask_for_message(interaction, evidence_message_template.format(user=user.name, ban_id=ban_id))
		if evidence is False :
			return
		queue().add(send_response(interaction, f"⏳ Processing Evidence, please wait.", ephemeral=True), priority=2)
		queue().add(EvidenceController.add_evidence(interaction, evidence, ban_id, user), priority=2)

	# ============================================================
	@app_commands.command(name="get", description="Retrieves and displays all evidence for a user or ban ID.")
	@app_commands.checks.has_permissions(moderate_members=True)
	async def get(self, interaction: discord.Interaction, user: discord.User = None, ban_id: str = None) :
		"""
		Retrieves and displays all evidence for a given user or ban ID.
		Shows evidence of bans shared with other servers and of your own server's bans; evidence of hidden,
		unapproved or removed bans from other servers is not shown.

		**Permissions:**
		- `Moderate Members`
		"""
		if user is None and ban_id is None :
			return await send_response(interaction, "Please provide a user or a ban ID.", ephemeral=True)
		staff, guild_id = self.viewer(interaction)
		if ban_id :
			entries = ProofTransactions().get(ban_id=ban_id, staff=staff, guild_id=guild_id)
			await EvidenceController().send_proof(interaction, entries, ban_id)
			return
		# user goes here
		entries = ProofTransactions().get(user_id=user.id, staff=staff, guild_id=guild_id)
		await EvidenceController().send_proof(interaction, entries, user.id)

	# ============================================================
	# Add a way to manage bans, both for staff of a server as well as the BanWatch staff
	@app_commands.command(name="manage", description="View and manage evidence for a user or ban ID in a paginated view.")
	@app_commands.checks.has_permissions(moderate_members=True)
	async def manage(self, interaction: discord.Interaction, user: discord.User = None, ban_id: str = None) :
		"""
		Displays evidence in a paginated view for management.
		The server that made the ban can request removal of an entry, which hides it from other servers until
		BanWatch staff decide. BanWatch staff can change who sees an entry, or delete it.

		**Permissions:**
		- `Moderate Members`
		"""
		if user is None and ban_id is None :
			return await send_response(interaction, "Please provide a user or a ban ID.", ephemeral=True)
		staff, guild_id = self.viewer(interaction)
		if ban_id :
			entries = ProofTransactions().get(ban_id=ban_id, staff=staff, guild_id=guild_id)
			if not entries :
				return await send_response(interaction, "No evidence found for this ban ID.", ephemeral=True)
			view = Pagination(entries)
			view.interaction = interaction
			return await view.send_view()
		# user goes here
		entries = ProofTransactions().get(user_id=user.id, staff=staff, guild_id=guild_id)
		view = Pagination(entries)
		view.interaction = interaction
		await view.send_view()


async def setup(bot: commands.Bot) :
	await bot.add_cog(Evidence(bot))
