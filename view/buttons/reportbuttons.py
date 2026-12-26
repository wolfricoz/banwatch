"""Two-way communication between the reporting user and the banwatch staff (ReportButtons).

The report itself is posted in the staff channel, staff respond with the button which DMs the
reporter. That DM carries the same view, allowing the reporter to respond back to the staff
channel. The ban id in the embed footer is what keeps the conversation routed.

The report is also stored in the database (BanReportTransactions). Two buttons are on the staff-channel posts only:
"Request evidence" hides the ban and asks its server for evidence (classes/evidencerequest.py), for reports that did not
start that by themselves; "Close report" records the outcome, who closed it and when, and tells the reporter. The
posts themselves are left as they are; the age purge removes them, the stored report stays as long as the ban record.
"""
import logging
import os
from datetime import timezone

import discord
from discord_py_utilities.messages import send_message, send_response

from classes import banreports, evidencerequest, staffcopies
from classes.access import AccessControl
from database.transactions.BanReportTransactions import BanReportTransactions, HANDLED, OUTCOMES
from database.transactions.BanTransactions import BanTransactions
from resources.bans import ban_status
from view.base.secureview import SecureView
from view.modals.inputmodal import send_modal
from view.multiselect.selectinform import choose_message


class ReportButtons(SecureView) :
	"""Two-way conversation between a reporting user and Banwatch staff; see the module docstring."""
	bot = None

	def __init__(self, staff: bool = True) :
		"""staff False leaves out the staff-only buttons, for the copy DMed to the reporter."""
		super().__init__(timeout=None)
		self.user = None
		self.guild = None
		self.ban = None
		self.ban_id = None
		self.dmChannel = False
		if not staff :
			self.remove_item(self.close_report)
			self.remove_item(self.request_evidence)

	# ============================================================
	@discord.ui.button(label="Respond", style=discord.ButtonStyle.success, custom_id="Respond_report")
	async def respond(self, interaction: discord.Interaction, button: discord.ui.Button) :
		if not await self.load_data(interaction) :
			return await send_response(interaction, "This report is no longer available; the ban record is gone.",
			                           ephemeral=True)
		if self.user is None :
			return await send_response(interaction, "The user of this report could not be found.", ephemeral=True)
		if not await self.check_perms(interaction) :
			return
		target = "the BanWatch staff" if self.dmChannel else self.user.name
		message = await send_modal(interaction, f"Your response has been delivered to {target}.",
		                           "What's your message?", 2000, ephemeral=False)
		if not message :
			return
		await self.send_embed(interaction, message)

	# ============================================================
	@discord.ui.button(label="Request evidence", style=discord.ButtonStyle.primary, custom_id="Request_evidence_report")
	async def request_evidence(self, interaction: discord.Interaction, button: discord.ui.Button) :
		"""Hides the reported ban and asks its server for evidence, or asks again while a request is open."""
		if isinstance(interaction.channel, discord.DMChannel) or not AccessControl().access_all(interaction.user.id) :
			return await send_response(interaction, "You don't have permission to do that!", ephemeral=True)
		ban_id = int(interaction.message.embeds[0].footer.text)
		ban = BanTransactions().get(ban_id, override=True)
		if refusal := evidencerequest.staff_refusal(ban) :
			return await send_response(interaction, f"{refusal} Nothing was changed.", ephemeral=True)
		message = await choose_message(interaction)
		if not message :
			if message is not None :
				await interaction.followup.send("No message was provided, nothing was changed.", ephemeral=True)
			return
		result = await evidencerequest.request(interaction.client, ban, message,
		                                       BanTransactions.approver(interaction.user))
		if result is None :
			return await interaction.followup.send("This ban record is gone.", ephemeral=True)
		posted = await send_message(interaction.channel,
		                            f"Ban `{ban_id}` is hidden until evidence is provided, by {interaction.user.mention}. "
		                            f"{evidencerequest.DELIVERY[result]}")
		await staffcopies.track(ban_id, posted)

	# ============================================================
	@discord.ui.button(label="Close report", style=discord.ButtonStyle.secondary, custom_id="Close_report")
	async def close_report(self, interaction: discord.Interaction, button: discord.ui.Button) :
		"""Staff pick the outcome; the stored report is marked handled with it."""
		self.dmChannel = isinstance(interaction.channel, discord.DMChannel)
		if self.dmChannel or not AccessControl().access_all(interaction.user.id) :
			return await send_response(interaction, "You don't have permission to do that!", ephemeral=True)
		self.ban_id = int(interaction.message.embeds[0].footer.text)
		report = BanReportTransactions().find(self.ban_id, interaction.message.id)
		if report is None :
			return await send_response(interaction,
			                           "There is no stored report for this ban: it was made before reports were "
			                           "stored, or the ban record is gone.", ephemeral=True)
		await interaction.response.send_message(describe(report) + "\nPick the outcome:",
		                                        view=ReportOutcome(report.id), ephemeral=True)

	# ============================================================
	async def check_perms(self, interaction: discord.Interaction) -> bool :
		"""In DMs only the reporter may respond, in the staff channel only BanWatch staff."""
		if self.dmChannel :
			if interaction.user.id != self.user.id :
				await send_response(interaction, "You can only respond to your own report.", ephemeral=True)
				return False
			return True
		if not AccessControl().access_all(interaction.user.id) :
			await send_response(interaction, "You don't have permission to do that!", ephemeral=True)
			return False
		return True

	# ============================================================
	async def send_embed(self, interaction: discord.Interaction, content) :
		embed = discord.Embed(title=self.create_title(interaction), color=discord.Color.blurple(),
		                      description=content)
		embed.set_footer(text=self.ban_id)
		if self.dmChannel :
			staff_channel = self.bot.get_channel(int(os.getenv("BANS")))
			if staff_channel is None :
				return await send_message(interaction.channel,
				                          "Unable to deliver your response, please contact the banwatch staff directly.")
			await staffcopies.track(self.ban_id, await send_message(staff_channel, " ", embed=embed, view=ReportButtons()))
			return
		try :
			await send_message(self.user, " ", embed=embed, view=ReportButtons(staff=False))
		except Exception as e :
			logging.warning(f"Failed to deliver report response to {self.user.id}: {e}")
			await send_message(interaction.channel,
			                   f"Unable to send message to {self.user.name}, their DMs are closed.")

	# ============================================================
	def create_title(self, interaction: discord.Interaction) :
		"""Staff stay anonymous towards the reporter, the reporter does not towards staff."""
		if self.dmChannel :
			return f"Response from {interaction.user.name} for report: {self.ban_id}"
		return f"Response from the BanWatch staff for report: {self.ban_id}"

	# ============================================================
	async def load_data(self, interaction: discord.Interaction) -> bool :
		self.bot = interaction.client
		self.dmChannel = isinstance(interaction.channel, discord.DMChannel)
		self.ban_id = int(interaction.message.embeds[0].footer.text)
		self.ban = BanTransactions().get(self.ban_id, override=True)
		if self.ban is None :
			return False
		self.guild = self.bot.get_guild(self.ban.gid)
		self.user = self.bot.get_user(self.ban.uid)
		if self.user is None :
			try :
				self.user = await self.bot.fetch_user(self.ban.uid)
			except discord.errors.NotFound :
				self.user = None
		return True


