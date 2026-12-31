"""Tests for Banwatch's own staff-channel copies of a ban (compliance/04-dpia.md, action 8).

Deleted with the record: the approved-channel message and thread, plus recorded review-queue and denied posts.
Deleted by age (90 days): Banwatch's own messages in the review queue (except ones still awaiting a decision),
stats and developer channels. The approved and denied channels are not purged by age.
"""
import logging
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, call, patch

import discord

from classes import staffcopies
from database.current import create_bot_database, drop_bot_database
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions

BOT_ID = 999


def button(disabled) :
	item = MagicMock(spec=discord.Button)
	item.disabled = disabled
	return item


def message(author_id=BOT_ID, buttons=()) :
	msg = MagicMock()
	msg.author.id = author_id
	msg.components = [MagicMock(children=list(buttons))] if buttons else []
	return msg


def make_bot() :
	bot = MagicMock()
	bot.user.id = BOT_ID
	bot.BANCHANNEL, bot.STATSCHANNEL, bot.DEV, bot.APPROVALCHANNEL = 1, 2, 3, 4
	return bot


class PendingReviews(unittest.TestCase) :
	def test_active_buttons_mean_waiting_for_a_decision(self) :
		self.assertTrue(staffcopies.has_active_buttons(message(buttons=[button(True), button(False)])))
		self.assertFalse(staffcopies.has_active_buttons(message(buttons=[button(True)])))
		self.assertFalse(staffcopies.has_active_buttons(message()))

	def test_the_age_purge_covers_exactly_the_decided_channels(self) :
		# Review queue keeps pending reviews; approved and denied channels are never purged by age.
		self.assertEqual(staffcopies.purge_targets(make_bot()), [(1, True), (2, False), (3, False)])

	def test_the_audit_channel_is_purged_when_set(self) :
		bot = make_bot()
		bot.AUDIT = 5
		self.assertEqual(staffcopies.purge_targets(bot), [(1, True), (2, False), (3, False), (5, False)])


