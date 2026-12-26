import logging
import os
from typing import Any

import discord
from discord import Interaction
from discord.ui import Item, button
from discord_py_utilities.messages import send_message, send_response

from classes import staffcopies
from classes.TermsChecker import TermsChecker
from classes.appeal import inform_user
from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from classes.bans import Bans
from classes.configdata import ConfigData
from classes.configer import Configer
from classes.evidence import EvidenceController
from classes.prompts import ask_for_message
from classes.queue import queue
from data.variables.messages import evidence_message_template
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans import ban_status
from view.base.secureview import SecureView
from view.buttons.banapproval import BanApproval
from view.multiselect.selectreason import SelectReason


class BanOptionButtons(SecureView) :

	def __init__(self) :
		super().__init__(timeout=None)
		self.wait_id = None
		self.user = None
		self.guild = None
		self.ban = None

	# ============================================================
	async def get_data(self, interaction: discord.Interaction) :
		"""Gets the user data from the embed.

		Returns None when the user is no longer banned (unbanned between the ban and the click,
		BANWATCH-GN): the prompt is stale, so it is removed and the moderator told why.
		"""
		ids = interaction.message.embeds[0].footer.text.split("-")
		self.guild = interaction.guild
		self.user = interaction.client.get_user(int(ids[1]))
		if self.user is None :
			self.user = await interaction.client.fetch_user(int(ids[1]))
		try :
			self.ban = await self.guild.fetch_ban(self.user)
		except discord.NotFound :
			logging.info(f"[Ban Buttons] {self.user} is no longer banned in {self.guild}; dropping the ban prompt.")
			await send_response(interaction, f"{self.user.mention} is no longer banned in this server, so there is nothing to store or share.", ephemeral=True)
			await self.delete_message(interaction.message)
			return None
		self.wait_id = self.guild.id + self.user.id
		return self.guild, self.user, self.ban

	# ============================================================
	@staticmethod
	async def delete_message(message: discord.Message) :
		"""Deletes the message, ignoring one that is already gone (BANWATCH-D9)."""
		try :
			await message.delete()
		except discord.NotFound :
			pass

	# ============================================================
	@button(label="Broadcast", custom_id="share", style=discord.ButtonStyle.success)
	async def share(self, interaction: discord.Interaction, button: button) :
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been queued for broadcasting, please wait...", ephemeral=True)
		await self.process(interaction)

	# ============================================================
	@button(label="Broadcast with proof", custom_id="share_with_proof", style=discord.ButtonStyle.success)
	async def share_with_proof(self, interaction: discord.Interaction, button: button) :
		data = await self.get_data(interaction)
		if data is None :
			return
		guild, user, ban = data

		evidence = await ask_for_message(interaction, evidence_message_template.format(user=user.name, ban_id=self.wait_id))
		if evidence is False :
			return
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been queued for broadcasting, please wait...", ephemeral=True)
		queue().add(self.process(interaction, evidence), priority=2)

	# ============================================================
	@button(label="Broadcast with standard reason", custom_id="share_standard", style=discord.ButtonStyle.success)
	async def share_standard(self, interaction: discord.Interaction, button: button) :
		"""Shares the ban with a reason from the catalogue instead of the moderator's own wording (DPIA action 11).
		The server's own Discord ban keeps its original reason; only the shared Banwatch record uses the catalogue
		text, and it still goes through the full ban check. "[Evidence required]" reasons ask for evidence first."""
		data = await self.get_data(interaction)
		if data is None :
			return
		guild, user, ban = data
		view = SelectReason(guild_id=guild.id, include_custom=False, timeout=600)
		await send_response(interaction, "Pick the reason to share with other servers. Your server's own ban keeps its "
		                                 "original wording.", view=view, ephemeral=True)
		if await view.wait() or view.interaction is None :
			return
		reason = view.get_reason()
		if not reason or reason == "custom" :
			await send_response(view.interaction, "No reason was picked, nothing was shared.", ephemeral=True)
			return
		evidence = None
		if view.requires_evidence() :
			evidence = await ask_for_message(view.interaction,
			                                 evidence_message_template.format(user=user.name, ban_id=self.wait_id))
			if evidence is False :
				return
		else :
			await view.interaction.response.defer()
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been queued for broadcasting with the standard reason, please "
		                                 f"wait...", ephemeral=True)
		queue().add(self.process(interaction, evidence, reason_override=reason), priority=2)

	# ============================================================
	@button(label="Log only", custom_id="silent", style=discord.ButtonStyle.primary)
	async def silent(self, interaction: discord.Interaction, button: button) :
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been silently stored, servers will still see this ban when the user joins or if they look up the user.", ephemeral=True)
		await self.process(interaction, silent=True)

	# ============================================================
	@button(label="Log with Proof", custom_id="silent_with_proof", style=discord.ButtonStyle.primary)
	async def silent_with_proof(self, interaction: discord.Interaction, button: button) :
		data = await self.get_data(interaction)
		if data is None :
			return
		guild, user, ban = data
		evidence = await ask_for_message(interaction, evidence_message_template.format(user=user.name, ban_id=self.wait_id))
		if evidence is False :
			return
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been silently stored, servers will still see this ban when the user joins or if they look up the user.", ephemeral=True)
		queue().add(self.process(interaction, evidence, silent=True), priority=2)

	# ============================================================
	@button(label="Hide Ban", custom_id="hide", style=discord.ButtonStyle.danger)
	async def hidden(self, interaction: discord.Interaction, button: button) :
		await self.disable_buttons(interaction)
		await send_response(interaction, f"Your ban has been hidden, other servers can't view the ban.", ephemeral=True)
		await self.process(interaction, hidden=True)

	# ============================================================
	@button(label="reactivate buttons", custom_id="reactivate_buttons", style=discord.ButtonStyle.secondary)
	async def reactivate_buttons(self, interaction: discord.Interaction, button: button) :
		for child in self.children :
			child.disabled = False
		await interaction.message.edit(view=self)

	# ============================================================
	async def disable_buttons(self, interaction: discord.Interaction) :
		for child in self.children :
			if child.custom_id == "reactivate_buttons" :
				continue
			child.disabled = True
		await interaction.message.edit(view=self)

	# ============================================================
	async def process(self, interaction, evidence=None, hidden=False, silent=False, reason_override: str | None = None) :
		"""reason_override: a catalogue reason to share instead of the Discord ban's own (share_standard). Everything
		below - the ban check, the stored record, the broadcast - then uses it."""
		data = await self.get_data(interaction)
		if data is None :
			return
		guild, user, ban = data
		if reason_override :
			ban = ban._replace(reason=reason_override)
		guild_db = ServerTransactions().get(guild.id)

		staff_member: discord.User = await self.get_staff_member(guild, user)
		message: discord.Message = interaction.message
		# An old prompt can outlive an unban: the ban stored below then replaces the lifted record.
		await staffcopies.delete_lifted_copies(interaction.client, user.id + guild.id)
		# check is ban has to be hidden

		if hidden :
			queue().add(Bans().add_ban(user.id, guild.id, ban.reason, staff_member.name, status=ban_status.HIDDEN,
			                           check_result="Hidden button", reason_code=ban_status.HIDDEN_BY_SERVER,
			                           approved_by=BanTransactions.approver(interaction.user)), priority=2)
			await send_response(interaction, f"Ban for {user.mention} has been successfully hidden.", ephemeral=True)
			await self.delete_message(interaction.message)
			return
		# check if the ban has a checklisted word, and takes action based on action type
		wait_id = Bans().create_ban_id(user.id, guild.id)
		checkListCheckType: str|None
		checkListResult: str|None
		ban_checker = BanChecker(
			interaction.client,
			ban,
		)
		await ban_checker.run()
		checkListCheckType = ban_checker.get_status()
		checkListResult = ban_checker.get_reason()
		logging.info(f"[Ban Buttons] {user.id} banned in {interaction.guild.name}({interaction.guild.id}) with "
		             f"status: {checkListCheckType} ({checkListResult})")

		if checkListCheckType and checkListCheckType.lower() == "hide":
			await self.sendDeniedEmbed(interaction, ban, checkListResult)
			queue().add(Bans().add_ban(user.id, guild.id, (ban.reason or "") + " (HIDDEN DUE TO BLOCKLIST)", staff_member.name,
			                           status=ban_status.HIDDEN, check_result="Hidden by automod",
			                           reason_code=ban_status.HIDDEN_BY_RULE), priority=2)
			return


		# SHORT goes to staff review too. It used to fall through to the approve-and-broadcast branch
		# below, so every short reason ("alt", "[silent]raiding") was shared the moment a moderator
		# clicked Broadcast - the review notice for "Short ban reason" in verification_notification
		# was never reached.
		if checkListCheckType in (BanCheckerStatus.REVIEW, BanCheckerStatus.SHORT) :

			channel = interaction.client.get_channel(int(os.getenv("BANS")))
			queue().add(Bans().add_ban(user.id, guild.id, ban.reason, staff_member.name, check_result=checkListResult), priority=2)
			if evidence :
				queue().add(self.provide_proof(interaction, evidence), priority=2)
			queue().add(self.status(interaction.client, guild, user, "waiting_approval", ban.reason, word=checkListResult,
			                        message=message, silent=silent), priority=2)
			proof_count = ProofTransactions().count(ban_id=wait_id)
			embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})",
			                      description=f"{ban.reason}")
			embed.add_field(name="flagged word", value=checkListResult, inline=False)
			if proof_count > 0 :
				embed.add_field(name="Evidence attached", value=f"{proof_count} piece{'s' if proof_count > 1 else ''} of evidence attached", inline=False)
			embed.set_footer(text=f"invite: {guild_db.invite} To approve it manually: /approve_ban {wait_id} ")
			queue().add(staffcopies.send_tracked(wait_id,
				send_message(channel, f"<@&{os.getenv('STAFF_ROLE')}>", embed=embed,
				             view=BanApproval(interaction.client, wait_id, True, silent=silent))), priority=1)
			return

		# The origin server's moderator approves sharing their own ban; record who pressed the button.
		queue().add(Bans().add_ban(user.id, guild.id, ban.reason, staff_member.name, status=ban_status.APPROVED, check_result=checkListResult,
		                           approved_by=BanTransactions.approver(interaction.user, via=f"share prompt in {guild.id}")),
		            priority=2)

		if evidence :
			queue().add(self.provide_proof(interaction, evidence), priority=2)
		if silent :
			await send_response(interaction,
			                    f"Ban silently stored for {user.mention}! Other servers may see it when a user joins but it will not be broadcasted.",
			                    ephemeral=True)
			# The prompt can be deleted by a moderator while this waits in the queue; that used to abort
			# here and skip informing the user.
			await self.delete_message(interaction.message)
			queue().add(inform_user(guild, user), 0)

			return
		embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})",
		                      description=f"{ban.reason}")
		embed.set_footer(text=f"Server Invite: {guild_db.invite} Staff member: {staff_member} ban ID: {wait_id}")
		queue().add(Bans().check_guilds(interaction, interaction.client, guild, user, embed, wait_id), priority=2)
		queue().add(self.status(interaction.client, guild, user), priority=0)


	# ============================================================
	async def provide_proof(self, interaction, evidence) :
		if not evidence :
			return
		channel = interaction.client.get_channel(int(os.getenv("BANS")))
		queue().add(EvidenceController.add_evidence(interaction, evidence, self.wait_id, self.user), priority=2)

	# ============================================================
	async def check_checklisted_words(self, ban) :
		found = None
		checklist: list = await Configer.get_checklist()
		if checklist :
			for word in checklist :
				if word.lower() in ban.reason.lower() :
					found = word
		return found

	# ============================================================
	async def get_staff_member(self, guild, user) :
		async for entry in guild.audit_logs(limit=100, action=discord.AuditLogAction.ban) :
			if entry.target.id == user.id :
				if entry.user.bot :
					return guild.owner
				return entry.user

	# ============================================================
	async def verification_notification(self, banreason, bot, guild, user, word, message: discord.Message = None,
	                                    silent=False) :
		modchannel = await ConfigData().get_channel(guild, "modchannel", optional=True)
		supportguild = bot.get_guild(bot.SUPPORTGUILD)
		support_invite = await Bans().create_invite(bot, supportguild)
		if word in ["Short ban reason", "BanWatch Staff Member"]:
			if message :
				await message.edit(content=f"This ban has been submitted to be reviewed, we review short bans to ensure the quality of the shared bans. You don't have to do anything else!", view=None)
				return
			await send_message(modchannel,
			                   f"This ban has been submitted to be reviewed, we reviewbans to ensure the quality of the shared bans. You don't have to do anything else!")
			return

		verembed = discord.Embed(title=f"ban for {user}({user.id}) was flagged for review",
		                         description=f"{banreason}\n\n"
		                                     f"Flagged word: {word}. We review bans with serious accusations to ensure they are legitimate.")
		verembed.set_footer(
			text=f"Please supply evidence by using the /evidence add commmand, or by joining our support server (18+).\n\n{'This ban is not broadcasted on approval' if silent else None}")
		if message :
			await message.edit(content=f"-# You can join our support server by [clicking here to join]({support_invite}).",
			                   embed=verembed, view=None)
			return
		await send_message(modchannel, f"-# You can join our support server by [clicking here to join]({support_invite}).",
		                   embed=verembed)

	# ============================================================
	async def status(self, bot, guild, user: discord.User, status="queued", banreason=None, word=None, message=None,
	                 silent=False) :
		"""informs user is the ban has been approved or is in queue"""
		channel = await ConfigData().get_channel(guild, "modchannel", optional=True)
		if status == "waiting_approval" :
			await self.verification_notification(banreason, bot, guild, user, word=word, message=message, silent=silent)
			return
		message: discord.Message = await channel.send(f"Your ban for {user.mention} is currently: {status}.")
		queue().add(
			message.edit(content=f"Your ban for {user.mention} has been successfully broadcasted to other servers."))


	# ============================================================
	async def sendDeniedEmbed(self, interaction, ban: discord.BanEntry, checkListResult: str):
		embed = discord.Embed(
			title=f"Your ban for {ban.user.name}({ban.user.id}) has been denied.)",
			description=f"{ban.user.mention} has been denied as it contains content we do not allow to be shared. Please reban this user without the content.",
		)
		embed.add_field(name="Offending content", value=checkListResult)
		embed.set_footer(text="To prevent abuse of the system, we try to filter out certain words. Please open a ticket in our support server if you need help.")
		await send_message(interaction.channel, embed=embed)


	# ============================================================
	async def checkFlaggedTerms(self, target):
		checks = {
			"reviewCheck"      : TermsChecker("review", target),
			"countReviewCheck" : TermsChecker("countreview", target),
			"blockCheck"       : TermsChecker("block", target),
			"blockReviewCheck" : TermsChecker("countblock", target),
		}
		for key, val in checks.items() :
			val: TermsChecker
			if val.getReviewStatus() == "":
				continue
			return val.getResults()
		return None, None

	# ============================================================
	async def on_error(self, interaction: Interaction, error: Exception, item: Item[Any], /) -> None:
		logging.error(f"BanOptionButtons error on {getattr(item, 'custom_id', item)}: {error}", exc_info=error)
		await send_response(interaction, f"An error has occurred: {error}")