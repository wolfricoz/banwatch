"""The buttons under evidence that waits for a staff decision (classes/evidencereview.py).

Everything a button needs is in its custom_id, so the posts keep working after a restart: the action, the evidence id,
and the mark the evidence had when the post was made. A button on an outdated post is refused.
"""
import re

import discord

from classes import evidencereview
from classes.access import AccessControl
from classes.queue import queue
from database.current import Proof
from database.transactions.ProofTransactions import CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, ProofTransactions
from view.buttons.confirm import Confirm

DELETE = "delete"
BUTTONS = {
	PUBLIC       : ("Public", discord.ButtonStyle.success),
	CONFIDENTIAL : ("Confidential", discord.ButtonStyle.primary),
	HIDDEN       : ("Hidden", discord.ButtonStyle.secondary),
	DELETE       : ("Delete", discord.ButtonStyle.danger),
}


class EvidenceDecision(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"evidence:(?P<action>[a-z]+):(?P<proof_id>\d+):(?P<expected>[a-z]+)") :
	"""One decision button of an evidence review post."""

	def __init__(self, action: str, proof_id: int, expected: str) :
		label, style = BUTTONS[action]
		super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"evidence:{action}:{proof_id}:{expected}"))
		self.action = action
		self.proof_id = proof_id
		self.expected = expected

	# ============================================================
	@classmethod
	async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match) :
		return cls(match["action"], int(match["proof_id"]), match["expected"])

	# ============================================================
	async def callback(self, interaction: discord.Interaction) :
		if not AccessControl().access_all(interaction.user.id) :
			return await interaction.response.send_message("Only BanWatch staff can review evidence.", ephemeral=True)
		if self.action == DELETE :
			return await self.delete(interaction)
		await interaction.response.defer(ephemeral=True)
		if not evidencereview.mark(self.proof_id, self.action, interaction.user.id, self.expected) :
			return await interaction.followup.send(self.conflict(), ephemeral=True)
		queue().add(evidencereview.after_mark(interaction.client, self.proof_id, interaction.user.mention), priority=2)
		await interaction.followup.send(
			f"Evidence marked {evidencereview.LABELS[self.action].lower()}. {evidencereview.EXPLANATIONS[self.action]}",
			ephemeral=True)

	# ============================================================
	async def delete(self, interaction: discord.Interaction) -> None :
		"""Deletes the evidence for good, after a second press."""
		if not await Confirm(timeout=60).send_confirm(interaction, "Delete this evidence for good? This can't be undone.") :
			return
		evidence = ProofTransactions().get_one(self.proof_id)
		if evidence is None or not evidencereview.delete(self.proof_id, interaction.user.id, self.expected) :
			await interaction.followup.send(self.conflict(), ephemeral=True)
			return
		queue().add(evidencereview.after_delete(interaction.client, evidence, interaction.user.mention), priority=2)
		await interaction.followup.send("Evidence deleted.", ephemeral=True)

	# ============================================================
	def conflict(self) -> str :
		return evidencereview.CHANGED if ProofTransactions().get_one(self.proof_id) else evidencereview.GONE


# ============================================================
def review_view(evidence: Proof) -> discord.ui.View :
	"""The decision buttons for evidence with its current mark; the mark it already has is left out."""
	view = discord.ui.View(timeout=None)
	for action in BUTTONS :
		if action != evidence.status :
			view.add_item(EvidenceDecision(action, evidence.id, evidence.status or PENDING))
	return view
