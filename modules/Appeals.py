import logging
import os
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from discord_py_utilities.messages import send_message, send_response

from classes import evidencerequest, staffcopies
from classes.access import AccessControl
from classes.appeal import ban_visibility
from classes.autocorrect import autocomplete_appeal
from classes.configdata import ConfigData
from data.variables.messages import contact_notice
from database.transactions.AppealsTransactions import AppealsDbTransactions
from database.transactions.BanReportTransactions import BanReportTransactions, REVIEW
from database.transactions.BanTransactions import BanTransactions
from resources.bans.ban_status import LIFTED
from view.buttons.appealbuttons import AppealButtons
from view.buttons.reportbuttons import ReportButtons
from view.modals import inputmodal

# What the reporter is told right after a report.
SERVER_BAN = "This is about BanWatch only: your ban in the server itself still stands. You will get the outcome in your DMs."
HIDDEN = ("Your ban is marked as disputed and hidden from other servers while it is checked. It stays hidden unless the server provides evidence "
          f"and BanWatch staff approve it. {SERVER_BAN}")
IN_REVIEW = f"Your ban is being reviewed by BanWatch staff. Other servers can't see it until they decide. {SERVER_BAN}"
ALREADY_HIDDEN = f"Other servers already can't see this ban. BanWatch staff will read your report. {SERVER_BAN}"
WITH_STAFF = f"BanWatch staff will read your report. The ban stays as it is until then. {SERVER_BAN}"


