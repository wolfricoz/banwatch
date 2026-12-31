"""This class generates the ban list, with functions to update it, and to check for similar names"""
import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands
from discord_py_utilities.exceptions import NoChannelException, NoPermissionException
from discord_py_utilities.invites import check_guild_invites
from discord_py_utilities.messages import send_message

from classes import evidencereview, staffcopies
from classes.access import AccessControl
from classes.appeal import inform_user
from classes.ban import prebanwatch
from classes.ban.ban_channel import SLOW_COOLDOWN, UNREACHABLE, UNSET, resolve_ban_channel, warn_missing_ban_channel
from classes.configdata import ConfigData
from classes.queue import queue
from classes.server import Server
from classes.singleton import Singleton
from data.config.mappings import Channels
from data.variables.messages import EVIDENCE_REVIEWED
from database.current import BanMessages, Proof
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanReportTransactions import BanReportTransactions
from database.transactions.BanTransactions import BanTransactions
from resources.bans import ban_status
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions
from view.buttons.baninform import BanInform

# The sweep imports a server's whole existing ban list. Only users banned this recently get the notice DM;
# older imports fall under the Art. 14(5)(b) exception recorded in compliance/04-dpia.md (risk 5.11).
SWEEP_NOTICE_DAYS = 30


# ============================================================
async def recently_banned_ids(guild: discord.Guild, days: int = SWEEP_NOTICE_DAYS,
                              since: datetime | None = None) -> set[int] :
	"""Ids of users banned in `guild` within `days`, or after `since` if given, read from the audit log.

	Discord's ban list carries no date, so the audit log (kept 45 days) is the only source. Without View Audit
	Log, or if Discord refuses, this returns an empty set and nobody from this sweep is notified: the safe
	direction for a bulk import. An opted-out server's import skips everyone then (classes/ban/prebanwatch.py)."""
	since = since or datetime.now(tz=timezone.utc) - timedelta(days=days)
	recent = set()
	try :
		async for entry in guild.audit_logs(limit=None, action=discord.AuditLogAction.ban, after=since) :
			if entry.target is not None :
				recent.add(entry.target.id)
	except (discord.Forbidden, discord.HTTPException) as e :
		logging.info(f"Cannot read ban dates in {guild.name}({guild.id}); no sweep notices sent: {e}")
		return set()
	return recent


