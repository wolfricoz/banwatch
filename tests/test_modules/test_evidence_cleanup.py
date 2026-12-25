"""Evidence must not outlive its ban, or stay readable for other servers once the ban is no longer shared.

The originals in the evidence channel go when the ban record goes (classes/staffcopies.py), and the copies in the ban's
thread go when the ban stops being shared (evidencereview.clear_unshared).
"""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes import evidencereview, staffcopies
from classes.ban import retention
from classes.ban.BanChecker import BanChecker
from classes.bans import Bans
from classes.tools.toolbox import Toolbox
from database.transactions.ProofTransactions import CONFIDENTIAL, PUBLIC
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from modules.databasetasks import DatabaseTasks
from resources.bans import ban_status
from test_evidence_review import (APPROVED_CHANNEL, BAN_ID, DENIED_CHANNEL, EVIDENCE_CHANNEL, ORIGIN, QUEUE_CHANNEL, ReviewTestCase, STAFF, THREAD, USER)

BOT_ID = 999
NOT_FOUND = discord.NotFound(MagicMock(status=404), "Unknown Message")
UPLOADED = 1300000000000000000


class CleanupTestCase(ReviewTestCase) :
	def setUp(self) :
		super().setUp()
		self.bot.user.id = BOT_ID
		self.bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Channel"))
		self.stack.enter_context(patch.dict(evidencereview._retry_at, clear=True))
		self.history(EVIDENCE_CHANNEL)
		self.history(THREAD)

	def history(self, channel_id, *messages) :
		async def read(**_) :
			for message in messages :
				yield message
		self.channels[channel_id].history = MagicMock(side_effect=read)

	@staticmethod
	def message(message_id, content, author=BOT_ID, files=()) :
		return MagicMock(id=message_id, content=content, author=MagicMock(id=author),
		                 attachments=[MagicMock(id=file) for file in files])

	def refuse(self, channel_id) :
		self.channels[channel_id].get_partial_message.return_value.delete.side_effect = \
			discord.Forbidden(MagicMock(status=403), "Missing Permissions")


class StoredEvidence(CleanupTestCase) :
	"""The original post and files in the evidence channel."""

	async def remove(self, evidence) -> bool :
		return await staffcopies.delete_stored_evidence(self.bot, evidence)

	async def test_a_recorded_original_is_deleted(self) :
		self.assertTrue(await self.remove(self.add()))
		self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [900])

	async def test_every_part_of_long_evidence_is_deleted(self) :
		"""Only the last message of a long text is recorded."""
		text = f"Evidence for {BAN_ID}: \n```{'a' * 1800}{'b' * 1000}```"
		evidence = self.proofs.add(BAN_ID, USER, text, [], submitted_by=1, stored_message_id=900)
		self.history(EVIDENCE_CHANNEL, self.message(899, text[:1800]), self.message(900, text[1800:]),
		             self.message(901, text[:1800]))
		self.assertTrue(await self.remove(self.proofs.get_one(evidence.id)))
		self.assertCountEqual(self.deleted(EVIDENCE_CHANNEL), [899, 900])

	async def test_an_older_original_is_found_by_its_text_and_files(self) :
		link = f"https://cdn.discordapp.com/attachments/{EVIDENCE_CHANNEL}/{UPLOADED}/a.png?ex=1"
		evidence = self.proofs.add(BAN_ID, USER, " ", [link])
		content = f"Evidence for {BAN_ID}: \n``` ```"
		self.history(EVIDENCE_CHANNEL,
		             self.message(UPLOADED + 1, content, files=[UPLOADED - 5]),  # other evidence with the same text
		             self.message(UPLOADED + 2, content, author=STAFF, files=[UPLOADED]),
		             self.message(UPLOADED + 3, content, files=[UPLOADED]))
		self.assertTrue(await self.remove(self.proofs.get_one(evidence.id)))
		self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [UPLOADED + 3])

	async def test_an_original_that_is_not_found_is_reported(self) :
		evidence = self.proofs.add(BAN_ID, USER, "text only", [])
		self.history(EVIDENCE_CHANNEL, self.message(5, f"Evidence for {BAN_ID + 1}: \n```text only```"))
		await staffcopies.delete_copies(self.bot, BAN_ID)
		self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [])
		self.assertIn(f"`{evidence.id}`", self.channels[QUEUE_CHANNEL].send.await_args.args[0])

	async def test_a_refused_delete_is_reported_and_does_not_stop_the_removal(self) :
		self.add()
		self.refuse(EVIDENCE_CHANNEL)
		with patch("classes.bans.Bans.revoke_bans", new=AsyncMock()) :
			await retention.remove_ban(self.bot, BAN_ID, "erasure", notify=False)
		self.assertIsNone(self.bans.get(BAN_ID, override=True))
		self.channels[QUEUE_CHANNEL].send.assert_awaited_once()

	async def test_erasing_a_ban_deletes_its_originals(self) :
		self.add()
		self.add(PUBLIC, stored_message_id=901)
		with patch("classes.bans.Bans.revoke_bans", new=AsyncMock()) :
			await retention.remove_ban(self.bot, BAN_ID, "erasure", notify=False)
		self.assertCountEqual(self.deleted(EVIDENCE_CHANNEL), [900, 901])
		self.channels[QUEUE_CHANNEL].send.assert_not_awaited()

	async def test_a_removed_servers_evidence_goes_with_it(self) :
		self.add()
		cog = DatabaseTasks.__new__(DatabaseTasks)
		cog.bot = self.bot
		server = MagicMock(id=ORIGIN, deleted_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
		with patch("modules.databasetasks.ServerTransactions") as servers :
			servers.return_value.get_deleted.return_value = [server]
			await DatabaseTasks.delete_old_bans.coro(cog)
		self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [900])
		servers.return_value.delete_permanent.assert_called_once_with(server)

	async def test_the_sweep_deletes_the_evidence_of_a_lifted_ban_it_replaces(self) :
		self.add()
		checker = BanChecker.__new__(BanChecker)
		checker.bot, checker.ban, checker.status, checker.reason = self.bot, MagicMock(), None, "reason"
		checker.ban.user.id = USER
		with patch("classes.bans.Bans.add_ban", new=AsyncMock()) :
			await checker.evaluate_ban(MagicMock(id=ORIGIN))
			self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [])  # a ban that still stands keeps its evidence
			self.bans.delete_soft(BAN_ID)
			await checker.evaluate_ban(MagicMock(id=ORIGIN))
		self.assertEqual(self.deleted(EVIDENCE_CHANNEL), [900])


