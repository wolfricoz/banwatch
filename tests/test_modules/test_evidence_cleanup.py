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
from database.transactions.ProofTransactions import CONFIDENTIAL, PUBLIC
from database.transactions.ServerTransactions import ServerTransactions
from modules.databasetasks import DatabaseTasks
from resources.bans import ban_status
from test_evidence_review import (BAN_ID, EVIDENCE_CHANNEL, ORIGIN, QUEUE_CHANNEL, ReviewTestCase, STAFF, THREAD, USER)

BOT_ID = 999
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
