"""Tests for /staff banvisibility's revoke option, Bans.hide_and_revoke and the hidden-ban broadcast guard.

Hiding a ban stops it being shared, but the copies already posted in other servers' mod channels stay until
they are pulled. /staff revokeban pulls them by returning the ban to pending and un-hidden in the review queue,
where one Approve click would share it again. banvisibility with hide and revoke must instead hide first, then
pull the copies, keeping approved and verified and never touching the queue. Separately, a hidden ban must not
be sent to other servers by any approval path (check_guilds) or by the bulk approval (approve_ban).
"""
import logging
import os
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, call, patch

from classes.bans import Bans
from resources.bans.ban_status import CONCEALED, DISPUTED, HIDDEN, PENDING, VERIFIED

# modules.Staff reads int(GUILD) at import, and the test env leaves GUILD empty.
with patch.dict(os.environ, {"GUILD" : os.getenv("GUILD") or "0"}) :
	from modules import Staff as staff_module
	from modules.Staff import Staff, WITHDRAW_REASON, chunk_lines, parse_ban_ids, set_ban_visibility


class ParseBanIds(unittest.TestCase) :
	def test_splits_strips_and_drops_blanks_and_repeats(self) :
		self.assertEqual(parse_ban_ids(" 12, 34,,12 ,56 "), ["12", "34", "56"])

	def test_empty_input_gives_nothing(self) :
		self.assertEqual(parse_ban_ids(" , "), [])


class ChunkLines(unittest.TestCase) :
	def test_short_lines_share_one_message(self) :
		self.assertEqual(chunk_lines(["a", "b"]), ["a\nb"])

	def test_long_output_is_split_under_the_limit(self) :
		chunks = chunk_lines(["x" * 600] * 5, limit=2000)
		self.assertEqual(len(chunks), 2)
		self.assertTrue(all(len(c) <= 2000 for c in chunks))