class FailedCleanUp(CleanupTestCase) :
	"""The record goes whatever happens, so staff must hear about everything that stays."""

	def note(self) -> str :
		self.channels[QUEUE_CHANNEL].send.assert_awaited_once()
		return str(self.channels[QUEUE_CHANNEL].send.await_args)

	async def test_a_crash_in_one_step_is_reported_and_the_others_still_run(self) :
		StaffChannelMessageTransactions().add(BAN_ID, DENIED_CHANNEL, 800)
		with patch.object(staffcopies, "delete_stored_evidence", side_effect=RuntimeError("bug")) :
			self.add()
			await staffcopies.delete_copies(self.bot, BAN_ID, THREAD)
		self.assertEqual((self.deleted(APPROVED_CHANNEL), self.deleted(DENIED_CHANNEL)), ([THREAD], [800]))
		self.assertIn("its evidence in the evidence channel", self.note())

	async def test_an_approved_post_that_cannot_be_deleted_is_reported(self) :
		self.refuse(APPROVED_CHANNEL)
		self.thread.delete.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Permissions")
		await staffcopies.delete_copies(self.bot, BAN_ID, THREAD)
		self.assertIn(f"thread <#{THREAD}>", self.note())
		self.assertIn(f"message `{THREAD}` in <#{APPROVED_CHANNEL}>", self.note())

	async def test_a_post_that_is_already_gone_is_not_reported(self) :
		del self.channels[THREAD]
		self.channels[APPROVED_CHANNEL].get_partial_message.return_value.delete.side_effect = NOT_FOUND
		await staffcopies.delete_copies(self.bot, BAN_ID, THREAD)
		self.channels[QUEUE_CHANNEL].send.assert_not_awaited()

	async def test_a_note_that_cannot_be_sent_does_not_raise(self) :
		self.refuse(APPROVED_CHANNEL)
		self.channels[QUEUE_CHANNEL].send.side_effect = RuntimeError("Discord is down")
		await staffcopies.delete_copies(self.bot, BAN_ID, THREAD)


