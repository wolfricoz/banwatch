import asyncio
import logging
import os
from datetime import timezone

import discord
from discord_py_utilities.messages import send_message

from classes import banreports, staffcopies
from classes.queue import queue
from database.current import Bans
from database.transactions.BanReportTransactions import BanReportTransactions
from database.transactions.BanTransactions import BanTransactions
from resources.bans import ban_status
from view.buttons.banapproval import BanApproval
from view.buttons.evidencewaitbuttons import EvidenceWaitButtons


async def queue_ban_for_review(bot, ban: Bans, channel: discord.TextChannel = None) -> bool :
	"""Posts a single pending ban to the staff review queue with the approval buttons attached.

	This is the one place that builds the review embed - pending_bans() sweeps with it and
	revoke_bans() returns an individual ban with it, so the two can never drift apart.

	:return: True if the ban was queued, False if it could not be built (missing user/guild/reason).
	"""
	if channel is None :
		channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		logging.error(f"Ban channel {getattr(bot, 'BANCHANNEL', None)} not found, cannot queue ban {ban.ban_id}.")
		return False

	reason = ban.reason
	wait_id = ban.ban_id
	user = bot.get_user(ban.uid)
	guild = bot.get_guild(ban.gid)
	proof_count = len(ban.proof)

	# If the user is not found in the cache, fetch from the API
	if user is None :
		try :
			user = await bot.fetch_user(ban.uid)
		except discord.NotFound :
			logging.warning(f"Pending ban: user {ban.uid} not found.")
		except discord.HTTPException as e :
			logging.warning(f"Pending ban: failed to fetch user {ban.uid}: {e}")

	# If the guild is not found in the cache, fetch from the API
	if guild is None :
		logging.debug(f"Pending ban: guild {ban.gid} not in cache, fetching.")
		try :
			guild = await bot.fetch_guild(ban.gid)
		except discord.NotFound :
			logging.warning(f"Pending ban: guild {ban.gid} not found.")
		except discord.HTTPException as e :
			logging.warning(f"Pending ban: failed to fetch guild {ban.gid}: {e}")

	if user is None or guild is None or reason is None :
		logging.warning(
			f"Skipping pending ban {wait_id}: missing data "
			f"(user={user}, guild={guild}, reason={reason!r})")
		return False

	try :
		embed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({guild.owner})",
		                      description=f"{reason}")
		embed.add_field(name="Staff Member", value=ban.staff, inline=False)
		if ban.edited :
			embed.add_field(name=f"Edited by {ban.edited_by}", value=ban.edited.strftime('%m/%d/%Y'), inline=False)
		if proof_count > 0 :
			embed.add_field(name="Evidence attached",
			                value=f"{proof_count} piece{'s' if proof_count > 1 else ''} of evidence attached",
			                inline=False)

		banreports.show_in_review(embed, wait_id)
		embed.set_footer(text=f"/approve_ban {wait_id}")
		queue().add(staffcopies.send_tracked(wait_id, channel.send(f"", embed=embed, view=BanApproval(bot, wait_id, True))),
		            priority=2)
		return True
	except Exception as e :
		logging.error(
			f"Failed to build/queue pending-ban embed for {ban.uid} in {ban.gid}: {e}",
			exc_info=True)
		return False


# ============================================================
async def queue_ban_awaiting_evidence(bot, ban: Bans, channel: discord.TextChannel) -> bool :
	"""Posts one ban that waits for evidence from its server, with the buttons to verify or hide it.

	Shows any report about the ban without banreports.show_in_review(): that marks the report as in review, which would
	put a ban without new evidence in the review queue. Returns False when the post could not be built."""
	try :
		user = bot.get_user(ban.uid)
		if user is None :
			try :
				user = await bot.fetch_user(ban.uid)
			except discord.HTTPException as e :
				logging.warning(f"Ban {ban.ban_id} awaiting evidence: failed to fetch user {ban.uid}: {e}")
		# From the database when BanWatch left the server: nobody can be asked there, so staff have to decide.
		server = bot.get_guild(ban.gid) or f"{ban.guild.name} (BanWatch is no longer in this server)"
		embed = discord.Embed(title=f"{user or 'Unknown user'} ({ban.uid}) was banned in {server}"[:256],
		                      description=f"{ban.reason}")
		embed.add_field(name="Staff Member", value=ban.staff, inline=False)
		since = ban.status_changed_at
		waiting = ""
		if since is not None :
			since = since.replace(tzinfo=since.tzinfo or timezone.utc)
			waiting = f", waiting since {discord.utils.format_dt(since, 'd')} ({discord.utils.format_dt(since, 'R')})"
		embed.add_field(name="Status", value=f"{ban_status.LABELS[ban.status]}{waiting}", inline=False)
		embed.add_field(name="Evidence on record", value=str(len(ban.proof)), inline=False)
		reports = BanReportTransactions().get_unhandled(ban.ban_id)
		if reports :
			embed.add_field(name=f"⚠️ Reported by the banned user (report {reports[-1].id})",
			                value=banreports.state_line(reports[-1]), inline=False)
		embed.set_footer(text=f"Ban ID: {ban.ban_id}")
		queue().add(staffcopies.send_tracked(ban.ban_id, channel.send(embed=embed, view=EvidenceWaitButtons())), priority=2)
		return True
	except Exception as e :
		logging.error(f"Failed to queue the evidence post for ban {ban.ban_id}: {e}", exc_info=True)
		return False


# ============================================================
async def bans_awaiting_evidence(bot, channel: discord.TextChannel, limit: int | None = None) -> None :
	"""The second part of the daily post: the bans still waiting for evidence, longest waiting first. No staff ping, as
	the server has to act and not staff."""
	bans, posted = BanTransactions().get_awaiting_evidence(), 0
	for ban in bans[:limit or None] :
		await asyncio.sleep(0)
		posted += await queue_ban_awaiting_evidence(bot, ban, channel)
	logging.info(f"Bans awaiting evidence: queued {posted} of {len(bans)}.")
	if posted :
		await send_message(channel, f"{posted} of {len(bans)} ban(s) awaiting evidence are posted here. They stay hidden "
		                            f"until their server adds evidence, or until you verify or hide them.", error_mode='warn')


# ============================================================
async def pending_bans(bot, revoked=False, limit = None) :
	bans = BanTransactions().get_all_pending()
	channel = bot.get_channel(bot.BANCHANNEL)
	ban: Bans
	found_bans = []
	if revoked :
		await send_message(channel, "fetching pending bans after revoking ban")
	count = 0

	for ban in bans :
		if limit and count >= limit :
			break
		if count % 10 == 0:
			await asyncio.sleep(0)
		count += 1
		if not await queue_ban_for_review(bot, ban, channel=channel) :
			continue
		found_bans.append(ban)
	logging.info(f"Pending bans: queued {len(found_bans)} for review.")
	if len(found_bans) < 1 :
		await send_message(channel, f"No pending bans, good job team!", error_mode='ignore')
	else :
		await send_message(channel, f"Heres the pending bans <@&{os.getenv('STAFF_ROLE')}>!", error_mode='warn')
	await bans_awaiting_evidence(bot, channel, limit)
