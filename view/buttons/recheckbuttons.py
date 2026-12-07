"""Staff buttons under the weekly ban re-check report in the stats channel (classes/ban/recheck.py).

The view is persistent and keeps no state: every press re-runs the scan, so it acts on the bans
that fail the rules now, not on the list from the day the report was posted. Each press shows the
count and a preview to the developer who pressed it, and nothing changes until they confirm. Only
BanWatch developers (AccessControl.access_dev) can press them; reps and other staff cannot.

  Hide            - hides the "would be hidden or refused today" bans that staff did not verify or
                    edit, the same as /staff hide_flagged.
  Review to queue - sends the "would go to staff review today" bans back to the review queue.
  All to queue    - sends both lists back to the review queue, verified and edited bans left out.

Bans with a review term or possible PII are never hidden in bulk (compliance/04-dpia.md, action 5):
sending them to the queue takes them off the network until staff decide, one by one.
"""
import asyncio
import io
import logging

import discord

from classes.access import AccessControl
from classes.ban import recheck
from view.buttons.confirm import Confirm


class RecheckActions(discord.ui.View) :
	"""Developer actions on the weekly ban re-check report. Persistent; each press re-runs the scan."""

	def __init__(self) :
		super().__init__(timeout=None)

	# ============================================================
	async def interaction_check(self, interaction: discord.Interaction) -> bool :
		if AccessControl().access_dev(interaction.user.id) :
			return True
		await interaction.response.send_message("Only BanWatch developers can use these buttons.", ephemeral=True)
		return False

	# ============================================================
	@discord.ui.button(label="Hide flagged", emoji="🙈", style=discord.ButtonStyle.danger, custom_id="recheck:hide")
	async def hide_button(self, interaction: discord.Interaction, button: discord.ui.Button) :
		await self._run(interaction, "hide")

	# ============================================================
	@discord.ui.button(label="Send review hits to queue", emoji="📥", style=discord.ButtonStyle.primary,
	                   custom_id="recheck:queue_review")
	async def queue_review_button(self, interaction: discord.Interaction, button: discord.ui.Button) :
		await self._run(interaction, "queue_review")

	# ============================================================
	@discord.ui.button(label="Send all to queue", emoji="📥", style=discord.ButtonStyle.secondary,
	                   custom_id="recheck:queue_all")
	async def queue_all_button(self, interaction: discord.Interaction, button: discord.ui.Button) :
		await self._run(interaction, "queue_all")

	# ============================================================
	async def _run(self, interaction: discord.Interaction, action: str) :
		# The scan reads every shared ban and takes longer than Discord's 3-second window.
		await interaction.response.defer(ephemeral=True, thinking=True)
		flagged, scanned = await recheck.scan()
		targets, verb, warning = plan(flagged, action)
		if not targets :
			return await interaction.followup.send(f"Nothing to {verb}: no shared ban that fails the current ban "
			                                       f"rules matches this button any more.", ephemeral=True)

		message = (f"**{len(targets)}** of {scanned} shared bans would be {verb_past(action)} "
		           f"({recheck.count_by_rule(targets)}).\n{recheck.preview(targets)}\n{warning} Continue?")
		_, content = recheck.build_report(targets, scanned)
		view = Confirm(timeout=120)
		await interaction.followup.send(message[:2000], view=view, ephemeral=True,
		                                file=discord.File(io.BytesIO(content.encode("utf-8")), "ban-recheck-action.txt"))
		await view.wait()
		if not view.value :
			return await interaction.followup.send("Cancelled; nothing was changed.", ephemeral=True)

		if action == "hide" :
			done = await asyncio.to_thread(recheck.hide, targets)
		else :
			done = await recheck.return_to_queue(interaction.client, targets)
		logging.info(f"[ban re-check] {interaction.user} ({interaction.user.id}) {verb_past(action)} "
		             f"{done}/{len(targets)} flagged bans.")
		# In the channel, not ephemeral: the rest of staff should see that the report was acted on.
		await interaction.channel.send(f"{done} of {len(targets)} shared bans {verb_past(action)} "
		                               f"({recheck.count_by_rule(targets)}), requested by {interaction.user.mention}.",
		                               allowed_mentions=discord.AllowedMentions.none())


# ============================================================
def plan(flagged: list[recheck.FlaggedBan], action: str) -> tuple[list[recheck.FlaggedBan], str, str] :
	"""The bans a button acts on, the verb for "nothing to ..." and the warning shown before confirming."""
	if action == "hide" :
		return (recheck.select(flagged)[0], "hide",
		        "Hidden bans stop showing in lookups and checks. Verified or edited bans and review hits are left out.")
	queue_note = ("Each ban is reset to pending, so it stops being shared until staff approve it again, and is "
	              "posted to the review channel. Verified and edited bans are left out. Re-approving one "
	              "broadcasts it again.")
	if action == "queue_review" :
		return recheck.queueable(flagged), "send to the queue", queue_note
	return recheck.queueable(flagged, include_hide=True), "send to the queue", queue_note


# ============================================================
def verb_past(action: str) -> str :
	return "hidden" if action == "hide" else "sent back to the review queue"