class ApprovedPost(CleanupTestCase) :
	"""A ban has one post in the approved channel, however often it is approved."""

	def setUp(self) :
		super().setUp()
		self.approved = self.channels[APPROVED_CHANNEL]
		self.approved.send.return_value = MagicMock(id=510, create_thread=AsyncMock(return_value=self.thread))
		self.existing = MagicMock(id=THREAD, create_thread=AsyncMock(return_value=self.thread))
		self.approved.get_partial_message.return_value.edit = AsyncMock(return_value=self.existing)
		self.jobs = []
		self.stack.enter_context(patch("classes.bans.queue")).return_value.add.side_effect = \
			lambda job, *_, **__ : self.jobs.append(job)
		self.stack.enter_context(patch("classes.bans.ConfigData")).return_value.get_key.return_value = 1
		self.stack.enter_context(patch("classes.bans.send_message", new=AsyncMock()))
		self.stack.enter_context(patch.object(Bans, "check_previous_bans", new=AsyncMock(return_value=[])))

	async def approve(self, user_id=USER) -> None :
		guild, user = MagicMock(id=ORIGIN), MagicMock(id=user_id)
		await Bans().send_to_ban_channel(self.approved, discord.Embed(title="new"), guild, user, self.bot,
		                                 user_id + ORIGIN)
		while self.jobs :
			await self.jobs.pop(0)

	async def test_approving_again_updates_the_post_and_keeps_its_thread(self) :
		await self.approve()
		self.approved.send.assert_not_awaited()
		self.approved.get_partial_message.assert_called_once_with(THREAD)
		self.assertEqual(self.approved.get_partial_message.return_value.edit.await_args.kwargs["embed"].title, "new")
		self.existing.create_thread.assert_not_awaited()
		self.assertEqual(self.bans.get(BAN_ID).message, THREAD)

	async def test_evidence_taken_out_during_a_dispute_comes_back(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601]])
		self.bans.set_status(BAN_ID, ban_status.DISPUTED)
		await evidencereview.clear_unshared(self.bot)
		self.bans.set_status(BAN_ID, ban_status.APPROVED)
		await self.approve()
		await self.approve()
		self.thread.send.assert_awaited_once()

	async def test_older_evidence_that_is_still_in_the_thread_is_not_posted_twice(self) :
		self.add(PUBLIC, submitted_by=None)
		await self.approve()
		self.thread.send.assert_not_awaited()

	async def test_a_first_approval_gets_a_new_post(self) :
		self.bans.add(USER + 1, ORIGIN, "Spammed", "staff", status=ban_status.APPROVED, approved_by="t")
		await self.approve(USER + 1)
		self.approved.send.assert_awaited_once()
		self.assertEqual(self.bans.get(BAN_ID + 1).message, 510)

	async def test_a_deleted_post_or_thread_is_made_again(self) :
		del self.channels[THREAD]
		await self.approve()
		self.existing.create_thread.assert_awaited_once()
		self.approved.get_partial_message.return_value.edit.side_effect = NOT_FOUND
		await self.approve()
		self.assertEqual(self.bans.get(BAN_ID).message, 510)

	async def test_a_post_that_cannot_be_updated_still_goes_with_the_record(self) :
		self.approved.get_partial_message.return_value.edit.side_effect = \
			discord.Forbidden(MagicMock(status=403), "Missing Permissions")
		await self.approve()
		self.assertEqual(self.bans.get(BAN_ID).message, 510)
		self.approved.get_partial_message.reset_mock()
		await staffcopies.delete_copies(self.bot, BAN_ID, 510)
		self.assertEqual(self.deleted(APPROVED_CHANNEL), [510, THREAD])
		self.thread.delete.assert_awaited_once()


class ForgottenPosts(CleanupTestCase) :
	"""Posts from before a ban kept one post, deleted through /dev toolbox."""

	def post(self, message_id, ban_id, author=BOT_ID) :
		embed = discord.Embed()
		embed.set_footer(text=f"Server Invite: x Server Owner: y ban ID: {ban_id} ")
		return MagicMock(id=message_id, embeds=[embed], author=MagicMock(id=author))

	def setUp(self) :
		super().setUp()
		self.bans.add(USER + 1, ORIGIN, "Spammed", "staff", status=ban_status.APPROVED, approved_by="t")
		self.history(APPROVED_CHANNEL, self.post(400, BAN_ID), self.post(THREAD, BAN_ID), self.post(401, 12345),
		             self.post(402, BAN_ID + 1), self.post(403, 12345, author=STAFF), MagicMock(id=404, embeds=[]))

	async def test_only_posts_no_record_points_to_are_found(self) :
		"""402: that ban has no recorded post, so this may be the right one."""
		self.assertEqual(await staffcopies.find_forgotten_posts(self.bot), [(400, BAN_ID), (401, 12345)])

	async def run_tool(self, confirmed) :
		interaction = MagicMock(client=self.bot, guild_id=1, response=AsyncMock(), followup=AsyncMock())
		with patch("classes.tools.toolbox.Confirm") as confirm :
			confirm.return_value = MagicMock(wait=AsyncMock(), value=confirmed)
			return await Toolbox().run(interaction, "DeleteForgottenPosts")

	async def test_nothing_is_deleted_without_confirmation(self) :
		for answer in (None, False) :
			self.assertEqual(await self.run_tool(answer), "Nothing was deleted.")
		self.assertEqual(self.deleted(APPROVED_CHANNEL), [])

	async def test_confirmed_posts_are_deleted(self) :
		self.assertIn("Deleted 2", await self.run_tool(True))
		self.assertEqual(self.deleted(APPROVED_CHANNEL), [400, 401])

	async def test_a_post_that_became_the_recorded_one_is_kept(self) :
		posts = await staffcopies.find_forgotten_posts(self.bot)
		self.bans.update(BAN_ID, message=400)
		await staffcopies.delete_forgotten_posts(self.bot, posts)
		self.assertEqual(self.deleted(APPROVED_CHANNEL), [401])


