"""Tests for "Broadcast with standard reason" on the review prompt (compliance/04-dpia.md, action 11).

The moderator picks a catalogue reason (no "Custom"); that text replaces the Discord ban's own reason in the
shared Banwatch record and still goes through the full ban check. "[Evidence required]" reasons ask for
evidence first. The server's own Discord ban keeps its original wording.
"""
import logging
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.ban.BanChecker import BanCheckerStatus
from view.buttons.banoptionbuttons import BanOptionButtons
from view.multiselect.selectreason import SelectReason

CATALOGUE_TEXT = "Member repeatedly sent rapid messages, emojis, images, or unnecessary pings/mentions."


class FakeUser :
	id = 2222
	name = "target"
	bot = False
	mention = "<@2222>"

	def __str__(self) :
		return self.name


class Catalogue(unittest.IsolatedAsyncioTestCase) :
	async def test_custom_can_be_left_out(self) :
		with_custom = [r["ban_reason"] for r in SelectReason().all_reasons]
		without = [r["ban_reason"] for r in SelectReason(include_custom=False).all_reasons]
		self.assertIn("custom", with_custom)
		self.assertNotIn("custom", without)
		self.assertEqual(len(without), len(with_custom) - 1)

	async def test_evidence_required_reasons_are_recognised(self) :
		view = SelectReason(include_custom=False)
		marked = [r for r in view.all_reasons if r.get("description", "").startswith("[Evidence required]")]
		self.assertTrue(marked, "the catalogue has evidence-required reasons")
		view.reason = marked[0]["reason"]
		self.assertTrue(view.requires_evidence())
		view.reason = next(r["reason"] for r in view.all_reasons if r not in marked)
		self.assertFalse(view.requires_evidence())


class ShareStandard(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		p = lambda target, **kw : self.stack.enter_context(patch(f"view.buttons.banoptionbuttons.{target}", **kw))
		self.queue = p("queue")
		self.send_response = p("send_response", new=AsyncMock())
		self.ask_for_message = p("ask_for_message", new=AsyncMock(return_value="evidence"))
		self.SelectReason = p("SelectReason")
		self.picker = self.SelectReason.return_value
		self.picker.wait = AsyncMock(return_value=False)
		self.picker.interaction = MagicMock()
		self.picker.interaction.response.defer = AsyncMock()
		self.picker.get_reason = MagicMock(return_value=CATALOGUE_TEXT)
		self.picker.requires_evidence = MagicMock(return_value=False)

		self.view = BanOptionButtons.__new__(BanOptionButtons)
		self.view.wait_id = 1
		guild = MagicMock(id=999)
		self.view.get_data = AsyncMock(return_value=(guild, FakeUser(), discord.BanEntry(reason="own words", user=FakeUser())))
		self.view.disable_buttons = AsyncMock()
		self.view.process = MagicMock()
		self.interaction = MagicMock()

	async def _press(self) :
		await BanOptionButtons.share_standard(self.view, self.interaction, MagicMock())

	async def test_the_picked_reason_is_shared_without_custom(self) :
		await self._press()
		self.assertEqual(self.SelectReason.call_args.kwargs["include_custom"], False)
		self.assertEqual(self.SelectReason.call_args.kwargs["guild_id"], 999)
		self.picker.interaction.response.defer.assert_awaited_once()
		self.ask_for_message.assert_not_awaited()
		self.view.process.assert_called_once_with(self.interaction, None, reason_override=CATALOGUE_TEXT)

	async def test_evidence_required_asks_for_evidence_first(self) :
		self.picker.requires_evidence.return_value = True
		await self._press()
		self.ask_for_message.assert_awaited_once()
		self.view.process.assert_called_once_with(self.interaction, "evidence", reason_override=CATALOGUE_TEXT)

	async def test_cancelled_evidence_shares_nothing(self) :
		self.picker.requires_evidence.return_value = True
		self.ask_for_message.return_value = False
		await self._press()
		self.view.process.assert_not_called()
		self.view.disable_buttons.assert_not_awaited()

	async def test_no_pick_shares_nothing(self) :
		self.picker.wait.return_value = True  # timed out
		await self._press()
		self.view.process.assert_not_called()


class ReasonOverride(unittest.IsolatedAsyncioTestCase) :
	"""process(reason_override=...) checks and stores the catalogue text, not the ban's own reason."""

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		p = lambda target, **kw : self.stack.enter_context(patch(f"view.buttons.banoptionbuttons.{target}", **kw))
		self.Bans = p("Bans")
		p("queue")
		self.BanChecker = p("BanChecker")
		p("ServerTransactions")
		p("BanTransactions")
		p("send_response", new=AsyncMock())
		p("inform_user", new=MagicMock())
		p("staffcopies.delete_lifted_copies", new=AsyncMock())
		checker = self.BanChecker.return_value
		checker.run = AsyncMock()
		checker.get_status = MagicMock(return_value=BanCheckerStatus.PROMPT)
		checker.get_reason = MagicMock(return_value="")
		self.view = BanOptionButtons.__new__(BanOptionButtons)
		self.view.get_staff_member = AsyncMock(return_value=MagicMock())
		self.view.get_data = AsyncMock(return_value=(MagicMock(id=999), FakeUser(),
		                                             discord.BanEntry(reason="he is a creep", user=FakeUser())))
		self.view.status = MagicMock()
		self.view.provide_proof = MagicMock()

	async def test_the_catalogue_text_is_checked_and_stored(self) :
		await self.view.process(MagicMock(), reason_override=CATALOGUE_TEXT)
		checked_ban = self.BanChecker.call_args.args[1]
		self.assertEqual(checked_ban.reason, CATALOGUE_TEXT)
		self.assertEqual(self.Bans.return_value.add_ban.call_args.args[2], CATALOGUE_TEXT)


if __name__ == "__main__" :
	unittest.main()
