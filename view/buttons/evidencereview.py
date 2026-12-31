"""The buttons under evidence that waits for a staff decision (classes/evidencereview.py).

Everything a button needs is in its custom_id, so the posts keep working after a restart: the action, the evidence id,
and the mark the evidence had when the post was made. A button on an outdated post is refused.

The posts in the review channel also have "Verify ban" and "Hide ban" (EvidenceBanDecision, classes/banreview.py). A ban
needs approved evidence to be verified, so "Verify ban" first asks who may see this piece and marks it.
"""
import re
from functools import partial

import discord

from classes import banreview, evidencereview
from classes.access import AccessControl
from classes.queue import queue
from database.current import Proof
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, ProofTransactions
from resources.bans import ban_status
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


# ============================================================
BAN_BUTTONS = {
	banreview.VERIFY : ("Verify ban", discord.ButtonStyle.success),
	banreview.HIDE   : ("Hide ban", discord.ButtonStyle.danger),
}


class EvidenceBanDecision(discord.ui.DynamicItem[discord.ui.Button],
                          template=r"evidenceban:(?P<action>[a-z]+):(?P<proof_id>\d+):(?P<expected>[a-z]+)") :
	"""A button of an evidence review post that decides on the ban itself."""

	def __init__(self, action: str, proof_id: int, expected: str) :
		label, style = BAN_BUTTONS[action]
		super().__init__(discord.ui.Button(label=label, style=style, row=1,
		                                   custom_id=f"evidenceban:{action}:{proof_id}:{expected}"))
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
			return await interaction.response.send_message("Only BanWatch staff can decide on bans.", ephemeral=True)
		evidence = ProofTransactions().get_one(self.proof_id)
		if evidence is None :
			return await interaction.response.send_message(evidencereview.GONE, ephemeral=True)
		ban = BanTransactions().get(evidence.ban_id, override=True)
		if refusal := banreview.evidence_refusal(interaction.client, ban, self.action) :
			return await interaction.response.send_message(f"{refusal} Nothing was changed.", ephemeral=True)
		if self.action == banreview.HIDE :
			return await self.hide(interaction, evidence.ban_id)
		await self.verify(interaction, evidence.ban_id)

	# ============================================================
	async def hide(self, interaction: discord.Interaction, ban_id: int) -> None :
		"""Hides the ban after a second press. The evidence keeps waiting for its own decision."""
		if not await Confirm(timeout=60).send_confirm(
				interaction, f"Hide ban {ban_id}? Other servers no longer see it, and copies they already have are deleted.") :
			return
		done = await banreview.decide_from_evidence(interaction.client, ban_id, self.action, interaction.user)
		await interaction.followup.send(f"Ban `{ban_id}` is hidden. This evidence still waits for a decision." if done else
		                                "The ban changed in the meantime. Nothing was changed.", ephemeral=True)

	# ============================================================
	async def verify(self, interaction: discord.Interaction, ban_id: int) -> None :
		"""Asks for the mark of this evidence, gives it, and verifies the ban with it."""
		choice = MarkChoice()
		await interaction.response.send_message(
			"Verifying the ban also approves this evidence. Who may see it?\n" + "\n".join(
				f"* **{evidencereview.LABELS[mark]}**: {evidencereview.EXPLANATIONS[mark]}" for mark in MarkChoice.MARKS),
			view=choice, ephemeral=True)
		await choice.wait()
		if choice.mark is None :
			return
		bot = interaction.client
		# The choice can be open for minutes: check the ban again before the evidence is marked for it.
		ban = BanTransactions().get(ban_id, override=True)
		if refusal := banreview.evidence_refusal(bot, ban, self.action) :
			await interaction.followup.send(f"{refusal} Nothing was changed.", ephemeral=True)
			return
		if not evidencereview.mark(self.proof_id, choice.mark, interaction.user.id, self.expected) :
			await interaction.followup.send(
				evidencereview.CHANGED if ProofTransactions().get_one(self.proof_id) else evidencereview.GONE, ephemeral=True)
			return
		queue().add(evidencereview.after_mark(bot, self.proof_id, interaction.user.mention), priority=2)
		done = await banreview.decide_from_evidence(bot, ban_id, self.action, interaction.user)
		marked = f"The evidence is marked {evidencereview.LABELS[choice.mark].lower()}"
		await interaction.followup.send(f"{marked} and ban `{ban_id}` is verified." if done else
		                                f"{marked}, but ban `{ban_id}` could not be verified. Look at the ban again.",
		                                ephemeral=True)


# ============================================================
class MarkChoice(discord.ui.View) :
	"""The marks that approve evidence, shown only to the staff member who verifies its ban."""
	MARKS = (PUBLIC, CONFIDENTIAL, HIDDEN)

	def __init__(self) :
		super().__init__(timeout=300)
		self.mark = None
		for mark in self.MARKS :
			label, style = BUTTONS[mark]
			button = discord.ui.Button(label=label, style=style)
			button.callback = partial(self.pick, mark)
			self.add_item(button)

	# ============================================================
	async def pick(self, mark: str, interaction: discord.Interaction) -> None :
		self.mark = mark
		await interaction.response.edit_message(content="One moment…", view=None)
		self.stop()


# ============================================================
def post_view(evidence: Proof) -> discord.ui.View :
	"""The buttons of a post in the review channel: the decision on the evidence, and on its ban."""
	view = review_view(evidence)
	for action in BAN_BUTTONS :
		if action == banreview.VERIFY and evidence.ban.status == ban_status.VERIFIED :
			continue
		view.add_item(EvidenceBanDecision(action, evidence.id, evidence.status or PENDING))
	return view