class ThreadOfAnUnsharedBan(CleanupTestCase) :
	"""evidencereview.clear_unshared()."""

	def shared_evidence(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601], [THREAD, 602]])
		return evidence

	async def test_a_shared_ban_keeps_its_evidence(self) :
		self.shared_evidence()
		self.add(PUBLIC, submitted_by=None)
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)
		self.assertEqual(self.deleted(THREAD), [])

	async def test_evidence_leaves_the_thread_however_the_ban_stopped_being_shared(self) :
		changes = {status : lambda status=status : self.bans.set_status(BAN_ID, status)
		           for status in (ban_status.HIDDEN, ban_status.DISPUTED, ban_status.PENDING, ban_status.REJECTED)}
		changes["minor"] = lambda : self.bans.update(BAN_ID, minor_status="age")
		changes["bulk"] = lambda : self.bans.hide_bulk([BAN_ID])
		changes["server hidden"] = lambda : ServerTransactions().update(ORIGIN, hidden=True)
		changes["lifted"] = lambda : self.bans.delete_soft(BAN_ID)
		for name, change in changes.items() :
			with self.subTest(change=name) :
				self.bans.set_status(BAN_ID, ban_status.APPROVED)
				evidence = self.shared_evidence()
				self.thread.get_partial_message.reset_mock()
				change()
				self.assertEqual(await evidencereview.clear_unshared(self.bot), 1)
				self.assertEqual(self.deleted(THREAD), [601, 602])
				evidence = self.proofs.get_one(evidence.id)
				self.assertEqual((evidence.status, evidence.get_thread_messages()), (PUBLIC, []))
				self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)

	async def test_older_copies_are_found_in_the_thread(self) :
		self.add(PUBLIC, submitted_by=None)
		self.bans.set_status(BAN_ID, ban_status.HIDDEN)
		self.history(THREAD,
		             self.message(1, "Previous bans for someone:"),
		             self.message(2, f"## __Proof for {BAN_ID}__"),
		             self.message(3, f"**{BAN_ID}**:\n" + "x" * 1790),
		             self.message(4, "the rest of a long text"),
		             self.message(5, "a staff member's note", author=STAFF),
		             self.message(6, f"Ban ID {BAN_ID} has been updated with new evidence:\nproof"))
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 1)
		self.assertEqual(self.deleted(THREAD), [2, 3, 4, 6])
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)

	async def test_a_failed_delete_is_kept_and_tried_again_later(self) :
		evidence = self.shared_evidence()
		self.bans.set_status(BAN_ID, ban_status.HIDDEN)
		self.refuse(THREAD)
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)
		self.assertEqual(self.proofs.get_one(evidence.id).get_thread_messages(), [[THREAD, 601], [THREAD, 602]])
		self.assertIn(BAN_ID, evidencereview._retry_at)
		self.thread.get_partial_message.return_value.delete.side_effect = None
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)  # not again within the hour
		evidencereview._retry_at[BAN_ID] = 0
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 1)

	async def test_an_unreachable_thread_is_not_forgotten(self) :
		evidence = self.shared_evidence()
		self.bans.set_status(BAN_ID, ban_status.HIDDEN)
		del self.channels[THREAD]
		self.bot.fetch_channel.side_effect = discord.HTTPException(MagicMock(status=500), "Server error")
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 0)
		self.assertEqual(len(self.proofs.get_one(evidence.id).get_thread_messages()), 2)

	async def test_marking_it_public_again_puts_it_back(self) :
		evidence = self.shared_evidence()
		self.bans.set_status(BAN_ID, ban_status.HIDDEN)
		await evidencereview.clear_unshared(self.bot)
		self.bans.set_status(BAN_ID, ban_status.APPROVED)
		self.assertTrue(evidencereview.mark(evidence.id, PUBLIC, STAFF, PUBLIC))
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.thread.send.assert_awaited_once()

	async def test_a_copy_left_after_another_mark_is_cleared_too(self) :
		evidence = self.shared_evidence()
		self.proofs.mark(evidence.id, CONFIDENTIAL, STAFF, PUBLIC)
		self.assertEqual(await evidencereview.clear_unshared(self.bot), 1)
