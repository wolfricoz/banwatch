from typing import Any, List

import discord
from discord_py_utilities.bans import ban_user
from discord_py_utilities.messages import send_message, send_response

from classes.bans import Bans
from classes.configdata import ConfigData
from classes.prompts import ask_for_message
from classes.queue import queue
from classes.warnings.evidence import WarningEvidence
from data.config.mappings import Channels
from data.variables.messages import evidence_warning_message_template
from database.current import Warnings
from database.transactions.WarningTransactions import WarningTransactions
from view.buttons.confirm import Confirm


class WarningManager(discord.ui.LayoutView) :
	"""This is the 2.0 embed layout for managing user warnings with pagination."""

	def __init__(self, user: discord.User, warnings: List["Warnings"],
	             elsewhere: list[tuple[str, List["Warnings"]]] | None = None) :
		"""elsewhere: per other server of the owner, its name and warnings (classes/warnings/shared.py). Read-only."""
		super().__init__(timeout=None)

		self.user = user
		# Warning id -> the name of the other server it is from.
		self.shared_from = {warning.id : name for name, found in elsewhere or [] for warning in found}
		warnings = [*warnings, *(warning for _, found in elsewhere or [] for warning in found)]
		self.warnings = warnings
		self.current_page = 0
		self.total_pages = len(warnings)

		# 1. Create the TextDisplay container for our warning data
		self.text_display = discord.ui.Container(
			discord.ui.TextDisplay(content=self.get_display_content())
		)

		# 2. Create the ActionRow containers manually
		self.row_0 = discord.ui.ActionRow()  # For pagination controls
		self.row_1 = discord.ui.ActionRow()  # For moderation action items

		# 3. Define the button instances
		if warnings:
			self.prev_page = discord.ui.Button(
				label="◀",
				style=discord.ButtonStyle.secondary,
				custom_id="warn_prev"
			)
			self.prev_page.callback = self.prev_page_callback

			self.next_page = discord.ui.Button(
				label="▶",
				style=discord.ButtonStyle.secondary,
				custom_id="warn_next"
			)
			self.next_page.callback = self.next_page_callback

			self.add_evidence_btn = discord.ui.Button(
				label="Add Evidence",
				style=discord.ButtonStyle.primary,
				custom_id="warn_add_evidence"
			)
			self.add_evidence_btn.callback = self.add_evidence_callback

			self.view_evidence_btn = discord.ui.Button(
				label="view Evidence",
				style=discord.ButtonStyle.primary,
				custom_id="view_add_evidence"
			)
			self.view_evidence_btn.callback = self.view_evidence_callback

			self.delete_btn = discord.ui.Button(
				label="Delete",
				style=discord.ButtonStyle.danger,
				custom_id="warn_delete"
			)
			self.delete_btn.callback = self.delete_warning_callback

			self.ban_btn = discord.ui.Button(
				label="Ban User",
				style=discord.ButtonStyle.danger,
				custom_id="warn_ban"
			)
			self.ban_btn.callback = self.ban_user_callback

			# 4. Pack buttons into their respective ActionRows
			self.row_0.add_item(self.prev_page)
			self.row_0.add_item(self.next_page)

			self.row_1.add_item(self.add_evidence_btn)
			self.row_1.add_item(self.view_evidence_btn)
			self.row_1.add_item(self.delete_btn)
			self.row_1.add_item(self.ban_btn)

			# 5. Add components directly to the LayoutView (Text first, then buttons)
			self.add_item(self.text_display)
			self.add_item(self.row_0)
			self.add_item(self.row_1)

		# Update button states right at initialization
		self.update_button_states()

	# ============================================================
	def get_display_content(self) -> str :
		"""Generates the Markdown string content for the TextDisplay layer."""
		if not self.warnings :
			return f"### Manage {self.user.global_name}'s Warnings\nThis user has no warnings."

		current_warning = self.warnings[self.current_page]
		shared_from = self.shared_from.get(current_warning.id)
		origin = f"**From:** {shared_from} (read-only, does not count here)\n" if shared_from else ""

		# Using markdown formatting for a clean v2 display interface
		content = (
			f"### Managing {self.user.global_name} ({self.user.id})'s Warnings\n"
			f"**Warning ID:** {current_warning.id}\n"
			f"**Guild ID:** {current_warning.guild_id}\n"
			f"{origin}"
			f"**Reason:** {current_warning.reason}\n\n"
			f"*Warning {self.current_page + 1} of {self.total_pages}*"
		)
		return content

	# ============================================================
	def create_embed(self) -> discord.Embed :
		"""Generates the background card embed for layout context."""
		embed = discord.Embed(color=discord.Color.orange())
		return embed

	# ============================================================
	def update_button_states(self) :
		"""Helper to enable/disable buttons based on the current page."""
		for button in (self.add_evidence_btn, self.view_evidence_btn, self.delete_btn, self.ban_btn) :
			button.disabled = not self.warnings or self.on_shared_page()
		if self.total_pages <= 1 :
			self.prev_page.disabled = True
			self.next_page.disabled = True
			return

		self.prev_page.disabled = self.current_page == 0
		self.next_page.disabled = self.current_page == self.total_pages - 1

	# ============================================================
	def on_shared_page(self) -> bool :
		return bool(self.warnings) and self.warnings[self.current_page].id in self.shared_from

	# ============================================================
	async def interaction_check(self, interaction: discord.Interaction) -> bool :
		"""The message can be in a channel everyone reads, so the buttons need the permission the command needs."""
		if not interaction.permissions.manage_messages :
			await send_response(interaction, "You need the **Manage Messages** permission to do this.", ephemeral=True)
			return False
		return True

	# ============================================================
	async def refuse_shared(self, interaction: discord.Interaction) -> bool :
		"""The buttons are off on a shared warning, but a click can still arrive from the page before it."""
		if self.warnings and not self.on_shared_page() :
			return False
		await send_response(interaction, "Only the server that gave this warning can change it.", ephemeral=True)
		return True

	# ============================================================
	async def update_view(self, interaction: discord.Interaction) :
		"""Updates the text container and components after page change."""
		self.update_button_states()



		# Crucial for v2 components: update the content of the TextDisplay before editing
		self.text_display.children[0].content = self.get_display_content()



		await interaction.response.edit_message(view=self)

	# --- CALLBACKS ---

	# ============================================================
	async def prev_page_callback(self, interaction: discord.Interaction) :
		if self.current_page > 0 :
			self.current_page -= 1
			await self.update_view(interaction)
		else :
			await interaction.response.defer()

	# ============================================================
	async def next_page_callback(self, interaction: discord.Interaction) :
		if self.current_page < self.total_pages - 1 :
			self.current_page += 1
			await self.update_view(interaction)
		else :
			await interaction.response.defer()

	# ============================================================
	async def add_evidence_callback(self, interaction: discord.Interaction) -> Any :
		if await self.refuse_shared(interaction) :
			return None
		current_warning: Warnings = self.warnings[self.current_page] if self.warnings else None
		evidence_channel: discord.TextChannel = await ConfigData().get_channel(interaction.guild, Channels.WARNING_EVIDENCE_ARCHIVE, True)
		if not isinstance(evidence_channel, (discord.TextChannel, discord.Thread)) :
			return await send_response(interaction, f"[Config Missing] No evidence archive is set, please set it with /config change")
		evidence: discord.Message | bool = await ask_for_message(interaction, evidence_warning_message_template.format(user=self.user.name, warning_id=current_warning.id))
		if not isinstance(evidence, discord.Message) :
			return send_response(interaction, f"Adding evidence has been cancelled.")
		manager = WarningEvidence(current_warning)
		await manager.create_evidence(evidence, evidence_channel)
		# clean up the message
		queue().add(evidence.delete(), 0)
		return None

	# ============================================================
	async def view_evidence_callback(self, interaction: discord.Interaction) -> None :
		if await self.refuse_shared(interaction) :
			return None
		manager = WarningEvidence(self.warnings[self.current_page])
		evidence_channel: discord.TextChannel = await ConfigData().get_channel(interaction.guild, Channels.WARNING_EVIDENCE_ARCHIVE, True)
		await send_response(interaction, f"Fetching evidence...", ephemeral=True)

		if not isinstance(evidence_channel, (discord.TextChannel, discord.Thread)) :
			return await send_response(interaction, f"[Config Missing] No evidence archive is set, please set it with /config change")
		await manager.fetch_evidence(evidence_channel, interaction.channel)

		return None


	# ============================================================
	async def delete_warning_callback(self, interaction: discord.Interaction) :
		if await self.refuse_shared(interaction) :
			return
		current_warning = self.warnings[self.current_page] if self.warnings else None
		WarningTransactions().delete_warning(current_warning.id)
		self.warnings.pop(self.current_page)
		self.current_page = max(0, self.current_page - 1)
		self.total_pages = len(self.warnings)
		await self.update_view(interaction)
		await send_message(interaction.channel,
			f"{interaction.user.mention} deleted warning `{current_warning.reason}` from {self.user.global_name}.",
		)

	# ============================================================
	async def ban_user_callback(self, interaction: discord.Interaction) :
		if not interaction.permissions.ban_members :
			return await send_response(interaction, "You need the **Ban Members** permission to do this.", ephemeral=True)
		if await self.refuse_shared(interaction) :
			return
		current_warning = self.warnings[self.current_page]
		confirm = Confirm()
		# Confirm that you want to ban
		await confirm.send_confirm(interaction, f"Do you want to ban {self.user.name} with reason:\n`{current_warning.reason}`")
		if not confirm.value:
			return

		# Ban the user
		await ban_user(interaction, self.user, "", current_warning.reason, ban_class=Bans())