class Bans(metaclass=Singleton) :

	def __init__(self) :
		pass

	# ============================================================
	async def update(self, bot, override=False) :
		"""Updates the ban list"""
		guild: discord.Guild
		known_guilds = ServerTransactions().get_all()
		count = 0
		for guild in bot.guilds :
			try :
				if count % 10 == 0 :
					logging.info(f"Updating guilds... {count}/{len(bot.guilds)}")
					await asyncio.sleep(0)
				count += 1
				# Logged per guild, not per 10: if a guild stalls, the last line printed names it.
				logging.debug(f"[{count}/{len(bot.guilds)}] Processing {guild.name}({guild.id})")
				if guild.id in known_guilds :
					known_guilds.remove(guild.id)
				try :
					ServerTransactions().add(guild.id, guild.owner.name if guild.owner else 'unknown', guild.name,
					                         len(guild.members), None)
					await Bans().check_guild_invites(bot, guild)
				except Exception as e :
					logging.error(f"Error processing guild {guild.id}: {e}")
				await Bans().check_guild_bans(bot, guild)
			except Exception as e :
				logging.warning(f"Error processing guild {guild.id}: {e}")
		logging.info(
			f"Finished updating {count}/{len(bot.guilds)} guilds. {len(known_guilds)} guilds no longer known, removing...")

		count = 0
		g_count = len(known_guilds)
		for k in known_guilds :
			if count % 10 == 0 :
				logging.info(f"cleaning up guilds... {count}/{g_count}")
				await asyncio.sleep(0)
			count += 1

			ServerTransactions().delete_soft(k)
		await BanTransactions().populate_cache()
		logging.info('Finished updating bans.')

	# ============================================================
	def create_ban_id(self, user_id, guild_id) :
		return user_id + guild_id

	# ============================================================
	async def inform_server(self, bot: commands.Bot, guild: discord.Guild, banembed: discord.Embed, ban_id: int) :

		# banembed names the banned user and quotes the ban reason: it goes to the mod channel or
		# nowhere. Without one, the receiving server is told - in a random channel we can reach -
		# that it is missing out on ban reports, with no ban details in that warning.
		modchannel = await resolve_ban_channel(guild)
		if modchannel is None :
			await warn_missing_ban_channel(guild, source="broadcast", cooldown=SLOW_COOLDOWN)
			return
		options = BanInform(ban_class=Bans(), ban_id=ban_id)
		try :
			message = await send_message(modchannel, embed=banembed, view=options)
		except (discord.Forbidden, discord.HTTPException, NoPermissionException, NoChannelException) as e :
			logging.warning(f"Could not inform {guild.name}({guild.id}) about ban {ban_id}: {e}")
			await warn_missing_ban_channel(guild, problem=UNREACHABLE, source="broadcast",
			                               cooldown=SLOW_COOLDOWN, exclude=modchannel)
			return
		if message is None :
			# send_message swallows Forbidden in its default error mode and returns None; without
			# this guard the next line raises AttributeError inside the queue.
			logging.warning(f"No message returned when informing {guild.name}({guild.id}) about ban {ban_id}")
			return
		BanMessageTransactions().add_ban_message(ban_id, guild.id, message.id)

	# ============================================================
	async def check_guilds(self, interaction, bot, guild, user, banembed, wait_id, open_thread=False, verified=False,
	                       silent=False, approved_by: str | None = None, notify_user: bool = False,
	                       decided: bool = False) :
		"""Broadcasts the ban and marks it approved. approved_by defaults to whoever pressed the button
		behind `interaction`; callers without an interaction (staff buttons, bulk approval, the sweep) pass it.
		The banned user gets the notice DM unless silent; notify_user sends it for a silent broadcast too
		(the sweep sets it for recent bans, see SWEEP_NOTICE_DAYS).
		decided: a staff member decided on this ban in the review queue, which also ends a dispute."""
		if approved_by is None and interaction is not None :
			approved_by = BanTransactions.approver(interaction.user)
		# approved_channel = bot.get_channel(bot.APPROVALCHANNEL)
		# await self.send_to_ban_channel(approved_channel, banembed, guild, user, bot, wait_id)
		# return

		approved_channel = bot.get_channel(bot.APPROVALCHANNEL)
		# A concealed ban is never shared, whoever approves it: staff may hide (and pull) a ban while its review message
		# is still open, or after the sweep re-adds it as approved. It keeps its status. The one exception is the
		# decision on a disputed ban.
		status = self.status_of(wait_id)
		hidden = status in ban_status.CONCEALED and not (decided and status == ban_status.DISPUTED)
		if hidden :
			logging.info(f"Ban {wait_id} is {status}: not shared with other servers.")
		count = 0
		for guilds in ([] if hidden else bot.guilds) :
			count += 1
			if count % 5 == 0 :
				# To prevent locking up the event loop for too long, we yield control every 5 iterations to allow other tasks to run.
				await asyncio.sleep(0)
			if guilds.id == guild.id :
				continue
			# The setting stays stored when premium ends, so check both.
			if ConfigData().get_key(guilds.id, "receive_all", False) is True and AccessControl().is_premium(guilds.id) :
				queue().add(self.inform_server(bot, guilds, banembed, wait_id, ), priority=0)
			if user in guilds.members and not silent :
				queue().add(self.inform_server(bot, guilds, banembed, wait_id), priority=0)
		if not hidden :
			BanTransactions().set_status(wait_id, ban_status.VERIFIED if verified else ban_status.APPROVED, approved_by,
			                             ban_status.DECIDED)
		if interaction is not None :
			try :
				await interaction.message.delete()
			except discord.NotFound :
				# Another moderator already handled (and removed) the approval message (BANWATCH-18).
				pass
		if not silent or notify_user :
			queue().add(inform_user(guild, user), 0)

		queue().add(self.send_to_ban_channel(approved_channel, banembed, guild, user, bot, wait_id))

	# ============================================================
	async def notify_origin_server(self, bot, ban_id: int, silent: bool = False) -> None :
		"""Tells the server that reported a ban that the BanWatch team has approved it.

		Extracted from the approval buttons so the bulk approval command sends the exact same
		notice and the two can never drift apart.
		"""
		ban = BanTransactions().get(ban_id, override=True)
		if ban is None :
			logging.warning(f"Cannot notify origin server: ban {ban_id} not found.")
			return
		guild = bot.get_guild(ban.gid)
		if guild is None :
			try :
				guild = await bot.fetch_guild(ban.gid)
			except (discord.NotFound, discord.HTTPException) :
				logging.error(f"Failed to fetch guild with id {ban.gid}")
				return
		channel = await ConfigData().get_channel(guild)
		if channel is None :
			logging.info(f"Guild {guild} has no channel")
			return
		action = "edited" if ban.edited else "approved"
		suffix = "." if silent else f" and broadcast with ban reason: \n{ban.reason}"
		await send_message(channel, f"Your ban {ban_id} has been {action} by the BanWatch team{suffix}")

	# ============================================================
	async def approve_ban(self, bot, ban, approved_by: str | None = None, verified: bool = False,
	                      individual: bool = False) -> bool :
		"""Approves and broadcasts a single pending ban without a review message to click.
		approved_by: the staff member behind the bulk approval (see BanTransactions.approver).

		The approval buttons build their embed from interaction.message, which a bulk caller does
		not have, so this rebuilds the same embed from the ban record and hands it to
		check_guilds - which is what actually flips approved and fans the ban out to the network.

		individual: a staff member decided on this one ban (the website's queue), like pressing its button. The report
		and reason checks below only protect against bulk approval, so they are skipped, and a disputed ban whose server
		added evidence can be approved too. verified: with proof.

		:param ban: a Bans row with its guild relationship eagerly loaded (the invite is read here).
		:return: True when the ban was queued for broadcast, False when it is hidden or reported, its guild or user could
		         not be resolved or its reason fails the auto-hide rules, in which case the ban stays pending.
		"""
		# Pending rows are not guaranteed to have been vetted: the hidden-server path and the
		# pre-ban row ban_member writes store the raw reason, and the rules may have tightened since.
		# A bulk approval matches on a word, so a cross-ban or low-value reason containing that word
		# would otherwise be broadcast with the rest.
		if not (BanTransactions().in_review(ban) if individual else ban.status == ban_status.PENDING) :
			# A concealed ban is not shared; approving it here would also tell the origin server it was broadcast.
			logging.warning(f"Skipping approval of {ban.ban_id}: the ban is {ban.status}, not in review.")
			return False
		if not individual and BanReportTransactions().get_unhandled(ban.ban_id) :
			# The banned user reported it: a staff member decides on the ban and the report together.
			logging.warning(f"Skipping approval of {ban.ban_id}: there is an open report about it.")
			return False
		from classes.ban.BanChecker import BanChecker
		verdict = None if individual else await BanChecker.auto_hide_verdict(ban.reason, uid=ban.uid)
		if verdict :
			logging.warning(f"Skipping approval of {ban.ban_id}: reason fails the ban rules ({verdict}).")
			return False
		guild = bot.get_guild(ban.gid)
		if guild is None :
			# No fetch_guild fallback on purpose: the broadcast path calls guild.get_channel() and
			# reads guild.owner, neither of which work on an uncached guild, and a guild the bot is
			# no longer in cannot be broadcast for anyway.
			logging.warning(f"Skipping approval of {ban.ban_id}: guild {ban.gid} is not cached.")
			return False
		user = bot.get_user(ban.uid)
		if user is None :
			try :
				user = await bot.fetch_user(ban.uid)
			except (discord.NotFound, discord.HTTPException) as e :
				logging.warning(f"Skipping approval of {ban.ban_id}: could not fetch user {ban.uid}: {e}")
				return False
		owner = guild.owner
		banembed = discord.Embed(title=f"{user} ({user.id}) was banned in {guild}({owner})",
		                         description=f"{ban.reason}")
		if verified :
			banembed.add_field(**EVIDENCE_REVIEWED)
		# "ban ID: {id}" is parsed back out of this footer by get_ban_id(), so keep the format.
		banembed.set_footer(text=f"Server Invite: {ban.guild.invite} Server Owner: {owner} ban ID: {ban.ban_id} ")
		queue().add(self.notify_origin_server(bot, ban.ban_id), priority=0)
		await self.check_guilds(None, bot, guild, user, banembed, ban.ban_id, False, verified=verified,
		                        approved_by=approved_by, decided=individual)
		return True

	# ============================================================
	async def send_to_ban_channel(self, approved_channel, banembed, guild, user, bot: commands.Bot,
	                              wait_id) :
		updated = await staffcopies.update_approved_post(approved_channel, wait_id, banembed)
		approved_message = updated or await approved_channel.send(embed=banembed)
		BanTransactions().update(wait_id, message=approved_message.id)
		BanMessageTransactions().add_ban_message(ban_id=wait_id, guild_id=guild.id, message_id=approved_message.id)

		dev_guild: discord.Guild = bot.get_guild(bot.SUPPORTGUILD)

		queue().add(self.open_thread(user, guild, approved_message, dev_guild, bot, updated is not None),
		            priority=1)

	# ============================================================
	async def open_thread(self, user, guild, approved_message, dev_guild: discord.Guild, bot, updated: bool = False) :
		"""Opens the thread with the ban's evidence. updated: the post existed already, so it may have a thread."""
		evidence_channel = bot.get_channel(bot.BANCHANNEL)
		wait_id = guild.id + user.id
		mod_channel = guild.get_channel(int(ConfigData().get_key(guild.id, "modchannel")))
		try :
			if updated and await staffcopies.find_channel(bot, approved_message.id) is not None :
				for evidence in ProofTransactions().get(ban_id=wait_id) :
					# Copies from before they were recorded are still in the thread, unless clear_unshared() took them out.
					if evidence.thread_messages is not None or evidence.submitted_by is not None :
						queue().add(evidencereview.share_in_thread(bot, evidence))
				return
			thread = await approved_message.create_thread(name=f"Ban Information for {user.name}")
			logging.info(f"Created thread {thread.name} in {thread.guild.name}")
			prev_bans = await self.check_previous_bans(approved_message, dev_guild, user.id)
			if prev_bans :
				logging.info(f"Previous bans for {user.name}: {prev_bans}")
				text_bans = '\n'.join([f"{ban.jump_url}" for ban in prev_bans])
				await send_message(thread, f"Previous bans for {user.name}:"
				                           f"\n{text_bans}")
			# Moderators of other servers can read this thread, so it gets only what they may see.
			entries = ProofTransactions().get(ban_id=wait_id)
			if not entries :
				return
			await send_message(thread, f"## __Proof for {wait_id}__")
			evidence: Proof
			for evidence in entries :
				queue().add(evidencereview.share_in_thread(bot, evidence))
		except Exception as e :
			logging.warning(f"Failed to create thread for ban {wait_id} in {guild.name}: {e}")

	# ============================================================
	async def check_previous_bans(self, original_message, dev_guild: discord.Guild, user_id) -> list[discord.Message] :
		ban_record = BanTransactions().get_all_user(user_id)

		ban_channel: discord.TextChannel = dev_guild.get_channel(int(os.getenv("APPROVED")))
		bans = []

		for ban in ban_record :
			if ban.message :
				message = await ban_channel.fetch_message(ban.message)
				bans.append(message)
		return bans

	# ============================================================
	async def create_invite(self, bot: commands.AutoShardedBot | commands.Bot, guild: discord.Guild,
	                        force_new: bool = False) -> str :
		invite = None
		if not force_new :

			server = ServerTransactions().get(guild.id)
			if server :
				invite = server.invite

		channel = await ConfigData().get_channel(guild, Channels.INVITE, optional=True)
		inv = await check_guild_invites(bot, guild, invite, channel=channel)
		return inv

	# ============================================================
	def get_ban_id(self, embed: discord.Embed) :
		match = re.search(r'ban ID: (\w+)', embed.footer.text)
		return match.group(1) if match else None

	# ============================================================
	async def find_ban_record(self, bot, ban_id, channel=None) :
		"""This function searches through channels for messages with embeds matching the ban id, when found it returns the message and embed.
		:param bot:
		:param ban_id:
		:param channel:
		:return:
		"""
		if channel is None :
			channel = bot.get_channel(int(os.getenv("APPROVED")))

		async for message in channel.history() :
			if message.author.id != bot.user.id :
				continue
			if len(message.embeds) < 1 :
				continue
			embed = message.embeds[0]
			if not embed.footer.text :
				continue
			result = self.get_ban_id(embed)
			if result and int(ban_id) == int(result) :
				BanMessageTransactions().add_ban_message(ban_id, channel.guild.id, message.id)
				return message, embed
		return None, None

	# ============================================================
	async def revoke_bans(self, bot: commands.Bot, ban_id, reason, staff=False, changed_by: str | None = None) -> int :
		"""Pulls the copies of a ban delivered to other servers' mod channels; with staff=True it also
		returns the ban to the review queue (see return_to_queue).

		reason is posted as a reply to each copy before it goes; that reply quotes the copy's title, which
		names the user. Pass reason=None to delete without a reply.

		:return: the number of delivered copies queued for deletion.
		"""
		ban_messages = BanMessageTransactions().get_by_ban_id(ban_id=ban_id)
		ban_message: BanMessages
		queued = 0
		staff_copy = self.staff_copy_id(ban_id)

		for ban_message in ban_messages :
			if staff_copy is not None and int(ban_message.message_id) == staff_copy :
				# BanWatch's own copy in the staff approved channel, recorded under the origin (or support)
				# server's id. It is not in that server's mod channel, so there is nothing to delete there;
				# staffcopies removes it with the record. Only the stale row goes.
				BanMessageTransactions().delete_bm(staff_copy)
				continue
			# An uncached guild is one the bot has left: there is no channel to delete from. (This used to call
			# bot.fetch_guild without await, which handed a coroutine on and raised.)
			guild = bot.get_guild(ban_message.server_id)
			if guild is None :
				logging.info(f"Guild {ban_message.server_id} not found for ban message {ban_message.message_id}")
				continue
			channel = await ConfigData().get_channel(guild, "modchannel")
			if channel is None :
				logging.info("No modchannel found, skipping")
				continue

			queue().add(self.delete_message(channel, ban_message.message_id, reason=reason), priority=0)
			BanMessageTransactions().delete_bm(int(ban_message.message_id))
			queued += 1

		if staff :
			# A staff revoke retracts the whole verdict, not just the broadcast, so the ban goes
			# back to square one and in front of staff again. This sits OUTSIDE the message loop
			# on purpose: it used to run per ban message, which meant a ban with no broadcast
			# messages left - or one whose mod channels were all unreachable - kept its
			# status and never returned to the queue. The non-staff callers (unban, and the hide
			# buttons, which have just hidden the ban) only want the messages pulled.
			await self.return_to_queue(bot, int(ban_id), changed_by)
		return queued

	# ============================================================
	async def hide_and_revoke(self, bot: commands.Bot, ban_id: int, reason: str | None,
	                          changed_by: str | None = None) -> int | None :
		"""Hides a ban and pulls the copies already delivered to other servers, in that order, so the
		ban is never visible or pending in between. Unlike a staff revoke it does
		not return the ban to the review queue.

		:return: the number of copies queued for deletion, or None when the ban does not exist.
		"""
		if not BanTransactions().set_status(ban_id, ban_status.HIDDEN, changed_by, ban_status.HIDDEN_BY_STAFF) :
			return None
		return await self.revoke_bans(bot, ban_id, reason)

	# ============================================================
	@staticmethod
	def staff_copy_id(ban_id) -> int | None :
		"""The message id of BanWatch's own copy of the ban in the staff approved channel, if it has one."""
		try :
			ban = BanTransactions().get(int(ban_id), override=True)
		except (TypeError, ValueError) :
			return None
		message = getattr(ban, "message", None)
		return message if isinstance(message, int) else None

	# ============================================================
	@staticmethod
	def status_of(ban_id) -> str | None :
		"""The stored ban's status, or None for a missing ban or an unreadable id."""
		try :
			ban = BanTransactions().get(int(ban_id), override=True)
		except (TypeError, ValueError) :
			return None
		return ban.status if ban is not None else None

	# ============================================================
	@classmethod
	def is_hidden(cls, ban_id) -> bool :
		"""True when the stored ban is kept from other servers by its status; a missing ban counts as not hidden."""
		return cls.status_of(ban_id) in ban_status.CONCEALED

	# ============================================================
	async def return_to_queue(self, bot: commands.Bot, ban_id: int, changed_by: str | None = None) -> bool :
		"""Resets a ban to pending and re-posts it to the staff review queue.

		:return: True if the ban was reset and queued for review.
		"""
		from classes.tasks import queue_ban_for_review
		ban = BanTransactions().set_status(ban_id, ban_status.PENDING, changed_by, ban_status.REVOKED)
		if not ban :
			logging.warning(f"Cannot return ban {ban_id} to the review queue: ban not found.")
			return False
		logging.info(f"Ban {ban_id} reset to pending and returned to the review queue.")
		return await queue_ban_for_review(bot, ban)

	# ============================================================
	async def delete_message(self, channel: discord.TextChannel, message_id, reason=None) :
		try :
			message = await channel.fetch_message(message_id)
			if reason :
				await message.reply(f"Ban `{message.embeds[0].title}` revoked. Reason:\n{reason}")

			await message.delete()
			logging.info(f"Deleted ban message {message_id} in {channel.guild.name}")
		except discord.NotFound :
			logging.info(f"Ban message {message_id} not found in {channel.guild.name}, may have already been deleted")
		except discord.Forbidden :
			logging.error(f"Missing permissions to delete ban message {message_id} in {channel.guild.name}")
		except Exception as e :
			logging.error(f"Error deleting ban message {message_id} in {channel.guild.name}: {e}")

	# ============================================================
	
	async def check_guild_bans(self, bot: commands.AutoShardedBot, guild: discord.Guild) :
		if not guild :
			logging.error("check_guild_bans called without a guild")
			return
		me = guild.me
		if me is None :
			try :
				me = await guild.fetch_member(bot.user.id)
			except (discord.NotFound, discord.HTTPException) as e :
				logging.warning(f"Could not resolve bot member in {guild.name}({guild.id}), skipping: {e}")
				return

		if not me.guild_permissions.ban_members :
			logging.warning(
				f"No ban_members permission in {guild.name}({guild.id}), skipping guild (bans left untouched)")
			# Runs on every sweep, so throttle: staff hear about this at most once an hour.
			from classes.permissions_notice import PermissionNotice
			await PermissionNotice.notify(
				guild, missing=["ban_members"], purpose="View your servers bans", throttle=True)
			return

		db_server = ServerTransactions().get(guild.id)
		if db_server and db_server.hidden is True :
			return

		modchannel = await resolve_ban_channel(guild)
		if not modchannel :
			logging.info(f"No usable modchannel for {guild.name}({guild.id}), skipping bans")
			# The sweep is the only thing that would ever notice, and it says nothing. Tell the
			# server - once a day, in a random channel we can reach - that its bans are going
			# nowhere. No ban details: the channel may be public.
			configured = ConfigData().get_key_or_none(guild.id, Channels.MOD_CHANNEL)
			await warn_missing_ban_channel(
				guild, problem=UNSET if not configured else UNREACHABLE, source="sweep",
				cooldown=SLOW_COOLDOWN)
			return

		count = 0
		server = Server(guild.id)
		scanned = 0
		scan_start = time.perf_counter()
		# Read from the audit log on the first new ban only, so a sweep that finds nothing costs nothing extra.
		recent_ids: set[int] | None = None
		# Bans removed by expiry or erasure must not come back while they stand on Discord (DPIA action 12).
		# Those removed by the pre-BanWatch opt-out do come back once the server opts in again.
		await prebanwatch.sync(bot, guild.id)
		suppressed = SuppressionTransactions().get_ids_for_guild(guild.id)
		seen: set[int] = set()
		# Read from the audit log when an opted-out server has a ban we don't know (classes/ban/prebanwatch.py).
		since_join: set[int] | None = None
		skipped = 0

		async for banentry in guild.bans(limit=None) :
			scanned += 1
			if scanned % 250 == 0 :
				logging.info(
					f"Scanned {scanned} bans in {guild.name}({guild.id}) "
					f"({time.perf_counter() - scan_start:.1f}s, {count} new)")
				await asyncio.sleep(0)

			ban_id = banentry.user.id + guild.id
			seen.add(ban_id)
			if ban_id in suppressed :
				# Marks it as seen: a flagged ban whose removal still waits must not count as lifted.
				server.check_ban(banentry.user.id)
				continue
			if banentry.user.bot :
				continue
			if server.check_ban(banentry.user.id) :
				continue
			# Asked per ban: the server may opt out while its list is being imported.
			if prebanwatch.opted_out(guild.id) :
				if since_join is None :
					since_join = await prebanwatch.banned_since_join(guild)
				if banentry.user.id not in since_join :
					skipped += 1
					continue
			from classes.ban.BanChecker import BanChecker
			if recent_ids is None :
				recent_ids = await recently_banned_ids(guild)
			ban_checker = BanChecker(bot, banentry)
			await ban_checker.run()
			await ban_checker.evaluate_ban(guild, server_only=True, notify_user=banentry.user.id in recent_ids)

			count += 1
			if count % 25 == 0 :
				logging.info(f"Found {count} new bans so far in {guild.name}({guild.id})")
				await asyncio.sleep(0)

		# A suppressed ban that is gone from Discord was lifted while we were not watching: clear it, so a later
		# re-ban creates a fresh record. Only after a complete scan, or a partial list would clear too much.
		SuppressionTransactions().clear_missing(guild.id, seen)

		if skipped :
			logging.info(f"Skipped {skipped} pre-BanWatch bans in {guild.name}({guild.id}): the server opted out")

		missed_targets = server.check_missed_ids()
		removed = server.remove_missing_ids(missed_targets)

		logging.info(
			f"Found {count} new bans in {guild.name}({guild.id}) after scanning {scanned} in "
			f"{time.perf_counter() - scan_start:.1f}s. Removed {removed}/{len(missed_targets)} stale bans.")

	INVITE_TIMEOUT = 30

	# ============================================================
	async def check_guild_invites(self, bot: commands.AutoShardedBot, guild: discord.Guild) :
		try :
			await asyncio.wait_for(self._resolve_guild_invite(bot, guild), timeout=self.INVITE_TIMEOUT)
		except asyncio.TimeoutError :
			logging.warning(
				f"Invite resolution for {guild.name}({guild.id}) exceeded {self.INVITE_TIMEOUT}s "
				f"(likely rate limited), skipping - guild keeps its existing invite.")

	# ============================================================
	async def _resolve_guild_invite(self, bot: commands.AutoShardedBot, guild: discord.Guild) :
		guild_record = ServerTransactions().get(guild.id)
		if guild_record and guild_record.invite :
			try :
				await bot.fetch_invite(guild_record.invite)
				return
			except discord.HTTPException :
				# NotFound subclasses HTTPException, so this covers the expired case too.
				logging.info(f"{guild.name}({guild.id})'s invite expired, creating a new one.")

		# No stored invite reaches here silently, which is what made this look like a hang. Say so.
		logging.info(f"Creating a new invite for {guild.name}({guild.id})")

		me = guild.me
		for channel in guild.channels :
			# Only text channels can produce invites; categories return 400 and everything else is
			# wasted calls. permissions_for reads the local cache, so channels we cannot invite from
			# are skipped without touching the API at all - this is what removes the rate limiting.
			if not isinstance(channel, discord.TextChannel) :
				continue
			if me is not None and not channel.permissions_for(me).create_instant_invite :
				continue
			try :
				invite = await channel.create_invite(reason="BanWatch invite")
			except discord.Forbidden :
				continue
			except discord.HTTPException as e :
				logging.debug(f"Could not create invite in #{channel.name} ({guild.id}): {e}")
				continue
			ServerTransactions().update(guild.id, invite=invite.url)
			logging.info(f"Created invite for {guild.name}({guild.id})")
			return

		# Nothing could be created - fall back to an existing invite if the guild has one.
		try :
			invite = (await guild.invites())[0]
			ServerTransactions().update(guild.id, invite=invite.url)
			logging.info(f"Reused existing invite for {guild.name}({guild.id})")
		except discord.Forbidden :
			logging.info(f"No permission to fetch invites in {guild.name}({guild.id})")
		except IndexError :
			logging.info(f"{guild.name}({guild.id}) has no invites.")
		except discord.NotFound :
			# The bot left the guild while the sweep was running (BANWATCH-HN).
			logging.info(f"{guild.name}({guild.id}) is no longer available, no invite created.")
		except Exception as e :
			logging.error(f"Error creating invite for {guild.name}({guild.id}): {e}")

	# ============================================================
	async def add_ban(self, user_id, guild_id, reason, staff, status: str = ban_status.PENDING, remove_deleted=True,
	                  check_result="Not set", approved_by: str | None = None, reason_code: str = ban_status.ADDED,
	                  cross_ban_id: int | None = None) :
		"""Adds a ban to the database with a status (ban_status). A ban without a usable reason is always hidden.
		approved_by: who approved it, or made this change. check_result: what the ban rules said, for the log.
		cross_ban_id: the ban this one was cross-banned from; read from the reason when it is not given."""
		if reason is None or reason == "" or reason.lower() == "none" :
			status = ban_status.HIDDEN
			reason = "No reason given"
		# A /copy_bans copy of a ban without a reason ("[Migrated from X]", or "[Migrated from X]None" before the
		# fix) has no reason either. The prefix stays: it records where the copy came from.
		from classes.ban.BanChecker import BanChecker
		if BanChecker.migrated_source(reason)[0] and BanChecker.original_reason(reason).strip().lower() in ("", "none") :
			status = ban_status.HIDDEN

		if reason.lower().startswith('[hidden]') :
			status = ban_status.HIDDEN
			reason = reason[8 :]
		if cross_ban_id is None :
			cross_ban_id = BanChecker.cross_ban_id(reason, user_id, guild_id)
		# No reason in the log line (DPIA 5.8).
		logging.info(f"Adding ban for {user_id} in {guild_id}, status: {status} (check: {check_result})")
		return BanTransactions().add(user_id, guild_id, reason, staff, status=status,
		                             remove_deleted=remove_deleted, approved_by=approved_by, reason_code=reason_code,
		                             cross_ban_id=cross_ban_id)

	# ============================================================
	async def delete_ban(self, user_id, guild_id, permanent=False) :
		"""Removes a ban from the database"""

		if permanent :
			BanTransactions().delete_permanent(user_id + guild_id, reason="delete_ban(permanent=True)")
		BanTransactions().delete_soft(user_id + guild_id, changed_by="system: unbanned on Discord")

	# ============================================================
	async def get_user_bans(self, user_id) :
		return BanTransactions().get_all_user(user_id)

	# ============================================================
	async def change_ban_reason(self, ban_id: int, reason: str, staff: str | None = "unknown", bot=None) :
		"""
		Alters the ban reason for a ban, this is done to ensure that the ban follows the banwatch guidelines; only by banwatch staff!
		With `bot`, the copies already delivered to servers are updated to the new reason too.
		"""
		BanTransactions().update(ban_id, reason=reason, edited=datetime.now(tz=timezone.utc), edited_by=staff)
		if bot is not None :
			await self.update_delivered_reason(bot, ban_id, reason)

	# ============================================================
	async def update_delivered_reason(self, bot, ban_id: int, reason: str) -> int :
		"""Puts `reason` into every delivered copy of a ban: the embeds in other servers' mod channels (tracked in
		ban_messages) and Banwatch's own copy in the approval channel (bans.message). Used when a reason is
		redacted or edited by staff (compliance/04-dpia.md, action 7). The message stays: servers keep the
		warning, only its text changes. Returns how many edits were queued.

		ban_messages has no channel id, so, like revoke_bans, this looks in each server's current mod channel;
		a copy in a channel the server has since replaced is skipped and logged."""
		queued = 0
		for ban_message in BanMessageTransactions().get_by_ban_id(ban_id=ban_id) :
			guild = bot.get_guild(ban_message.server_id)
			if guild is None :
				logging.info(f"Cannot update ban {ban_id} in server {ban_message.server_id}: server not cached")
				continue
			channel = await ConfigData().get_channel(guild, "modchannel")
			if channel is None :
				logging.info(f"Cannot update ban {ban_id} in {guild.name}({guild.id}): no mod channel")
				continue
			queue().add(self._edit_reason(channel, ban_message.message_id, reason), priority=0)
			queued += 1
		ban = BanTransactions().get(ban_id, override=True)
		approval_channel = bot.get_channel(bot.APPROVALCHANNEL)
		if ban is not None and ban.message and approval_channel is not None :
			queue().add(self._edit_reason(approval_channel, ban.message, reason), priority=0)
			queued += 1
		return queued

	# ============================================================
	async def _edit_reason(self, channel, message_id, reason: str) -> bool :
		"""Replaces the reason (the first embed's description) in one delivered ban message."""
		try :
			message = await channel.fetch_message(int(message_id))
		except discord.NotFound :
			logging.info(f"Ban message {message_id} in #{channel.name} no longer exists; nothing to update")
			return False
		except (discord.Forbidden, discord.HTTPException) as e :
			logging.warning(f"Could not read ban message {message_id} in #{channel.name}: {e}")
			return False
		if not message.embeds :
			return False
		embed = message.embeds[0]
		if embed.description == reason :
			return True
		embed.description = reason
		try :
			await message.edit(embed=embed)
		except (discord.Forbidden, discord.HTTPException) as e :
			logging.warning(f"Could not update ban message {message_id} in #{channel.name}: {e}")
			return False
		return True
