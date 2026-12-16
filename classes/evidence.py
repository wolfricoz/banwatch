import io
import logging
import os

import discord
import requests
from discord_py_utilities.messages import send_message, send_response

from classes import staffcopies
from classes.bans import Bans
from classes.queue import queue
from database.current import Proof
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from view.buttons.CleanupButtons import CleanupButtons


class EvidenceController() :
	NOT_ORIGIN = "Only the server that made this ban and BanWatch staff can add evidence to it."
	REMOVED = "This ban has been removed; evidence can no longer be added to it."
	WRONG_USER = "That ban ID belongs to a different user. Check the user and the ban ID."

	# ============================================================
	@classmethod
	def add_refusal(cls, ban, user_id: int, guild_id: int | None, staff: bool) -> str | None :
		"""Why `/evidence add` must refuse this ban, or None when it may go ahead.

		Only the server that made the ban (its own guild) and BanWatch staff may add evidence: new evidence on a
		hidden or pending ban sends it back to the review queue, so another server must not be able to trigger
		that. A soft-deleted ban takes no evidence, and the typed user must be the ban's own user, so evidence is
		never filed under someone else."""
		if not staff and ban.gid != guild_id :
			return cls.NOT_ORIGIN
		if ban.deleted_at is not None :
			return cls.REMOVED
		if ban.uid != user_id :
			return cls.WRONG_USER
		return None

	# ============================================================
	@staticmethod
	def removed(interaction: discord.Interaction, ban) -> bool :
		"""True (and tells the user) when the ban is soft-deleted: evidence must not send it back to review."""
		if ban.deleted_at is None :
			return False
		logging.info(f"Evidence for removed ban {ban.ban_id} refused.")
		queue().add(send_response(interaction, EvidenceController.REMOVED, ephemeral=True), priority=2)
		return True

	# ============================================================
	@staticmethod
	async def add_evidence(interaction: discord.Interaction, evidence, ban_id: int, user: discord.User) :
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			queue().add(send_response(interaction,
			                          f"Ban ID {ban_id} not found, please check if the user is banned. If this error persists please open a ticket in the support server."), priority=2)
			return
		if EvidenceController.removed(interaction, ban) :
			return
		# Filed under the ban's own user, whoever the caller passed in.
		attachments, result = await EvidenceController.create_evidence_entry(ban_id, evidence, interaction, ban.uid)
		if result is None :
			logging.error(f"Failed to create proof for {ban_id}")
			return
		queue().add(send_message(interaction.channel, f"Proof for {user.name}({user.id}) has been added to the evidence channel."), priority=2)
		del evidence
		ban_entry, embed = await Bans().find_ban_record(interaction.client, ban_id)
		result: Proof
		guild = interaction.client.get_guild(ban.gid)

		if ban.approved is False or ban.hidden is True :
			approval_channel = int(os.getenv('BANS'))
			channel = interaction.client.get_channel(approval_channel)
			user = await interaction.client.fetch_user(ban.uid)
			embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})", description=f"{ban.reason}")
			embed.add_field(name="status", value=f"Approved: {'yes' if ban.approved else 'no'}, hidden: {'yes' if ban.hidden else 'no'}, verified: {'yes' if ban.verified else 'no'}", inline=False)
			embed.set_footer(text=f"Ban ID: {ban_id}")
			# could potentially add buttons to this?
			from view.buttons.banapproval import BanApproval
			# Back to the review queue (intended: new evidence on a hidden ban is how it gets reviewed again).
			# Pull any copies still in other servers' mod channels first: a pending ban is not shared, and once
			# it is no longer hidden /staff pull_hidden_copies would not find them. Approval broadcasts it anew.
			await Bans().revoke_bans(interaction.client, ban_id, None)
			BanTransactions().update(ban_id, hidden=False, approved=False, verified=False)
			view = BanApproval(interaction.client, ban_id)
			queue().add(staffcopies.send_tracked(ban_id, send_message(channel,
			                         f"Ban ID {ban_id} has been updated with new evidence:\n"
			                         f"{result.proof}\n\n"
			                         f"{'-# This ban has been returned to the queue for review.' if ban.hidden else ''}", files=attachments, embed=embed, view=view)))
			return
		if ban_entry is None :
			logging.info(f"pre-banwatch ban {ban_id} added evidence: {result.id}")
			return
		thread = await ban_entry.fetch_thread()
		if thread is None :
			thread = await ban_entry.create_thread(name=f"Evidence for {user.name}({user.id})")
		queue().add(thread.send(f"Ban ID {ban_id} has been updated with new evidence:\n{result.proof}", files=attachments))

	# ============================================================
	@staticmethod
	async def add_evidence_standalone(interaction: discord.Interaction, ban_id: int, user: discord.User, text: str, attachments: list[discord.Attachment]) :
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			queue().add(send_response(interaction,
			                          f"Ban ID {ban_id} not found, please check if the user is banned. If this error persists please open a ticket in the support server."), priority=2)
			return
		if EvidenceController.removed(interaction, ban) :
			return
		# Filed under the ban's own user, whoever the caller passed in.
		attachments, result = await EvidenceController.create_evidence_entry_standalone(ban_id, interaction, ban.uid, text, attachments)
		if result is None :
			logging.error(f"Failed to create proof for {ban_id}")
			return
		queue().add(send_message(interaction.channel, f"Proof for {user.name}({user.id}) has been added to the evidence channel."), priority=2)
		ban_entry, embed = await Bans().find_ban_record(interaction.client, ban_id)
		result: Proof
		guild = interaction.client.get_guild(ban.gid)

		if ban.approved is False or ban.hidden is True :
			approval_channel = int(os.getenv('BANS'))
			channel = interaction.client.get_channel(approval_channel)
			user = await interaction.client.fetch_user(ban.uid)
			embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})", description=f"{ban.reason}")
			embed.add_field(name="status", value=f"Approved: {'yes' if ban.approved else 'no'}, hidden: {'yes' if ban.hidden else 'no'}, verified: {'yes' if ban.verified else 'no'}", inline=False)
			embed.set_footer(text=f"Ban ID: {ban_id}")
			# could potentially add buttons to this?
			from view.buttons.banapproval import BanApproval

			view = BanApproval(interaction.client, ban_id)

			queue().add(staffcopies.send_tracked(ban_id, send_message(channel,
			                         f"Ban ID {ban_id} has been updated with new evidence:\n"
			                         f"{result.proof}\n\n"
			                         f"{'**This ban is currently hidden, use /staff banvisibility ban_id: hide: if you wish to edit visibility status**' if ban.hidden else ''}", files=attachments, embed=embed, view=view)))
			return
		if ban_entry is None :
			logging.info(f"pre-banwatch ban {ban_id} added evidence: {result.id}")
			return
		thread = await ban_entry.fetch_thread()
		if thread is None :
			thread = await ban_entry.create_thread(name=f"Evidence for {user.name}({user.id})")
		queue().add(thread.send(f"Ban ID {ban_id} has been updated with new evidence:\n{result.proof}", files=attachments))

	# ============================================================
	@staticmethod
	async def create_evidence_entry_standalone(ban_id, interaction: discord.Interaction, user_id:int, text: str, attachments: list[discord.Attachment]) :
		snapshot_message = None
		attachments = [await a.to_file() for a in attachments if a is not None]
		evidence_channel = interaction.client.get_channel(int(os.getenv("EVIDENCE")))
		reason = f"Evidence for {ban_id}: \n```{text}```"
		stored: discord.Message = await send_message(evidence_channel, reason, files=attachments)
		attachments = [await a.to_file() for a in stored.attachments if a is not None]
		attachments_urls = [a.url for a in stored.attachments]
		result = ProofTransactions().add(ban_id=ban_id, user_id=user_id, proof=reason,
		                                 attachments=attachments_urls)
		return attachments, result


	# ============================================================
	@staticmethod
	async def create_evidence_entry(ban_id, evidence: discord.Message, interaction: discord.Interaction, user_id:int, log_evidence:bool=True) :
		snapshot_message = None
		attachments = [await a.to_file() for a in evidence.attachments]
		evidence_channel = interaction.client.get_channel(int(os.getenv("EVIDENCE")))
		if evidence.message_snapshots:
			snapshot_attach = [await a.to_file() for a in evidence.message_snapshots[0].attachments]
			attachments.extend(snapshot_attach)
			snapshot_message = evidence.message_snapshots[0].content
		reason = f"Evidence for {ban_id}: \n```{evidence.content} {f'forwarded: {snapshot_message}' if snapshot_message else ''}```"
		if log_evidence:
			stored = await send_message(evidence_channel, reason, files=attachments)
		else:
			stored = evidence
		attachments = [await a.to_file() for a in stored.attachments]
		attachments_urls = [a.url for a in stored.attachments]
		result = ProofTransactions().add(ban_id=ban_id, user_id=user_id, proof=f"{evidence.content} {f'forwarded: {snapshot_message}' if snapshot_message else ''}",
		                                 attachments=attachments_urls)

		if log_evidence is False:
			return attachments, result
		try:
			await evidence.delete()
		except discord.NotFound:
			# Already deleted (by the poster or a moderator) while this waited in the queue. Raising here
			# aborted add_evidence after the proof was saved, so staff never got the evidence (BANWATCH-29).
			pass
		except discord.Forbidden:
			await send_message(interaction.channel, "Failed to clean up evidence in channel, please grant me the ability to manage messages.")
		return attachments, result

	# Deprecated
	# async def retrieve_proof(self, evidence: Proof) :
	# 	"""Gets image from discord CDN and then creates a discord.File"""
	# 	if len(evidence.get_attachments()) <= 0 :
	# 		return None
	# 	attachments = []
	# 	for i, url in enumerate(evidence.get_attachments()) :
	# 		response = requests.get(url, stream=True)
	# 		if response.status_code != 200 :
	# 			continue
	# 		image_data = io.BytesIO(response.content)
	# 		image_data.seek(0)
	# 		attachments.append(discord.File(image_data, filename=f"image_{i}.jpg"))
	# 	return attachments

	# ============================================================
	async def send_proof(self, interaction: discord.Interaction, entries: list, ban_id: int) :
		if not entries :
			await send_response(interaction, f"No proof available for ban id: {ban_id}! Please reach out to the server where the user is banned. ")
			return
		await send_response(interaction, f"Succesfully retrieved proof!", ephemeral=True)
		await send_message(interaction.channel, f"## __Proof for {ban_id}__")
		evidence: Proof
		for evidence in entries :
			proof = '\n'.join(evidence.get_attachments())
			content = (f"**{evidence.ban_id}**:"
			           f"\n**ban reason**: {evidence.ban.reason}"
			           f"\n**Provided Proof**: {evidence.proof}"
			           f"\n**attachments:**\n {proof}")
			buttons = CleanupButtons()
			await send_message(interaction.channel, content, view=buttons)
