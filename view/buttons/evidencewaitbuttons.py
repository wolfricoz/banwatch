"""The buttons on the daily post about a ban that waits for evidence from its server (classes/tasks.py).

Staff don't have to do anything there: the ban stays hidden until the server adds evidence. The buttons are for deciding
without the server. "Verify" needs evidence like it does everywhere, so it asks staff for it when none is on record, and
then shares the ban. "Hide" rejects the ban, as "Hide Ban" does in the review queue.

The ban id is in the embed footer, so the buttons keep working after a restart (main.py registers the view).
"""
import logging
import re

import discord
from discord_py_utilities.messages import send_response

from classes import banreports, staffcopies
from classes.access import AccessControl
from classes.bans import Bans
from classes.evidence import EvidenceController
from classes.prompts import ask_for_message
from classes.queue import queue
from data.variables.messages import evidence_message_template
from database.transactions.BanTransactions import BanTransactions
from resources.bans import ban_status
from view.base.secureview import SecureView


class EvidenceWaitButtons(SecureView) :
	"""Verify or hide a ban that waits for evidence; see the module docstring."""

	def __init__(self) :
		super().__init__(timeout=None)

	# ============================================================
	@discord.ui.button(label="Verify", style=discord.ButtonStyle.success, custom_id="evidence_wait_verify")
	async def verify(self, interaction: discord.Interaction, button: discord.ui.Button) :
		await interaction.response.defer(ephemeral=True)
		ban = await self.load_ban(interaction)
		if ban is None :
			return
		bot, ban_id = interaction.client, ban.ban_id
		guild = bot.get_guild(ban.gid)
		if guild is None :
			await send_response(interaction, "BanWatch is no longer in this server, so the ban can't be shared. "
			                                 "Nothing was changed.", ephemeral=True)
			return
		user = bot.get_user(ban.uid) or await bot.fetch_user(ban.uid)
		if not ban.proof :
			evidence = await ask_for_message(interaction, evidence_message_template.format(user=user.name, ban_id=ban_id))
			# Cancelled or timed out.
			if evidence is False :
				return
			# The prompt can be open for minutes: the server or another staff member may have been first.
			if await self.load_ban(interaction) is None :
				return
			_, proof = await EvidenceController.create_evidence_entry(ban_id, evidence, interaction, ban.uid)
			if proof is None :
				await send_response(interaction, "The evidence could not be stored. Nothing was changed.", ephemeral=True)
				return

		approver = BanTransactions.approver(interaction.user)
		# Before the broadcast: check_guilds() does not share a ban that is still concealed.
		if not BanTransactions().set_status(ban_id, ban_status.VERIFIED, approver, ban_status.DECIDED) :
			await send_response(interaction, "This ban was lifted or removed. Nothing was changed.", ephemeral=True)
			return
		await self.close_post(interaction, ban_id, "Verified")
		embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})", description=f"{ban.reason}")
		# Same wording as in the review queue (compliance/04-dpia.md, action 15).
		embed.add_field(name="Evidence reviewed by Banwatch staff",
		                value="Staff checked that the evidence supports this reason. Banwatch does not establish what "
		                      "happened; the ban is the reporting server's decision.")
		embed.set_footer(text=f"Server Invite: {ban.guild.invite} Server Owner: {guild.owner} ban ID: {ban_id}. ")
		await Bans().check_guilds(None, bot, guild, user, embed, ban_id, verified=True, approved_by=approver, decided=True)
		queue().add(Bans().notify_origin_server(bot, ban_id), priority=0)
		await banreports.decided(bot, ban_id, interaction.user.id)
		await send_response(interaction, f"Ban `{ban_id}` is verified and shared with other servers.", ephemeral=True)

	# ============================================================
	@discord.ui.button(label="Hide", style=discord.ButtonStyle.danger, custom_id="evidence_wait_hide")
	async def hide(self, interaction: discord.Interaction, button: discord.ui.Button) :
		await interaction.response.defer(ephemeral=True)
		ban = await self.load_ban(interaction)
		if ban is None :
			return
		bot, ban_id = interaction.client, ban.ban_id
		if not BanTransactions().set_status(ban_id, ban_status.REJECTED, BanTransactions.approver(interaction.user),
		                                    ban_status.DECIDED) :
			await send_response(interaction, "This ban was lifted or removed. Nothing was changed.", ephemeral=True)
			return
		await self.close_post(interaction, ban_id, "Hidden")
		await banreports.decided(bot, ban_id, interaction.user.id)
		await self.post_denied(interaction, ban)
		await send_response(interaction, f"Ban `{ban_id}` stays hidden and no longer waits for evidence.", ephemeral=True)

	# ============================================================
	@staticmethod
	async def load_ban(interaction: discord.Interaction) :
		"""The ban of this post while it still waits for evidence. Otherwise tells the staff member why not, and
		returns None: a post from an earlier day can be about a ban that was decided since."""
		if not AccessControl().access_all(interaction.user.id) :
			await send_response(interaction, "You don't have permission to do that!", ephemeral=True)
			return None
		ban_id = int(re.search(r"\d+", interaction.message.embeds[0].footer.text).group())
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			await send_response(interaction, "This ban record is gone.", ephemeral=True)
			return None
		if BanTransactions().in_review(ban) :
			await send_response(interaction, "This ban is in the review queue now: decide on it there.", ephemeral=True)
			return None
		if ban.status not in ban_status.EVIDENCE_REQUESTED :
			await send_response(interaction, f"This ban no longer waits for evidence; it is now "
			                                 f"{ban_status.LABELS[ban.status].lower()}. Nothing was changed.", ephemeral=True)
			return None
		return ban

	# ============================================================
	@staticmethod
	async def close_post(interaction: discord.Interaction, ban_id: int, action: str) -> None :
		"""Records the decision on the post and disables its buttons. A failure must not stop the decision."""
		view = EvidenceWaitButtons()  # not self: one registered view serves every post
		for child in view.children :
			child.disabled = True
		embed = interaction.message.embeds[0]
		embed.add_field(name=action, value=f"by {interaction.user.mention}", inline=False)
		try :
			await interaction.message.edit(embed=embed, view=view)
		except discord.HTTPException as e :
			logging.warning(f"Could not update the evidence post of ban {ban_id}: {e}")

	# ============================================================
	@staticmethod
	async def post_denied(interaction: discord.Interaction, ban) -> None :
		"""BanWatch's own record in the denied channel, as for a ban hidden in the review queue."""
		channel = interaction.client.get_channel(interaction.client.DENIALCHANNEL)
		if channel is None :
			return
		embed = discord.Embed(title=interaction.message.embeds[0].title, description=f"{ban.reason}")
		embed.set_footer(text="Ban Hidden")
		try :
			await staffcopies.track(ban.ban_id, await channel.send(embed=embed))
		except discord.HTTPException as e :
			logging.warning(f"Could not post the hide of ban {ban.ban_id} in the denied channel: {e}")