class Appeals(commands.GroupCog, name="appeal") :
	"""
	Commands for users to appeal their bans or report unjust bans.
	"""

	def __init__(self, bot: commands.Bot) :
		self.bot = bot

	# ============================================================
	@app_commands.command(description="Appeal a ban from a server. You must not be blacklisted.")
	@app_commands.autocomplete(guild=autocomplete_appeal)
	@AccessControl().check_blacklist()
	async def create(self, interaction: discord.Interaction, guild: str) :
		"""
		Allows a user to appeal a ban from a server they are banned from.
		The user must not be on the bot's global blacklist.

		**Permissions:**
		- None required for the user.
		"""
		if not guild.isnumeric() :
			return await send_response(interaction, "Invalid guild selected.", ephemeral=True)
		appeals_allowed = ConfigData().get_key(int(guild), "allow_appeals", True)
		if appeals_allowed is False or appeals_allowed is None :
			return await send_response(interaction, "This server does not allow appeals.")
		if guild.lower() == "none" :
			await interaction.response.send_message("No bans to appeal", ephemeral=True)
			return
		ban_id = interaction.user.id + int(guild)
		# Hidden bans can be appealed too; the user is still banned in that server.
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None or ban.status == LIFTED :
			return await send_response(interaction, "We could not find a ban to appeal in that server.", ephemeral=True)
		appeal = AppealsDbTransactions().exist(ban_id)
		if appeal :
			return await send_response(interaction, "You have already appealed to this server.")
		reason = await inputmodal.send_modal(interaction, "Your appeal has been sent to the moderators of the server.")
		guild = self.bot.get_guild(int(guild))
		modchannel = await ConfigData().get_channel(guild, "modchannel", optional=True)
		if AppealsDbTransactions().add(ban_id, reason) is False :
			return await send_message(interaction.channel, f"Entry for {ban_id} already exists; you've likely already applied.")
		embed = discord.Embed(title=f"Ban appeal for {interaction.user}", description=f"{reason}", timestamp=datetime.now())
		embed.add_field(name="Ban visibility", value=ban_visibility(ban), inline=False)
		embed.set_footer(text=ban_id)
		await modchannel.send(embed=embed, view=AppealButtons())
		await interaction.followup.send(f"Ban appeal sent to moderators of {guild.name}", ephemeral=True)

	# ============================================================
	@app_commands.command(description="Report a potentially harmful or unjust ban to BanWatch staff.")
	@app_commands.autocomplete(guild=autocomplete_appeal)
	@AccessControl().check_blacklist()
	async def report(self, interaction: discord.Interaction, guild: str) :
		"""
		Reports a ban to the BanWatch staff for review.
		This is for bans that may be unjust or harmful.
		If the ban has no evidence and staff never checked it, it is hidden from other servers and the server that made it is asked for evidence. It stays hidden unless that evidence arrives and staff approve it. Other reports go to the staff first.
		You get the outcome in a direct message.
		The user must not be on the bot's global blacklist.
		The report is stored with the ban record, with how staff handled it, and is deleted together with that record.

		**Permissions:**
		- None required for the user.
		"""
		if not guild.isnumeric() :
			return await send_response(interaction, "Invalid guild selected.", ephemeral=True)
		if guild.lower() == "none" :
			await interaction.response.send_message("No bans to report", ephemeral=True)
			return
		appeals_allowed = ConfigData().get_key(int(guild), "allow_appeals", True)
		# Mirror of the check in create(): only demand a prior appeal if the server actually accepts them.
		if appeals_allowed is not False and appeals_allowed is not None :
			appeal = AppealsDbTransactions().exist(interaction.user.id + int(guild))
			if not appeal :
				return await send_response(interaction,
				                           "You must appeal your ban with the server; please only report bans after all possible appeal options have been exhausted.")
		reason = await inputmodal.send_modal(interaction,
		                                     f"Thank you for the report, we will investigate this and get back to you. Keep your DMs open, the staff responds to your report there. The server may be told that you dispute the ban, but never what you wrote here.\n{contact_notice}")
		ban_id = interaction.user.id + int(guild)
		guild_id = int(guild)
		guild = self.bot.get_guild(guild_id)
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			return await send_message(interaction.channel,
			                          "We could not find that ban anymore, so there is nothing to report.")
		earlier = BanReportTransactions().get_by_ban(ban_id)
		# Stored first, so the report is on record even if the staff-channel post fails; the post is purged after
		# 90 days, the row stays as long as the ban record does.
		stored = BanReportTransactions().add(ban_id, interaction.user.id, guild_id, reason)
		logging.info(f"Ban report {stored.id} stored for ban {ban_id}")
		staff_note, answer = await self.start_check(ban, stored, earlier)
		guild_name = guild.name if guild is not None else getattr(ban.guild, "name", "Unknown server")
		staff_channel = self.bot.get_channel(int(os.getenv("BANS")))
		embed = discord.Embed(title=f"{interaction.user.name} wants to report {ban_id}", description=reason,
		                      timestamp=datetime.now())
		embed.add_field(name=f"{interaction.user.name}({interaction.user.id}) banned in {guild_name}({guild_id})",
		                value=ban.reason[:1024] or "No reason")
		embed.add_field(name="Evidence request", value=staff_note, inline=False)
		# The footer carries the routing key for ReportButtons; don't remove it.
		embed.set_footer(text=ban_id)
		posted = await send_message(staff_channel, embed=embed, view=ReportButtons())
		await staffcopies.track(ban_id, posted)
		if posted is not None :
			BanReportTransactions().set_message(stored.id, posted.id)
		try :
			await interaction.followup.send(answer, ephemeral=True)
		except discord.HTTPException as e :
			logging.info(f"Could not answer the reporter of report {stored.id}: {e}")

	# ============================================================
	async def start_check(self, ban, report, earlier) -> tuple[str, str] :
		"""Decides what a new report does to its ban: join a request that is already open, start one, or leave the ban
		to staff (classes/evidencerequest.py). Returns the line for the staff post and the answer for the reporter."""
		reports = BanReportTransactions()
		if open_report := evidencerequest.running(ban, earlier) :
			reports.set_status([report.id], open_report.status)
			if open_report.status == REVIEW :
				return ("The ban is already in the review queue. That decision closes this report too.", IN_REVIEW)
			if open_report.request_sent_at :
				reports.set_request_sent([report.id], open_report.request_sent_at)
			return ("The request from an earlier report is still open; the server was not asked again. "
			        "Nothing to do until evidence arrives.", HIDDEN)
		if reason := evidencerequest.automatic(ban, earlier) :
			answer = ALREADY_HIDDEN if evidencerequest.not_shared(ban) else WITH_STAFF
			return (f"Not started: {reason}. If the server should provide evidence, press **Request evidence**.", answer)
		try :
			result = await evidencerequest.request(self.bot, ban, evidencerequest.REPORT_REQUEST,
			                                       evidencerequest.REPORT_APPROVER, tell_reporter=False)
		except Exception as e :
			# The report must still reach staff.
			logging.error(f"The evidence request for report {report.id} failed: {e}", exc_info=True)
			result = None
		if result is None :
			return "Failed to start. Check whether the ban is hidden, then press **Request evidence**.", WITH_STAFF
		next_step = ("Nothing to do until evidence arrives." if result == evidencerequest.SENT else
		             "Press **Request evidence** to try again.")
		return f"The ban is disputed: it is hidden and its copies are withdrawn. {evidencerequest.DELIVERY[result]} {next_step}", HIDDEN


async def setup(bot: commands.Bot) :
	await bot.add_cog(Appeals(bot))
