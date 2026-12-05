"""Tests for updating delivered ban messages when a reason changes (compliance/04-dpia.md, action 7).

A redacted or staff-edited reason is put into every copy already delivered: other servers' mod channels
(ban_messages) and Banwatch's approval channel. The message is edited, not deleted, so the warning stays.
Bans redacted before this existed are caught up once.
"""
import logging
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.ban import redaction
from classes.bans import Bans
from resources.bans.BanCheckVariables import REDACTED_REASON


def message_with(description) :
	message = MagicMock()
	message.embeds = [discord.Embed(title="user was banned", description=description)]
	message.edit = AsyncMock()
	return message


class EditReason(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.channel = MagicMock()
		self.channel.name = "mod"

	async def test_the_embed_text_is_replaced_and_the_message_kept(self) :
		message = message_with("groomed a member")
		self.channel.fetch_message = AsyncMock(return_value=message)
		self.assertTrue(await Bans()._edit_reason(self.channel, 123, REDACTED_REASON))
		embed = message.edit.await_args.kwargs["embed"]
		self.assertEqual(embed.description, REDACTED_REASON)
		self.assertEqual(embed.title, "user was banned")

	async def test_an_already_updated_message_is_not_edited_again(self) :
		message = message_with(REDACTED_REASON)
		self.channel.fetch_message = AsyncMock(return_value=message)
		self.assertTrue(await Bans()._edit_reason(self.channel, 123, REDACTED_REASON))
		message.edit.assert_not_awaited()

	async def test_a_deleted_message_is_skipped(self) :
		self.channel.fetch_message = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Message"))
		self.assertFalse(await Bans()._edit_reason(self.channel, 123, REDACTED_REASON))


class UpdateDeliveredReason(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.patches = {
			"queue"        : patch("classes.bans.queue"),
			"ban_messages" : patch("classes.bans.BanMessageTransactions"),
			"bans"         : patch("classes.bans.BanTransactions"),
			"config"       : patch("classes.bans.ConfigData"),
			"edit"         : patch.object(Bans, "_edit_reason", new=MagicMock()),
		}
		self.mocks = {name : p.start() for name, p in self.patches.items()}
		for p in self.patches.values() :
			self.addCleanup(p.stop)
		self.mocks["ban_messages"].return_value.get_by_ban_id.return_value = [
			MagicMock(server_id=1, message_id=11), MagicMock(server_id=2, message_id=22), MagicMock(server_id=3, message_id=33)]
		self.mod_channel = MagicMock()
		self.mocks["config"].return_value.get_channel = AsyncMock(side_effect=[self.mod_channel, None])
		self.mocks["bans"].return_value.get.return_value = MagicMock(message=99)
		self.approval = MagicMock()
		self.bot = MagicMock()
		self.bot.get_guild.side_effect = lambda gid : None if gid == 3 else MagicMock(id=gid)
		self.bot.get_channel.return_value = self.approval

	async def test_server_copies_and_the_approval_copy_are_queued(self) :
		queued = await Bans().update_delivered_reason(self.bot, 7, REDACTED_REASON)
		# Server 1: queued. Server 2: no mod channel. Server 3: not cached. Plus the approval channel copy.
		self.assertEqual(queued, 2)
		calls = [c.args for c in self.mocks["edit"].call_args_list]
		self.assertIn((self.mod_channel, 11, REDACTED_REASON), calls)
		self.assertIn((self.approval, 99, REDACTED_REASON), calls)

	async def test_a_staff_edit_with_the_bot_updates_delivered_copies(self) :
		with patch.object(Bans, "update_delivered_reason", new=AsyncMock()) as update :
			await Bans().change_ban_reason(7, "Raided the server", "staffer", bot=self.bot)
		update.assert_awaited_once_with(self.bot, 7, "Raided the server")

	async def test_a_staff_edit_without_the_bot_only_changes_the_record(self) :
		with patch.object(Bans, "update_delivered_reason", new=AsyncMock()) as update :
			await Bans().change_ban_reason(7, "Raided the server", "staffer")
		update.assert_not_awaited()


class Backfill(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		marker = patch.object(redaction, "BACKFILL_MARKER", os.path.join(folder.name, "settings", "done"))
		marker.start()
		self.addCleanup(marker.stop)
		update = patch.object(redaction, "update_delivered", new=AsyncMock(return_value=4))
		self.update = update.start()
		self.addCleanup(update.stop)

	async def test_earlier_redactions_are_caught_up_once(self) :
		rows = [(1, REDACTED_REASON), (2, "raided"), (3, REDACTED_REASON)]
		self.assertEqual(await redaction.backfill_delivered(MagicMock(), rows), 2)
		self.update.assert_awaited_once()
		self.assertEqual(self.update.await_args.args[1], [1, 3])
		self.assertTrue(os.path.exists(redaction.BACKFILL_MARKER))
		# The second run finds the marker and does nothing.
		self.assertEqual(await redaction.backfill_delivered(MagicMock(), rows), 0)
		self.update.assert_awaited_once()


if __name__ == "__main__" :
	unittest.main()
