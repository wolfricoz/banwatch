import asyncio
import logging
import os

import discord
from discord_py_utilities.messages import send_message

from classes import banreports, evidencereview, staffcopies
from classes.queue import queue
from database.current import Bans
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions, WAITING
from view.buttons.banapproval import BanApproval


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
	unreviewed = sum(1 for proof in ban.proof if proof.status in WAITING)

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
			                value=f"{proof_count} piece{'s' if proof_count > 1 else ''} of evidence attached"
			                      f"{f', {unreviewed} waiting for approval' if unreviewed else ''}",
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
async def pending_evidence(bot, channel: discord.TextChannel, limit: int | None = None, ping: bool = True) -> None :
	"""The second part of the daily post: posts the evidence that still waits for a staff decision again, oldest first.
	Each post replaces the previous one of that evidence. ping: False when the bans already pinged staff."""
	waiting = ProofTransactions().get_waiting()
	if not waiting :
		return
	chosen = waiting[:limit or None]
	for proof_id in chosen :
		queue().add(evidencereview.repost(bot, proof_id), priority=2)
	logging.info(f"Pending evidence: queued {len(chosen)} of {len(waiting)} for review.")
	mention = f" <@&{os.getenv('STAFF_ROLE')}>" if ping else ""
	await send_message(channel, f"{len(chosen)} of {len(waiting)} piece(s) of evidence waiting for approval are posted "
	                            f"here{mention}.", error_mode='warn')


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
	await pending_evidence(bot, channel, limit, ping=not found_bans)
