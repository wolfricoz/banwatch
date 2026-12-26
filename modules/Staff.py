import asyncio
import io
import logging
import math
import os
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.app_commands import Choice
from discord.ext import commands
from discord_py_utilities.messages import send_message, send_response

from classes.access import AccessControl
from classes.autocorrect import autocomplete_guild
from classes import banreports, evidenceaudit
from classes.ban import recheck, retention
from classes.ban.BanChecker import BanChecker
from classes.bans import Bans
from classes.config.utils import ConfigUtils
from classes.evidence import EvidenceController
from classes.prompts import ask_for_message
from classes.queue import queue
from data.variables.messages import evidence_message_template
from database.current import Bans as BanTable
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanReportTransactions import BanReportTransactions, OPEN, REVIEW
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.BanCheckVariables import AGE_REASON, MINOR_AGE, MINOR_SERIOUS
from resources.bans import ban_status
from view.buttons.confirm import Confirm

GUILD = int(os.getenv("GUILD"))
# Neutral wording for the note left where /staff banvisibility deletes a shared copy of a ban.
WITHDRAW_REASON = "Record withdrawn after review"


def parse_ban_ids(raw: str) -> list[str] :
	"""Splits a comma-separated list of ban IDs, dropping blanks and repeats but keeping the order."""
	return list(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))


async def set_ban_visibility(bot, raw_id: str, hide: bool, revoke: bool, reason: str | None,
                             changed_by: str | None = None) -> str :
	"""Hides or shows one ban for /staff banvisibility; with hide and revoke it also pulls the copies
	already shared (Bans.hide_and_revoke). Returns one line saying what happened to it."""
	try :
		ban_id = int(raw_id)
	except ValueError :
		return f"`{raw_id[:30]}`: not a valid ban ID"
	if not BanTransactions().get(ban_id, override=True) :
		return f"`{ban_id}`: not found"
	if hide and revoke :
		copies = await Bans().hide_and_revoke(bot, ban_id, reason, changed_by)
		if copies is None :
			return f"`{ban_id}`: lifted by its server, nothing changed"
		return f"`{ban_id}`: hidden, {copies} shared {'copy' if copies == 1 else 'copies'} queued for deletion"
	ban = (BanTransactions().set_status(ban_id, ban_status.HIDDEN, changed_by, ban_status.HIDDEN_BY_STAFF) if hide else
	       BanTransactions().unhide(ban_id, changed_by))
	if not ban :
		return f"`{ban_id}`: lifted by its server, nothing changed"
	if hide :
		return f"`{ban_id}`: hidden"
	# Back to what it was before it was hidden; a ban nobody approved yet still waits for review.
	return f"`{ban_id}`: {ban.status}, " + ("visible to other servers" if ban.status in ban_status.SHARED else
	                                        "waiting for staff review, so not visible yet")


def hidden_copies_report(bot, copies: dict[int, list[tuple[int, int]]]) -> tuple[str, str] :
	"""The preview message and file for /staff pull_hidden_copies. Ban IDs and counts only: no reasons, no names."""
	total = sum(len(rows) for rows in copies.values())
	left = {ban_id : sum(1 for server_id, _ in rows if bot.get_guild(server_id) is None) for ban_id, rows in copies.items()}
	unreachable = sum(left.values())
	servers = len({server_id for rows in copies.values() for server_id, _ in rows})
	reachable = total - unreachable
	message = (f"**{len(copies)}** hidden ban(s) still have **{total}** copies on record in {servers} other servers' mod "
	           f"channels. BanWatch's own staff-channel copy is not counted.")
	if unreachable :
		message += (f"\n{unreachable} of those are in servers BanWatch has left: they cannot be deleted and stay on "
		            f"record.")
	message += (f"\nOn confirm, up to {reachable} copies are deleted through the low-priority queue (about "
	            f"{math.ceil(reachable * 0.4 / 60)} min), without a reply note. The bans stay hidden and do not go "
	            f"back to the review queue. Continue?")
	lines = ["ban_id\tcopies\tin_servers_left", *(f"{ban_id}\t{len(rows)}\t{left[ban_id]}" for ban_id, rows in copies.items())]
	return message, "\n".join(lines) + "\n"