class PurgeChannel(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.bot = make_bot()
		self.channel = MagicMock()
		self.channel.name = "review"
		self.channel.purge = AsyncMock(return_value=[1, 2])
		self.bot.get_channel.return_value = self.channel
		patcher = patch.object(staffcopies, "StaffChannelMessageTransactions")
		self.rows = patcher.start()
		self.addCleanup(patcher.stop)

	async def test_only_old_bot_messages_are_deleted_and_pending_reviews_kept(self) :
		self.assertEqual(await staffcopies.purge_channel(self.bot, 1, keep_pending=True), 2)
		kwargs = self.channel.purge.await_args.kwargs
		cutoff = datetime.now(tz=timezone.utc) - timedelta(days=90)
		self.assertAlmostEqual(kwargs["before"].timestamp(), cutoff.timestamp(), delta=60)
		self.assertTrue(kwargs["oldest_first"])
		self.assertEqual(kwargs["limit"], staffcopies.PURGE_BATCH)
		check = kwargs["check"]
		self.assertTrue(check(message()))                                   # handled bot message
		self.assertFalse(check(message(author_id=1234)))                    # staff chat stays
		self.assertFalse(check(message(buttons=[button(False)])))           # still waiting for a decision
		self.rows.return_value.delete_older_than.assert_called_once()

	async def test_without_keep_pending_every_old_bot_message_goes(self) :
		await staffcopies.purge_channel(self.bot, 2, keep_pending=False)
		check = self.channel.purge.await_args.kwargs["check"]
		self.assertTrue(check(message(buttons=[button(False)])))

	async def test_a_missing_channel_is_skipped(self) :
		self.bot.get_channel.return_value = None
		self.bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Channel"))
		self.assertEqual(await staffcopies.purge_channel(self.bot, 1, keep_pending=True), 0)


class DeleteCopies(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.bot = make_bot()
		self.thread = MagicMock(spec=discord.Thread)
		self.thread.delete = AsyncMock()
		self.approved = MagicMock()
		self.review = MagicMock()
		channels = {50 : self.thread, 4 : self.approved, 1 : self.review}
		self.bot.get_channel.side_effect = lambda cid : channels.get(cid)
		for channel in (self.approved, self.review) :
			channel.get_partial_message.return_value.delete = AsyncMock()
		patcher = patch.object(staffcopies, "StaffChannelMessageTransactions")
		self.rows = patcher.start()
		self.addCleanup(patcher.stop)
		self.rows.return_value.get_by_ban_id.return_value = [MagicMock(channel_id=1, message_id=77)]
		# The evidence originals are covered in test_evidence_cleanup.py.
		proofs = patch.object(staffcopies, "ProofTransactions")
		proofs.start().return_value.get.return_value = []
		self.addCleanup(proofs.stop)

	async def test_approved_message_thread_and_tracked_posts_are_deleted(self) :
		self.assertEqual(await staffcopies.delete_copies(self.bot, 7, approved_message_id=50), 3)
		self.thread.delete.assert_awaited_once()
		self.approved.get_partial_message.assert_called_once_with(50)
		self.review.get_partial_message.assert_called_once_with(77)
		self.rows.return_value.delete_by_ban_id.assert_called_once_with(7)

	async def test_without_an_approved_message_only_tracked_posts_go(self) :
		self.assertEqual(await staffcopies.delete_copies(self.bot, 7), 1)
		self.thread.delete.assert_not_awaited()


class Tracking(unittest.IsolatedAsyncioTestCase) :
	async def test_send_tracked_records_and_returns_the_message(self) :
		sent = MagicMock(id=5)
		sent.channel.id = 1
		with patch.object(staffcopies, "StaffChannelMessageTransactions") as rows :
			self.assertIs(await staffcopies.send_tracked(7, AsyncMock(return_value=sent)()), sent)
		rows.return_value.add.assert_called_once_with(7, 1, 5)

	async def test_a_failed_send_records_nothing(self) :
		with patch.object(staffcopies, "StaffChannelMessageTransactions") as rows :
			await staffcopies.track(7, None)
		rows.return_value.add.assert_not_called()

	async def test_a_tracking_error_never_breaks_the_post(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		with patch.object(staffcopies, "StaffChannelMessageTransactions") as rows :
			rows.return_value.add.side_effect = RuntimeError("db down")
			await staffcopies.track(7, MagicMock(id=5))


class StaffChannelMessagesTable(unittest.TestCase) :
	def setUp(self) :
		create_bot_database()
		self.rows = StaffChannelMessageTransactions()

	def tearDown(self) :
		drop_bot_database()

	def test_add_get_and_delete_by_ban(self) :
		self.rows.add(7, 1, 100)
		self.rows.add(7, 2, 101)
		self.rows.add(7, 2, 101)  # the same message twice is recorded once
		self.rows.add(8, 1, 102)
		self.assertEqual(sorted(r.message_id for r in self.rows.get_by_ban_id(7)), [100, 101])
		self.assertEqual(self.rows.delete_by_ban_id(7), 2)
		self.assertEqual([r.message_id for r in self.rows.get_by_ban_id(8)], [102])

	def test_delete_older_than_only_touches_one_channel(self) :
		self.rows.add(7, 1, 100)
		self.rows.add(7, 2, 101)
		future = datetime.now(tz=timezone.utc) + timedelta(days=1)
		self.assertEqual(self.rows.delete_older_than(1, future), 1)
		self.assertEqual([r.channel_id for r in self.rows.get_by_ban_id(7)], [2])


class HardDeleteHook(unittest.IsolatedAsyncioTestCase) :
	async def test_copies_are_deleted_before_the_row(self) :
		from modules.databasetasks import DatabaseTasks
		old = datetime.now(tz=timezone.utc) - timedelta(days=40)
		ban = MagicMock(ban_id=7, message=50, deleted_at=old)
		order = MagicMock()
		with patch("modules.databasetasks.BanTransactions") as bans, \
				patch("modules.databasetasks.ServerTransactions") as servers, \
				patch("modules.databasetasks.staffcopies.delete_copies", new=AsyncMock()) as delete_copies, \
				patch("modules.databasetasks.asyncio.sleep", new=AsyncMock()) :
			bans.return_value.get_deleted_bans.return_value = [ban]
			servers.return_value.get_deleted.return_value = []
			order.attach_mock(delete_copies, "delete_copies")
			order.attach_mock(bans.return_value.delete_permanent, "delete_permanent")
			cog = DatabaseTasks.__new__(DatabaseTasks)
			cog.bot = MagicMock()
			await DatabaseTasks.delete_old_bans.coro(cog)
		self.assertEqual([c[0] for c in order.mock_calls], ["delete_copies", "delete_permanent"])
		delete_copies.assert_awaited_once_with(cog.bot, 7, 50)


if __name__ == "__main__" :
	unittest.main()