# ============================================================
def describe(report) -> str :
	"""One line on a stored report's state, for the staff member closing it."""
	opened = report.created_at.replace(tzinfo=report.created_at.tzinfo or timezone.utc)
	line = f"Report {report.id}, made {discord.utils.format_dt(opened, 'f')}"
	if report.status != HANDLED :
		return f"{line}, is open."
	handled = report.handled_at.replace(tzinfo=report.handled_at.tzinfo or timezone.utc)
	by = f"by <@{report.handled_by}>" if report.handled_by else "automatically"
	return (f"{line}, was closed {by} {discord.utils.format_dt(handled, 'R')}: "
	        f"{OUTCOMES.get(report.outcome, report.outcome)}. Picking again replaces that outcome.")


# ============================================================
class ReportOutcome(discord.ui.View) :
	"""The outcome picker "Close report" shows to the staff member, and only to them."""

	def __init__(self, report_id: int) :
		super().__init__(timeout=300)
		self.report_id = report_id
		select = discord.ui.Select(placeholder="Outcome of the report",
		                           options=[discord.SelectOption(label=label[:100], value=value)
		                                    for value, label in OUTCOMES.items()])
		select.callback = self.pick
		self.select = select
		self.add_item(select)

	# ============================================================
	def settle_dispute(self, outcome: str, user) -> str | None :
		"""A dispute only ends with a decision on the ban, so its report can't be closed from under it. "Ban hidden" is
		such a decision and is carried out here. Returns why this outcome can't be picked, or None to go ahead."""
		report = BanReportTransactions().get(self.report_id)
		ban = BanTransactions().get(report.ban_id, override=True) if report is not None else None
		if ban is None or report.status == HANDLED or ban.status != ban_status.DISPUTED :
			return None
		if outcome != "ban_hidden" :
			return ("This ban is disputed, so decide on the ban itself; that closes the report. To share it again, approve it "
			        f"in the review queue or run `/staff banvisibility ban_id:{ban.ban_id} hide:False`. To keep it hidden, "
			        "close this report with that outcome. Nothing was changed.")
		BanTransactions().set_status(ban.ban_id, ban_status.REJECTED, BanTransactions.approver(user), ban_status.DECIDED)
		return None

	# ============================================================
	async def pick(self, interaction: discord.Interaction) :
		if not AccessControl().access_all(interaction.user.id) :
			return await send_response(interaction, "You don't have permission to do that!", ephemeral=True)
		outcome = self.select.values[0]
		if refusal := self.settle_dispute(outcome, interaction.user) :
			self.stop()
			return await interaction.response.edit_message(content=refusal, view=None)
		before = BanReportTransactions().get(self.report_id)
		report = BanReportTransactions().close(self.report_id, outcome, interaction.user.id)
		self.stop()
		if report is None :
			return await interaction.response.edit_message(content="This report is gone: the ban record was removed.",
			                                               view=None)
		logging.info(f"Ban report {report.id} closed by {interaction.user.id}: {outcome}")
		await interaction.response.edit_message(content=f"Report {report.id} closed: {OUTCOMES[outcome]}.", view=None)
		if before is not None and before.outcome == outcome :
			return  # picked the same outcome again: the reporter already has it
		told = await banreports.tell_outcome(interaction.client, report)
		if outcome == "ban_hidden" :
			# Other reports the same dispute was opened or joined for.
			await banreports.decided(interaction.client, report.ban_id, interaction.user.id, (report.reporter_id,))
		if not told :
			await interaction.followup.send("The reporter could not be told the outcome; their DMs may be closed.",
			                                ephemeral=True)