async def pull_copies_of_hidden_bans(bot, ban_ids) -> tuple[int, int, int] :
	"""Pulls the delivered copies of each ban that is still hidden, without a reply note and without
	returning it to the review queue. Returns (bans handled, copies queued for deletion, bans skipped because
	they were made visible in the meantime)."""
	handled = queued = skipped = 0
	for count, ban_id in enumerate(ban_ids, 1) :
		if count % 25 == 0 :
			await asyncio.sleep(0)
		if not Bans.is_hidden(ban_id) :
			skipped += 1
			continue
		# reason=None: the reply note quotes the copy's title, which names the user (see Bans.revoke_bans).
		queued += await Bans().revoke_bans(bot, ban_id, None)
		handled += 1
	return handled, queued, skipped


def chunk_lines(lines: list[str], limit: int = 2000) -> list[str] :
	"""Joins lines into as few messages as fit under Discord's message length limit."""
	chunks, current = [], ""
	for line in lines :
		line = line[:limit]
		if current and len(current) + 1 + len(line) > limit :
			chunks.append(current)
			current = line
		else :
			current = f"{current}\n{line}" if current else line
	if current :
		chunks.append(current)
	return chunks


class Staff(commands.GroupCog, name="staff", description="Commands for BanWatch staff members.") :
	"""Commands for BanWatch staff: tools to manage and oversee the bot. Restricted to authorised staff."""

	def __init__(self, bot: commands.Bot) :
		self.bot = bot

	# ============================================================
	@app_commands.command(name="servers", description="[staff] View all servers BanWatch is in")
	@app_commands.guilds(GUILD)
	@AccessControl().check_access()
	async def servers(self, interaction: discord.Interaction) :
		"""
		Fetches and lists all servers the bot is currently in. This command is for internal staff use to get an overview of the bot's reach.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		await send_response(interaction, "Fetching servers, please be patient", ephemeral=True)
		servers = []
		for server in self.bot.guilds :
			info = f"{server.name} ({server.id}) owner: {server.owner.name}({server.owner.id})"
			servers.append(info)
		servers.append(f"For more information, please use the /staff server command")
		result = "\n\n".join(servers)
		with open('servers.txt', 'w') as file :
			file.write(f"I am in {len(self.bot.guilds)} servers:\n")
			file.write(result)
		await send_message(interaction.channel, "Here is a file with all the servers", files=[discord.File(file.name)])
		os.remove(file.name)

	# ============================================================
	@app_commands.command(name="serverinfo", description="[staff] View server info of a specific server")
	@app_commands.guilds(GUILD)
	@app_commands.autocomplete(server=autocomplete_guild)
	@AccessControl().check_access()
	async def serverinfo(self, interaction: discord.Interaction, server: str) :
		"""
		Retrieves and displays detailed information about a specific server the bot is in. This includes owner, member counts, and bot-specific data.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		await send_response(interaction, "Retrieving server data")
		guild = self.bot.get_guild(int(server))
		if guild is None :
			guild = await self.bot.fetch_guild(int(server))
		if guild is None :
			return
		embed = discord.Embed(title=f"{guild.name}'s info")
		server_info = ServerTransactions().get(guild.id)
		guild_data = {
			"Owner"         : f"{guild.owner}({guild.owner.id})",
			"Member count"    : len([m for m in guild.members if not m.bot]),
			"Bot count"     : len([m for m in guild.members if m.bot]),
			"Channel count" : len(guild.channels),
			"Role count"    : len(guild.roles),
			"Created at"    : guild.created_at.strftime("%m/%d/%Y"),
			"bans"          : len(ServerTransactions().get_bans(guild.id)),
			"MFA level"     : guild.mfa_level,
			"invite"        : server_info.invite,
			"server ID"     : guild.id,

		}
		for key, value in guild_data.items() :
			embed.add_field(name=key, value=value, inline=False)
		embed.set_footer(text=f"This data should not be shared outside of the support server.")
		await send_message(interaction.channel, embed=embed)

	# ============================================================
	@app_commands.command(name="userinfo", description="[Staff] View user information")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def userinfo(self, interaction: discord.Interaction, user: discord.User) :
		"""
		Displays detailed information about a specific user across all servers the bot shares with them. Includes ban history and server presence.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		embed = discord.Embed(title=f"{user.name}({user.id})'s info")
		ban_info = BanTransactions().get_all_user(user.id)

		guild_data = {
			"global name"    : user.global_name,
			"Nickname"       : user.display_name,
			"Common Servers" : "\n".join([f"{guild.name}({guild.id})" for guild in self.bot.guilds if user in guild.members])[
			                   :1000],
			"Bans"           : len(ban_info),
			"Bot?"           : "Yes" if user.bot else "No",
			"Flags"          : ", ".join([flag[0] for flag in user.public_flags if flag[1] is True]),
			"Created At"     : user.created_at.strftime("%m/%d/%Y"),

		}
		embed.set_image(url=user.avatar)
		for key, value in guild_data.items() :
			embed.add_field(name=key, value=value, inline=False)
		embed.set_footer(
			text=f"This data may only be used for investigations, and may never be used for non-banwatch related actions.")
		await send_message(interaction.channel, embed=embed)

	# ============================================================
	@app_commands.command(name="banverification", description="[Staff] change the status of a ban's verification")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def verifyban(self, interaction: discord.Interaction, ban_id: str, status: bool, provide_proof: bool) :
		"""
		Changes the verification status of a ban. Verified bans are considered confirmed and may be treated with higher priority. Proof is required to verify, and only a shared ban can be verified.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		ban = BanTransactions().get(int(ban_id), override=True)
		if not ban :
			return await send_response(interaction, f"Ban not found.")
		if (ban.status == ban_status.VERIFIED) == status :
			return await send_response(interaction, f"This ban already has that status.")
		if ban.status not in ban_status.SHARED :
			return await send_response(interaction, f"This ban is {ban_status.LABELS[ban.status].lower()}. Only a shared ban "
			                                        "can be verified: decide on it in the review queue, or make it visible "
			                                        "with `/staff banvisibility` first. Nothing was changed.")
		user = self.bot.get_user(ban.uid)
		if provide_proof :
			evidence = await ask_for_message(interaction, evidence_message_template.format(user=user.name, ban_id=ban_id))
			# Cancelled or timed out: don't store False as evidence.
			if evidence is False :
				return
			channel = self.bot.get_channel(int(os.getenv("APPROVED")))
			await EvidenceController.add_evidence(interaction, evidence, ban_id, user)
			ban = BanTransactions().get(int(ban_id), override=True)
		if status is True and not ProofTransactions().count_approved(ban.ban_id) :
			return await send_response(interaction, "This ban has no approved evidence yet. Review its evidence in the "
			                                        "queue first, then run this command again.")
		BanTransactions().set_status(ban, ban_status.VERIFIED if status else ban_status.APPROVED,
		                             BanTransactions.approver(interaction.user), ban_status.VERIFICATION)
		await send_response(interaction, f"{ban_id} verified status changed to {status} by {interaction.user.mention}")

	# ============================================================
	@app_commands.command(name="banvisibility",
	                      description="[staff] Hide or show bans; optionally delete the copies already shared.")
	@app_commands.describe(
		ban_id="One ban ID, or several separated by commas",
		hide="True hides the ban(s), False makes them visible again",
		revoke="With hide: also delete the copies already posted in other servers' mod channels",
		reason=f"Shown where a copy is deleted. Default: {WITHDRAW_REASON}")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def banvisibility(self, interaction: discord.Interaction, ban_id: str, hide: bool, revoke: bool = False,
	                        reason: str = WITHDRAW_REASON) :
		"""
		Changes the visibility of one or more bans (comma-separated IDs). Hidden bans will not appear in public logs or commands, making them visible only to staff. Making a ban visible again gives it back the status it had before it was hidden; one that was never approved goes back to pending.

		With revoke (only together with hide), the copies already posted in other servers' mod channels are deleted as
		well, so the recipients learn the record was withdrawn. Unlike /staff revokeban this does not put
		the ban back in the review queue: it is hidden first and never visible in between.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		if revoke and not hide :
			return await send_response(interaction, "`revoke` deletes the shared copies of a ban you are hiding, so it "
			                                        "only works with `hide: True`. Nothing was changed.", ephemeral=True)
		ban_ids = parse_ban_ids(ban_id)
		if not ban_ids :
			return await send_response(interaction, "No ban IDs given. Nothing was changed.", ephemeral=True)

		# Pulling copies looks up a mod channel per server, which can take longer than Discord's 3 seconds.
		await interaction.response.defer(thinking=True)
		results = [await set_ban_visibility(self.bot, raw, hide, revoke, reason,
		                                    BanTransactions.approver(interaction.user)) for raw in ban_ids]
		# Hiding a disputed ban, or making it visible, is a decision on it: that ends the dispute.
		for raw in ban_ids :
			if raw.isdigit() :
				await banreports.decided(self.bot, int(raw), interaction.user.id)
		logging.info(f"[banvisibility] {interaction.user} set hidden={hide} on {len(ban_ids)} ban(s), revoke={revoke}.")
		header = (f"Ban visibility changed by {interaction.user.mention} "
		          f"({'hidden' if hide else 'visible'}{', pulling shared copies' if revoke else ''}):")
		for chunk in chunk_lines([header, *results]) :
			await interaction.followup.send(chunk)

	# ============================================================
	@app_commands.command(name="hide_flagged",
	                      description="[staff] Hide every shared ban that fails the current ban rules (the ban re-check list).")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def hide_flagged(self, interaction: discord.Interaction, include_reviewed: bool = False) :
		"""
		Re-runs the weekly ban re-check and hides every shared ban that fails the current ban rules, the same as /staff banvisibility hide:True on each of them. Bans that staff verified or edited are left alone unless include_reviewed is set. The list is previewed and has to be confirmed before anything is hidden.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		# The scan reads every shared ban and takes longer than the 3 seconds Discord allows before
		# the first response, so defer and send the confirmation as a follow-up instead of using
		# Confirm.send_confirm(), which needs the initial response.
		await interaction.response.defer(ephemeral=True, thinking=True)
		flagged, scanned = await recheck.scan()
		targets, skipped = recheck.select(flagged, include_reviewed)
		review = recheck.needs_review(flagged)
		skipped_note = (f"\n{len(skipped)} verified or edited ban(s) are left alone; run with "
		                f"`include_reviewed: True` to hide those too." if skipped else "")
		# Review-term and possible-PII hits would only go to staff review today, so they are never hidden in bulk.
		skipped_note += (f"\n{len(review)} ban(s) with a review term or possible PII are not hidden by this "
		                 f"command; they are listed in the weekly re-check for staff to look at one by one."
		                 if review else "")
		if not targets :
			return await interaction.followup.send(f"No shared bans to hide: {len(flagged)} of {scanned} fail the "
			                                       f"current ban rules.{skipped_note}", ephemeral=True)

		message = (f"**{len(targets)}** of {scanned} shared bans fail the current ban rules and would be hidden "
		           f"({recheck.count_by_rule(targets)}).{skipped_note}\n{recheck.preview(targets)}\n"
		           f"Hidden bans stop showing in lookups and checks. Continue?")
		_, content = recheck.build_report(targets, scanned)
		view = Confirm(timeout=120)
		await interaction.followup.send(message[:2000], view=view, ephemeral=True,
		                                file=discord.File(io.BytesIO(content.encode("utf-8")), "hide-flagged.txt"))
		await view.wait()
		if not view.value :
			return await interaction.followup.send("Hiding the flagged bans cancelled.", ephemeral=True)

		hidden = await asyncio.to_thread(recheck.hide, targets, BanTransactions.approver(interaction.user))
		logging.info(f"[hide flagged] {interaction.user} hid {hidden}/{len(targets)} flagged bans.")
		await send_message(interaction.channel,
		                   f"Hid {hidden} shared bans that fail the current ban rules "
		                   f"({recheck.count_by_rule(targets)}), requested by {interaction.user.mention}.")

	# ============================================================
	@app_commands.command(name="pull_hidden_copies",
	                      description="[staff] Delete copies of hidden bans still posted in other servers (preview first).")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def pull_hidden_copies(self, interaction: discord.Interaction) :
		"""
		Finds every hidden ban whose copies are still on record in other servers' mod channels and, after a preview
		and confirmation, deletes those copies. Until /staff banvisibility gained its revoke option, hiding a ban
		never pulled them. The bans stay hidden, keep their flags and do not go back to the review queue. Copies are
		deleted without the usual reply note, which would quote the user's name.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		await interaction.response.defer(ephemeral=True, thinking=True)
		copies = await asyncio.to_thread(BanMessageTransactions().hidden_ban_copies)
		if not copies :
			return await interaction.followup.send("No hidden ban has copies left in other servers.", ephemeral=True)

		message, content = hidden_copies_report(self.bot, copies)
		view = Confirm(timeout=120)
		await interaction.followup.send(message[:2000], view=view, ephemeral=True,
		                                file=discord.File(io.BytesIO(content.encode("utf-8")), "hidden-ban-copies.txt"))
		await view.wait()
		if not view.value :
			return await interaction.followup.send("Pulling the copies of hidden bans cancelled.", ephemeral=True)

		handled, queued, skipped = await pull_copies_of_hidden_bans(self.bot, list(copies))
		logging.info(f"[pull hidden copies] {interaction.user} queued {queued} copies of {handled} hidden bans "
		             f"for deletion ({skipped} no longer hidden).")
		skipped_note = f" {skipped} ban(s) were made visible in the meantime and left alone." if skipped else ""
		await send_message(interaction.channel,
		                   f"Queued {queued} copies of {handled} hidden bans for deletion from other servers, requested "
		                   f"by {interaction.user.mention}.{skipped_note}")

	# ============================================================
	@app_commands.command(name="revokeban", description="[DEV] Revokes a ban message. This does not unban the user.")
	@AccessControl().check_access()
	async def revokeban(self, interaction: discord.Interaction, banid: str, reason: str) :
		"""
		Revokes a ban's log message from all servers. This action does not unban the user but removes the public announcement of the ban.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		ban_ids = banid.split(",")

		await interaction.response.send_message("Queueing the search for the embed")
		# revoke_bans(staff=True) resets each ban to pending and posts that ban back to the review
		# queue itself, so there is no bulk pending_bans() sweep here any more - it would repost
		# the same ban a second time, plus up to 50 unrelated ones.
		for ban_id in ban_ids :
			await Bans().revoke_bans(self.bot, ban_id, reason, staff=True,
			                         changed_by=BanTransactions.approver(interaction.user))

	# ============================================================
	@app_commands.command(name="amistaff", description="[DEV] check if you're a BanWatch staff member.")
	async def amistaff(self, interaction: discord.Interaction) :
		"""
		Checks if you are recognized as a BanWatch staff member. This is a simple way to verify your access level within the bot's permission system.

		**Permissions:**
		- None required for the user.
		"""
		return await send_response(interaction, "You are a staff member" if AccessControl().access_all(
			interaction.user.id) else "You are not a staff member")

	# ============================================================
	@app_commands.command(name="calculate_banid", description="Calculates the ban id with user id and guild id")
	@AccessControl().check_access()
	@app_commands.autocomplete(guild=autocomplete_guild)
	async def calc_banid(self, interaction: discord.Interaction, user: discord.User, guild: str) :
		"""
		Calculates the unique ban ID that would be generated for a specific user in a specific guild. This is a utility for debugging and manual lookups.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		await send_response(interaction, f"The ban_id would be: {user.id + int(guild)}")

	# ============================================================
	@app_commands.command(name="visibility", description="[Staff command] Set the visibility of a server")
	@app_commands.autocomplete(server=autocomplete_guild)
	@app_commands.checks.has_permissions(manage_guild=True)
	async def staff_visibility(self, interaction: discord.Interaction, server: str, hide: bool) :
		"""
		Sets the visibility of a server's bans within the BanWatch network. Hiding a server prevents its bans from being shared or viewed by other servers.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		ServerTransactions().update(int(server), hidden=hide)
		# The change lands on someone else's server, so the notice has to go there rather than to
		# the guild this command was run in.
		target = self.bot.get_guild(int(server))
		if target :
			queue().add(ConfigUtils.log_change(target,
			                                   {"visibility" : "hidden" if hide is True else "visible"},
			                                   user_name=f"{interaction.user.mention} (BanWatch staff)"))
		await send_response(interaction,
		                    f"{server}'s visibility has been set to: {'hidden' if hide is True else 'Visible'}\n\n"
		                    f"Your bans may temporarily still be available in the checkall cache, which is reloaded every 10 minutes")


	# ============================================================
	@app_commands.command(name="audit_bans", description="[Staff command] Audits all or unsent bans to ensure they follow our guidelines")
	@AccessControl().check_access()
	async def audit_bans(self, interaction: discord.Interaction, all_bans: bool = False, maximum: int = 1000) :
		"""
		Audits all bans or just unsent bans to ensure they meet BanWatch's guidelines and standards. This is a maintenance command for staff to keep the ban database clean and accurate.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		await send_response(interaction, f"Queueing the audit task, this may take a while", ephemeral=True)
		bans = BanTransactions().get_audit()
		count = 0
		for ban in bans :
			if ban.message and not all_bans:
				continue
			if count >= maximum :
				logging.info(f"maximum audit limit of {maximum} reached, stopping the audit")
				break
			if count % 50 == 0 :
				await asyncio.sleep(0)
				logging.info(f"Auditing bans, current count: {count}/{len(bans)}")
			queue().add(audit_ban(self.bot, ban), priority=0)
			count += 1
		await send_message(interaction.channel, f"Queued {count}/{len(bans)} (limit: {maximum}) bans for audit.")

	# ============================================================
	@app_commands.command(name="audit_evidence",
	                      description="[Staff] Check evidence for personal data and sample entries to review by hand")
	@app_commands.describe(sample="How many random evidence entries to review by hand (default 20)")
	@AccessControl().check_access()
	async def audit_evidence(self, interaction: discord.Interaction, sample: app_commands.Range[int, 1, 100] = 20) :
		"""
		Checks every evidence text against the flagged terms and the PII heuristics, and picks a random sample of evidence entries, preferring ones with screenshots, for you to review by hand. Read-only. The report quotes evidence, so only you see it.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		# Reading every evidence entry takes longer than Discord's 3-second window.
		await interaction.response.defer(ephemeral=True, thinking=True)
		findings, picked, total = await evidenceaudit.run(sample)
		message, content = evidenceaudit.build_report(findings, picked, total, self.bot.SUPPORTGUILD)
		logging.info(f"[evidence audit] {interaction.user.id} ran it: {total} entries, {len(findings)} hits, "
		             f"{len(picked)} sampled")
		await interaction.followup.send(message, ephemeral=True,
		                                file=discord.File(io.BytesIO(content.encode("utf-8")), "evidence-audit.txt"))

	# ============================================================
	@app_commands.command(name="renew_ban",
	                      description="[Staff] Renew a verified ban's retention period once")
	@app_commands.describe(ban_id="The ban to renew", reason="Why it is still needed (harm to people only)")
	@AccessControl().check_access()
	async def renew_ban(self, interaction: discord.Interaction, ban_id: str, reason: app_commands.Range[str, 10, 1000]) :
		"""
		Renews a verified ban's retention period once, for cases of harm to people: by 5 years for an adult's ban, by 2 years for a minor's serious-harm record. Verified bans otherwise expire 5 years (minors: 2 years) after Banwatch recorded them; the weekly report lists those expiring within 30 days. Age bans cannot be renewed. The reason is recorded with your name.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		if not ban_id.isdigit() :
			return await send_response(interaction, "Please give a numeric ban ID.", ephemeral=True)
		refused = BanTransactions().renew(int(ban_id), BanTransactions.approver(interaction.user), reason)
		if refused :
			return await send_response(interaction, f"Ban `{ban_id}` was not renewed: {refused}.", ephemeral=True)
		ban = BanTransactions().get(int(ban_id), override=True)
		expires = retention.expiry_of(ban).expires_at
		logging.info(f"[retention] {interaction.user.id} renewed ban {ban_id}")
		await send_response(interaction, f"Ban `{ban_id}` renewed. It now expires on {expires:%Y-%m-%d}.",
		                    ephemeral=True)

	# ============================================================
	@app_commands.command(name="mark_minor", description="[Staff] Apply the minors policy to a ban about a minor")
	@app_commands.choices(handling=[
		Choice(name="Age ban: share only the age reason (lesser conduct, or banned for age)", value=MINOR_AGE),
		Choice(name="Serious harm: keep the conduct record (evidence must be reviewed)", value=MINOR_SERIOUS),
	])
	@app_commands.guilds(GUILD)
	@AccessControl().check_access()
	async def mark_minor(self, interaction: discord.Interaction, ban_id: str, handling: Choice[str]) :
		"""
		Applies the minors policy to a ban whose user is credibly under 18. "Age ban" replaces the shared reason with the catalogue's age reason, everywhere it was delivered; "serious harm" keeps the conduct record (threats, doxxing, targeted harassment, scams) and requires reviewed evidence. Either way the record is kept for 2 years and its evidence is shown to Banwatch staff only.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		ban = BanTransactions().get(int(ban_id), override=True) if ban_id.isdigit() else None
		if ban is None or ban.status == ban_status.LIFTED :
			return await send_response(interaction, f"Ban `{ban_id}` was not found.", ephemeral=True)
		if handling.value == MINOR_SERIOUS and ban.status != ban_status.VERIFIED :
			return await send_response(interaction, "A minor's conduct record is only kept with evidence reviewed by staff. "
			                                        "Review the evidence first (Approve with Proof), or mark it as an age ban.",
			                           ephemeral=True)
		staffer = BanTransactions.approver(interaction.user)
		if handling.value == MINOR_AGE :
			BanTransactions().update(ban.ban_id, minor_status=MINOR_AGE)
			await Bans().change_ban_reason(ban.ban_id, AGE_REASON, staff=staffer, bot=self.bot)
			await retention.notify_origin(self.bot, ban.gid, f"Banwatch staff changed how ban `{ban.ban_id}` (user "
			                                                 f"`{ban.uid}`) is shared with other servers. Your own server "
			                                                 f"ban is not affected.")
		else :
			BanTransactions().update(ban.ban_id, minor_status=MINOR_SERIOUS)
		logging.info(f"[minors] {interaction.user.id} marked ban {ban.ban_id} as {handling.value}")
		expires = retention.expiry_of(BanTransactions().get(ban.ban_id, override=True),
		                              BanTransactions().previous_status(ban.ban_id)).expires_at
		await send_response(interaction, f"Ban `{ban.ban_id}` marked ({handling.name.split(':')[0].lower()}). It expires on "
		                                 f"{expires:%Y-%m-%d}; its evidence is now shown to Banwatch staff only.",
		                    ephemeral=True)

	# ============================================================
	@app_commands.command(name="reports", description="[Staff] List the open ban reports and what each one waits for")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def reports(self, interaction: discord.Interaction) :
		"""
		Lists every open ban report: first the ones that need staff, then the ones where the ban is hidden and the server was asked for evidence. Those need nothing from staff until the server answers.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		reports = BanReportTransactions().get_all_unhandled()
		if not reports :
			return await send_response(interaction, "There are no open reports.", ephemeral=True)
		await interaction.response.defer(ephemeral=True, thinking=True)
		ours = [report for report in reports if report.status in (OPEN, REVIEW)]
		waiting = [report for report in reports if report not in ours]
		channel = self.bot.get_channel(int(os.getenv("BANS")))
		lines = [f"**{len(ours)}** report(s) need staff, **{len(waiting)}** wait for the server."]
		for report in ours + waiting :
			made = report.created_at.replace(tzinfo=report.created_at.tzinfo or timezone.utc)
			link = f" {channel.get_partial_message(report.message_id).jump_url}" if channel and report.message_id else ""
			lines.append(f"- Report {report.id}, ban `{report.ban_id}`, made {discord.utils.format_dt(made, 'd')}: "
			             f"{banreports.state_line(report)}{link}")
		for chunk in chunk_lines(lines) :
			await interaction.followup.send(chunk, ephemeral=True)

	# ============================================================
	@app_commands.command(name="approve_pending",
	                      description="[Staff] Approve all pending bans whose reason contains a word")
	@AccessControl().check_access()
	@app_commands.guilds(GUILD)
	async def approve_pending(self, interaction: discord.Interaction, word: str, maximum: int = 100) :
		"""
		Approves every pending ban whose reason contains the given word and broadcasts them to the network, exactly as the approval button does one at a time. The matches are previewed and have to be confirmed before anything is approved.

		**Permissions:**
		- Requires BanWatch Staff access.
		"""
		word = word.strip()
		if not word :
			# An empty search term matches the reason of every pending ban in the database.
			return await send_response(interaction, "Please provide a word to search the ban reasons for.",
			                           ephemeral=True)
		# The lookup has to happen before the first response: Confirm.send_confirm() replies with
		# interaction.response.send_message(), which only works on an interaction nothing has
		# responded to or deferred yet.
		bans = BanTransactions().get_pending_by_reason(word)
		# A reported ban is decided together with its report, one at a time (Bans.approve_ban refuses it too).
		reported = {report.ban_id for report in BanReportTransactions().get_all_unhandled()}
		left_out = sum(ban.ban_id in reported for ban in bans)
		bans = [ban for ban in bans if ban.ban_id not in reported]
		safe_word = word.replace("`", "'")
		if not bans :
			note = f" {left_out} with an open report were left out; decide on those one by one." if left_out else ""
			return await send_response(interaction, f"No pending bans found with `{safe_word}` in the reason.{note}",
			                           ephemeral=True)

		targets = bans[:maximum]
		preview = [f"Found **{len(bans)}** pending ban(s) with `{safe_word}` in the reason. "
		           f"**{len(targets)}** would be approved and broadcast (limit: {maximum}).", ""]
		for ban in targets[:10] :
			reason = ban.reason[:80].replace("`", "'")
			preview.append(f"`{ban.ban_id}` - {reason}")
		if len(targets) > 10 :
			preview.append(f"...and {len(targets) - 10} more.")
		if left_out :
			preview.append(f"\n{left_out} more with an open report are left out; decide on those one by one.")
		preview.append("\nThis broadcasts every one of them to the whole network. Continue?")

		if not await Confirm(timeout=120).send_confirm(interaction, "\n".join(preview)[:1900]) :
			return await send_message(interaction.channel, f"Bulk approval of `{safe_word}` cancelled.")

		# Recorded on every ban this approves, so a bulk decision is traceable to the staff member who made it.
		approver = BanTransactions.approver(interaction.user, via="/staff approve_pending")
		count = 0
		for ban in targets :
			if count % 50 == 0 :
				await asyncio.sleep(0)
				logging.info(f"Queueing bulk approval, current count: {count}/{len(targets)}")
			queue().add(Bans().approve_ban(self.bot, ban, approved_by=approver), priority=0)
			count += 1
		await send_message(interaction.channel,
		                   f"Queued {count}/{len(bans)} (limit: {maximum}) pending bans matching "
		                   f"`{safe_word}` for approval, requested by {interaction.user.mention}.")




async def setup(bot: commands.Bot) :
	await bot.add_cog(Staff(bot))


# ============================================================
async def audit_ban(bot: commands.AutoShardedBot | commands.Bot, ban: BanTable):
	guild = bot.get_guild(ban.gid)
	if not guild :
		try :
			guild = await bot.fetch_guild(ban.gid)
		except discord.NotFound :
			return
	if not isinstance(guild, discord.Guild) :
		return
	user = bot.get_user(ban.uid)
	if not user :
		try :
			user = await bot.fetch_user(ban.uid)
		except discord.NotFound :
			return
	if not isinstance(user, discord.User) :
		return

	ban_entry = await guild.fetch_ban(user)
	if not ban_entry :
		return
	ban_checker = BanChecker(bot, ban_entry)
	await ban_checker.run()
	await ban_checker.evaluate_ban(guild, server_only=True, approved_by="system: /staff audit_bans")