class SetBanVisibility(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.transactions = stack.enter_context(patch.object(staff_module, "BanTransactions")).return_value
		self.bans = stack.enter_context(patch.object(staff_module, "Bans")).return_value
		self.bans.hide_and_revoke = AsyncMock(return_value=3)
		self.transactions.get.return_value = MagicMock(ban_id=12)
		self.bot = MagicMock()

	async def test_hide_and_revoke_pulls_the_copies(self) :
		line = await set_ban_visibility(self.bot, "12", True, True, WITHDRAW_REASON)
		self.bans.hide_and_revoke.assert_awaited_once_with(self.bot, 12, WITHDRAW_REASON, None)
		self.transactions.set_status.assert_not_called()
		self.assertEqual(line, "`12`: hidden, 3 shared copies queued for deletion")

	async def test_one_copy_is_singular(self) :
		self.bans.hide_and_revoke.return_value = 1
		self.assertIn("1 shared copy queued", await set_ban_visibility(self.bot, "12", True, True, None))

	async def test_hide_alone_only_sets_the_flag(self) :
		line = await set_ban_visibility(self.bot, "12", True, False, None, "mod (1)")
		self.transactions.set_status.assert_called_once_with(12, HIDDEN, "mod (1)", "hidden_by_staff")
		self.bans.hide_and_revoke.assert_not_awaited()
		self.assertEqual(line, "`12`: hidden")

	async def test_show_restores_the_status_and_says_which(self) :
		for status, text in ((VERIFIED, "`12`: verified, visible to other servers"),
		                     (PENDING, "`12`: pending, waiting for staff review, so not visible yet")) :
			with self.subTest(status=status) :
				self.transactions.unhide.return_value = MagicMock(status=status)
				self.assertEqual(await set_ban_visibility(self.bot, "12", False, False, None, "mod (1)"), text)
				self.transactions.unhide.assert_called_with(12, "mod (1)")

	async def test_a_lifted_ban_is_left_alone(self) :
		self.transactions.unhide.return_value = self.transactions.set_status.return_value = None
		for hide in (True, False) :
			self.assertIn("nothing changed", await set_ban_visibility(self.bot, "12", hide, False, None))

	async def test_unknown_ban_is_reported_and_left_alone(self) :
		self.transactions.get.return_value = None
		self.assertEqual(await set_ban_visibility(self.bot, "12", True, True, None), "`12`: not found")
		self.transactions.set_status.assert_not_called()
		self.bans.hide_and_revoke.assert_not_awaited()

	async def test_text_is_not_a_ban_id(self) :
		self.assertEqual(await set_ban_visibility(self.bot, "abc", True, True, None), "`abc`: not a valid ban ID")
		self.transactions.get.assert_not_called()


class BanVisibilityCommand(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.send_response = stack.enter_context(patch.object(staff_module, "send_response", new=AsyncMock()))
		self.set_visibility = stack.enter_context(patch.object(
			staff_module, "set_ban_visibility", new=AsyncMock(side_effect=lambda bot, raw, *a : f"`{raw}`: done")))
		self.cog = Staff(MagicMock())
		self.decided = stack.enter_context(patch.object(staff_module.banreports, "decided", new=AsyncMock()))
		self.interaction = MagicMock()
		self.interaction.user.id, self.interaction.user.name = 7, "staffer"
		self.interaction.response.defer = AsyncMock()
		self.interaction.followup.send = AsyncMock()

	async def _run(self, ban_id, hide, revoke=False, reason=WITHDRAW_REASON) :
		await Staff.banvisibility.callback(self.cog, self.interaction, ban_id, hide, revoke, reason)

	async def test_revoke_without_hide_is_refused(self) :
		await self._run("12", False, revoke=True)
		self.set_visibility.assert_not_awaited()
		self.assertIn("only works with `hide: True`", self.send_response.await_args.args[1])

	async def test_each_id_is_handled_and_reported(self) :
		await self._run("12, 34", True, revoke=True)
		self.assertEqual(self.set_visibility.await_args_list, [
			call(self.cog.bot, "12", True, True, WITHDRAW_REASON, "staffer (7)"),
			call(self.cog.bot, "34", True, True, WITHDRAW_REASON, "staffer (7)")])
		self.interaction.response.defer.assert_awaited_once()
		sent = self.interaction.followup.send.await_args.args[0]
		self.assertIn("`12`: done\n`34`: done", sent)
		self.assertIn("pulling shared copies", sent)

	async def test_no_ids_changes_nothing(self) :
		await self._run(" , ", True)
		self.set_visibility.assert_not_awaited()
		self.interaction.response.defer.assert_not_awaited()


class HideAndRevoke(unittest.IsolatedAsyncioTestCase) :
	BAN_ID = 1234

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.transactions = stack.enter_context(patch("classes.bans.BanTransactions")).return_value
		self.revoke = stack.enter_context(patch.object(Bans, "revoke_bans", new=AsyncMock(return_value=2)))
		self.return_to_queue = stack.enter_context(patch.object(Bans, "return_to_queue", new=AsyncMock()))
		self.bot = MagicMock()

	async def test_hides_first_then_pulls_without_requeueing(self) :
		order = MagicMock()
		order.attach_mock(self.transactions.set_status, "set_status")
		order.attach_mock(self.revoke, "revoke")
		self.assertEqual(await Bans().hide_and_revoke(self.bot, self.BAN_ID, "why"), 2)
		# Only the calls themselves: the truth test on set_status()'s result is recorded too.
		calls = [c for c in order.mock_calls if c[0] in ("set_status", "revoke")]
		self.assertEqual(calls, [call.set_status(self.BAN_ID, HIDDEN, None, "hidden_by_staff"),
		                         call.revoke(self.bot, self.BAN_ID, "why")])
		# staff stays False: no trip back to the review queue.
		self.return_to_queue.assert_not_awaited()

	async def test_missing_ban_pulls_nothing(self) :
		self.transactions.set_status.return_value = None
		self.assertIsNone(await Bans().hide_and_revoke(self.bot, self.BAN_ID, "why"))
		self.revoke.assert_not_awaited()


class RevokeCount(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.bm = stack.enter_context(patch("classes.bans.BanMessageTransactions")).return_value
		self.transactions = stack.enter_context(patch("classes.bans.BanTransactions")).return_value
		config = stack.enter_context(patch("classes.bans.ConfigData"))
		config.return_value.get_channel = AsyncMock(return_value=MagicMock())
		self.queue = stack.enter_context(patch("classes.bans.queue")).return_value
		self.delete = stack.enter_context(patch.object(Bans, "delete_message", new=MagicMock()))
		self.transactions.get.return_value = MagicMock(message=None)
		self.bot = MagicMock()
		# Server 3 is not cached (the bot left it): nothing to delete there.
		self.bot.get_guild.side_effect = lambda gid : None if gid == 3 else MagicMock(id=gid)
		self.bm.get_by_ban_id.return_value = [MagicMock(message_id=i, server_id=i) for i in (1, 2, 3)]

	async def test_counts_only_copies_queued_for_deletion(self) :
		self.assertEqual(await Bans().revoke_bans(self.bot, 99, "why"), 2)

	async def test_the_staff_channel_copy_is_not_deleted_from_a_mod_channel(self) :
		# send_to_ban_channel records the approved-channel copy under the origin server's id; looking for it
		# in that server's mod channel only ever found nothing.
		self.transactions.get.return_value = MagicMock(message=2)
		self.assertEqual(await Bans().revoke_bans(self.bot, 99, "why"), 1)
		self.assertEqual([c.args[1] for c in self.delete.call_args_list], [1])
		# Its stale row still goes, with the delivered copy's.
		self.assertEqual(sorted(c.args[0] for c in self.bm.delete_bm.call_args_list), [1, 2])

	async def test_no_reason_means_no_reply_note(self) :
		await Bans().revoke_bans(self.bot, 99, None)
		self.assertTrue(all(c.kwargs["reason"] is None for c in self.delete.call_args_list))


class HiddenBansAreNotShared(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch("classes.bans.queue"))
		stack.enter_context(patch("classes.bans.inform_user", new=MagicMock()))
		stack.enter_context(patch("classes.bans.ConfigData"))
		stack.enter_context(patch.object(Bans, "send_to_ban_channel", new=MagicMock()))
		self.inform_server = stack.enter_context(patch.object(Bans, "inform_server", new=MagicMock()))
		self.set_status = stack.enter_context(patch("classes.bans.BanTransactions")).return_value.set_status
		self.status = stack.enter_context(patch.object(Bans, "status_of", return_value=HIDDEN))
		self.user = MagicMock()
		self.bot = MagicMock(guilds=[MagicMock(id=2, members=[self.user])])

	async def _broadcast(self, **kwargs) :
		await Bans().check_guilds(None, self.bot, MagicMock(id=1), self.user, MagicMock(), 99, approved_by="mod (1)", **kwargs)

	async def test_a_concealed_ban_is_not_shared_and_keeps_its_status(self) :
		for status in sorted(CONCEALED) :
			with self.subTest(status=status) :
				self.status.return_value = status
				await self._broadcast()
				self.inform_server.assert_not_called()
				self.set_status.assert_not_called()

	async def test_only_the_staff_decision_shares_a_disputed_ban(self) :
		self.status.return_value = DISPUTED
		await self._broadcast(decided=True)
		self.inform_server.assert_called()
		self.set_status.assert_called_once_with(99, "approved", "mod (1)", "decided")

	async def test_a_staff_decision_does_not_share_a_hidden_ban(self) :
		await self._broadcast(decided=True)
		self.inform_server.assert_not_called()

	async def test_visible_ban_is_still_sent(self) :
		self.status.return_value = PENDING
		await self._broadcast()
		self.inform_server.assert_called()

	async def test_bulk_approval_skips_a_hidden_ban(self) :
		check_guilds = AsyncMock()
		with patch.object(Bans, "check_guilds", new=check_guilds) :
			self.assertFalse(await Bans().approve_ban(self.bot, MagicMock(ban_id=5, status=HIDDEN, reason="scammer")))
		check_guilds.assert_not_awaited()


class IsHidden(unittest.TestCase) :
	def test_reads_the_stored_status(self) :
		with patch("classes.bans.BanTransactions") as transactions :
			get = transactions.return_value.get
			get.return_value = MagicMock(status=HIDDEN)
			self.assertTrue(Bans.is_hidden(5))
			get.return_value = MagicMock(status=PENDING)
			self.assertFalse(Bans.is_hidden(5))
			get.return_value = None
			self.assertFalse(Bans.is_hidden(5))
			self.assertFalse(Bans.is_hidden("not a number"))


if __name__ == "__main__" :
	unittest.main()
