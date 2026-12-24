"""Tests for /staff pull_hidden_copies: pulling the delivered copies of bans that were hidden before hiding pulled them.

Until /staff banvisibility gained its revoke option, hiding a ban left its copies in other servers' mod channels.
The cleanup finds every hidden ban with copies still on record (leaving out BanWatch's own staff-channel copy),
previews ban IDs and counts only, and on confirm deletes the copies without the reply note that names the user.
The bans stay hidden and never go back to the review queue.
"""
import logging
import os
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, call, patch

from classes.bans import Bans
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import HIDDEN, PENDING

# modules.Staff reads int(GUILD) at import, and the test env leaves GUILD empty.
with patch.dict(os.environ, {"GUILD" : os.getenv("GUILD") or "0"}) :
	from modules import Staff as staff_module
	from modules.Staff import Staff, hidden_copies_report, pull_copies_of_hidden_bans

ORIGIN, RECIPIENT, OTHER = 1000, 2000, 3000


class HiddenBanCopiesQuery(unittest.TestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		for gid in (ORIGIN, RECIPIENT, OTHER) :
			ServerTransactions().add(gid, "owner", f"server {gid}", 10, "invite")
		self.bans = BanTransactions()
		self.messages = BanMessageTransactions()

	def _ban(self, uid, status, staff_copy=None) :
		ban = self.bans.add(uid, ORIGIN, "reason", "staff", status=status)
		if staff_copy :
			self.bans.update(ban.ban_id, message=staff_copy)
		return ban.ban_id

	def test_only_hidden_bans_and_not_the_staff_copy(self) :
		hidden = self._ban(1, staff_copy=500, status=HIDDEN)
		visible = self._ban(2, status=PENDING)
		self.messages.add_ban_message(hidden, RECIPIENT, 501)
		self.messages.add_ban_message(hidden, OTHER, 502)
		# BanWatch's own approved-channel copy, recorded under the origin server's id.
		self.messages.add_ban_message(hidden, ORIGIN, 500)
		self.messages.add_ban_message(visible, RECIPIENT, 503)
		self.assertEqual(self.messages.hidden_ban_copies(), {hidden : [(RECIPIENT, 501), (OTHER, 502)]})

	def test_a_hidden_ban_with_only_its_staff_copy_is_left_out(self) :
		hidden = self._ban(1, staff_copy=500, status=HIDDEN)
		self.messages.add_ban_message(hidden, ORIGIN, 500)
		self.assertEqual(self.messages.hidden_ban_copies(), {})


class Report(unittest.TestCase) :
	def test_ids_and_counts_only(self) :
		bot = MagicMock()
		bot.get_guild.side_effect = lambda gid : None if gid == OTHER else MagicMock()
		message, content = hidden_copies_report(bot, {11 : [(RECIPIENT, 1), (OTHER, 2)], 12 : [(RECIPIENT, 3)]})
		self.assertIn("**2** hidden ban(s) still have **3** copies on record in 2 other servers", message)
		self.assertIn("1 of those are in servers BanWatch has left", message)
		self.assertIn("up to 2 copies are deleted", message)
		self.assertIn("staff-channel copy is not counted", message)
		self.assertEqual(content, "ban_id\tcopies\tin_servers_left\n11\t2\t1\n12\t1\t0\n")


class Pull(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.revoke = stack.enter_context(patch.object(Bans, "revoke_bans", new=AsyncMock(return_value=2)))
		self.is_hidden = stack.enter_context(patch.object(Bans, "is_hidden", side_effect=lambda ban_id : ban_id != 12))
		self.return_to_queue = stack.enter_context(patch.object(Bans, "return_to_queue", new=AsyncMock()))
		self.bot = MagicMock()

	async def test_pulls_without_a_note_and_skips_bans_made_visible(self) :
		self.assertEqual(await pull_copies_of_hidden_bans(self.bot, [11, 12, 13]), (2, 4, 1))
		self.assertEqual(self.revoke.await_args_list, [call(self.bot, 11, None), call(self.bot, 13, None)])
		self.return_to_queue.assert_not_awaited()


class Command(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		stack = ExitStack()
		self.addCleanup(stack.close)
		self.copies = stack.enter_context(patch.object(staff_module, "BanMessageTransactions")).return_value
		self.copies.hidden_ban_copies.return_value = {11 : [(RECIPIENT, 1)]}
		self.pull = stack.enter_context(patch.object(staff_module, "pull_copies_of_hidden_bans",
		                                             new=AsyncMock(return_value=(1, 1, 0))))
		self.send_message = stack.enter_context(patch.object(staff_module, "send_message", new=AsyncMock()))
		self.view = MagicMock(value=True, wait=AsyncMock())
		stack.enter_context(patch.object(staff_module, "Confirm", return_value=self.view))
		self.cog = Staff(MagicMock())
		self.interaction = MagicMock()
		self.interaction.response.defer = AsyncMock()
		self.interaction.followup.send = AsyncMock()

	async def _run(self) :
		await Staff.pull_hidden_copies.callback(self.cog, self.interaction)

	async def test_confirmed_preview_pulls_the_copies(self) :
		await self._run()
		preview = self.interaction.followup.send.await_args_list[0]
		self.assertEqual(preview.kwargs["file"].filename, "hidden-ban-copies.txt")
		self.pull.assert_awaited_once_with(self.cog.bot, [11])
		self.assertIn("Queued 1 copies of 1 hidden bans", self.send_message.await_args.args[1])

	async def test_cancelled_preview_pulls_nothing(self) :
		self.view.value = False
		await self._run()
		self.pull.assert_not_awaited()

	async def test_nothing_to_pull(self) :
		self.copies.hidden_ban_copies.return_value = {}
		await self._run()
		self.pull.assert_not_awaited()
		self.assertIn("No hidden ban", self.interaction.followup.send.await_args.args[0])


class DeleteWithoutNote(unittest.IsolatedAsyncioTestCase) :
	async def test_no_reason_deletes_without_a_reply(self) :
		message = MagicMock(reply=AsyncMock(), delete=AsyncMock())
		channel = MagicMock(fetch_message=AsyncMock(return_value=message))
		await Bans().delete_message(channel, 1, reason=None)
		message.reply.assert_not_awaited()
		message.delete.assert_awaited_once()


if __name__ == "__main__" :
	unittest.main()
