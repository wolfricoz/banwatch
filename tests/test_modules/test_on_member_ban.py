"""Unit tests for the LIVE ban entry point, listeners/on_member_ban.py.

on_member_ban is a thin orchestrator that delegates all vetting to BanChecker, but it owns
real gating of its own: ignoring the bot/self, deduping, the missing-mod-channel path, the
hidden-server short-circuit, HIDE -> auto-hide vs. everything-else -> review buttons, and the
premium auto-cross-ban. These tests mock BanChecker and the DB/config services so the handler's
control flow is exercised without a live Discord connection.
"""
import logging
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

from classes.ban.BanChecker import BanCheckerStatus
from listeners.on_member_ban import BanEvents

HIDE = BanCheckerStatus.HIDE
PROMPT = BanCheckerStatus.PROMPT


class FakeUser :
	def __init__(self, uid=2222, is_bot=False, name="target") :
		self.id = uid
		self.bot = is_bot
		self.name = name

	# ============================================================
	def __str__(self) :
		return self.name


class FakeBan :
	def __init__(self, reason="a normal ban reason", user=None) :
		self.reason = reason
		self.user = user if user is not None else FakeUser()


class OnMemberBan(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		# The handler logs warnings on the ignore/no-channel paths; keep test output clean.
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)

		self.stack = ExitStack()
		p = lambda target : self.stack.enter_context(patch(f"listeners.on_member_ban.{target}"))
		self.BanTransactions = p("BanTransactions")
		# A live ban clears any suppression for that ban (DPIA action 12); no database in these tests.
		self.SuppressionTransactions = p("SuppressionTransactions")
		self.ConfigData = p("ConfigData")
		self.ServerTransactions = p("ServerTransactions")
		self.Bans = p("Bans")
		self.AccessControl = p("AccessControl")
		self.BanChecker = p("BanChecker")
		self.queue = p("queue")
		# Resolving the mod channel now goes through classes/ban/ban_channel.py (it also checks
		# that we can actually post there), so patch that rather than bot.get_channel.
		self.resolve_ban_channel = self.stack.enter_context(
			patch("listeners.on_member_ban.resolve_ban_channel", new=AsyncMock()))
		# share_ban is an async function, so patch() would auto-create an AsyncMock whose un-awaited
		# coroutine (queue().add(share_ban(...))) triggers warnings. Use a plain mock.
		self.share_ban = self.stack.enter_context(
			patch("listeners.on_member_ban.server_group.share_ban", new=MagicMock()))

		# Sensible defaults: no existing ban row, mod channel set, server not hidden, no premium.
		self.BanTransactions.return_value.get.return_value = None
		self.ConfigData.return_value.get_key_or_none.return_value = "modchannel-id"
		self.ConfigData.return_value.get_key.return_value = False
		self.ServerTransactions.return_value.is_hidden.return_value = False
		self.Bans.return_value.add_ban = AsyncMock()

		# BanChecker instance stub: async run/evaluate/prompt, sync status accessor.
		self.checker = self.BanChecker.return_value
		self.checker.short_run = AsyncMock()
		self.checker.evaluate_ban = AsyncMock()
		self.checker.send_review_prompt = AsyncMock()
		self.checker.get_status = MagicMock(return_value=PROMPT)
		# Class-level helper used by the hidden-server path; None = the reason passes the rules.
		self.BanChecker.auto_hide_verdict = AsyncMock(return_value=None)

		# bot / guild / user doubles.
		self.bot = MagicMock()
		self.bot.user = object()
		self.mod_channel = MagicMock()
		self.bot.get_channel = MagicMock(return_value=self.mod_channel)
		self.resolve_ban_channel.return_value = self.mod_channel

		self.guild = MagicMock()
		self.guild.id = 999
		self.guild.name = "Guild"
		self.guild.owner = MagicMock()
		self.guild.owner.id = 4242
		self.guild.owner.name = "Owner"
		self.guild.fetch_ban = AsyncMock(return_value=FakeBan())

		self.user = FakeUser()

		# Construct the cog without __init__ (which registers discord views).
		self.cog = BanEvents.__new__(BanEvents)
		self.cog.bot = self.bot

	# ============================================================
	def tearDown(self) :
		self.stack.close()

	# ============================================================
	async def test_ignores_the_bot_itself(self) :
		self.bot.user = self.user  # user == bot.user
		await self.cog.on_member_ban(self.guild, self.user)
		self.BanChecker.assert_not_called()
		self.Bans.return_value.add_ban.assert_not_awaited()

	# ============================================================
	async def test_a_repeat_ban_deletes_the_old_records_copies_before_the_record(self) :
		self.BanTransactions.return_value.get.return_value = MagicMock(ban_id=7, message=50, deleted_at=None)
		order = MagicMock()
		order.attach_mock(self.BanTransactions.return_value.delete_permanent, "record")
		for failure in (None, RuntimeError("Discord is down")) :
			with self.subTest(failure=failure), \
					patch("listeners.on_member_ban.staffcopies.delete_copies", new=AsyncMock(side_effect=failure)) as copies :
				order.reset_mock()
				order.attach_mock(copies, "copies")
				await self.cog.on_member_ban(self.guild, self.user)
				copies.assert_awaited_once_with(self.bot, 7, 50)
				self.assertEqual([c[0] for c in order.mock_calls], ["copies", "record"])

	# ============================================================
	async def test_ignores_bot_users(self) :
		bot_user = FakeUser(is_bot=True)
		await self.cog.on_member_ban(self.guild, bot_user)
		self.BanChecker.assert_not_called()
		self.Bans.return_value.add_ban.assert_not_awaited()

	# ============================================================
	async def test_missing_mod_channel_no_longer_stops_the_flow(self) :
		# Previously this DM'd the owner and returned - which dropped the ban entirely whenever
		# the owner had DMs closed. The flow now continues; whichever step needs the channel
		# warns the server in a channel it can actually reach (classes/ban/ban_channel.py).
		self.resolve_ban_channel.return_value = None
		await self.cog.on_member_ban(self.guild, self.user)
		self.BanChecker.assert_called_once()
		self.checker.short_run.assert_awaited_once()
		self.checker.send_review_prompt.assert_awaited_once_with(self.guild)

	# ============================================================
	async def test_missing_mod_channel_still_auto_hides(self) :
		# The old early return also meant an auto-hidden ban (cross-ban, low-value, migrated) was
		# never recorded when no mod channel was set. It is now.
		self.resolve_ban_channel.return_value = None
		self.checker.get_status.return_value = HIDE
		await self.cog.on_member_ban(self.guild, self.user)
		self.checker.evaluate_ban.assert_awaited_once_with(self.guild, server_only=False)

	# ============================================================
	async def test_hidden_server_records_silently_and_stops(self) :
		self.ServerTransactions.return_value.is_hidden.return_value = True
		await self.cog.on_member_ban(self.guild, self.user)
		self.Bans.return_value.add_ban.assert_awaited_once()
		args = self.Bans.return_value.add_ban.await_args.args
		self.assertEqual(args[0], self.user.id)
		self.assertEqual(args[3], "Unknown")   # staff attribution for hidden-server bans
		self.assertEqual(self.Bans.return_value.add_ban.await_args.kwargs.get("status"), "pending")
		self.BanChecker.assert_not_called()    # no full vetting / no prompt

	# ============================================================
	async def test_hidden_server_still_hides_rule_failures(self) :
		# Used to store every ban from a hidden server unvetted and visible; once the server was made
		# visible again, its cross-bans sat in the staff queue as ordinary pending bans.
		self.ServerTransactions.return_value.is_hidden.return_value = True
		self.BanChecker.auto_hide_verdict.return_value = "Cross ban"
		await self.cog.on_member_ban(self.guild, self.user)
		# The uid lets a /copy_bans copy be checked against its source server's record.
		self.BanChecker.auto_hide_verdict.assert_awaited_once_with(FakeBan().reason, uid=self.user.id)
		self.assertEqual(self.Bans.return_value.add_ban.await_args.kwargs.get("status"), "hidden")
		self.checker.send_review_prompt.assert_not_awaited()

	# ============================================================
	async def test_hide_verdict_auto_hides_without_prompt(self) :
		self.checker.get_status.return_value = HIDE
		await self.cog.on_member_ban(self.guild, self.user)
		self.checker.short_run.assert_awaited_once()
		self.checker.evaluate_ban.assert_awaited_once_with(self.guild, server_only=False)
		self.checker.send_review_prompt.assert_not_awaited()

	# ============================================================
	async def test_non_hide_verdict_shows_review_buttons(self) :
		self.checker.get_status.return_value = PROMPT
		await self.cog.on_member_ban(self.guild, self.user)
		self.checker.send_review_prompt.assert_awaited_once_with(self.guild)
		self.checker.evaluate_ban.assert_not_awaited()
		self.share_ban.assert_not_called()   # premium off by default

	# ============================================================
	async def test_premium_cross_ban_is_shared_with_the_server_group(self) :
		self.ConfigData.return_value.get_key.return_value = True
		self.AccessControl.return_value.is_premium.return_value = True

		await self.cog.on_member_ban(self.guild, self.user)

		self.share_ban.assert_called_once_with(self.bot, self.guild, self.user)
		self.queue.return_value.add.assert_called_once_with(self.share_ban.return_value)
		# The review prompt is still shown for a shareable ban.
		self.checker.send_review_prompt.assert_awaited_once_with(self.guild)

	# ============================================================
	async def test_cross_ban_needs_the_setting_and_premium(self) :
		for setting, premium in ((True, False), (False, True)) :
			with self.subTest(setting=setting, premium=premium) :
				self.ConfigData.return_value.get_key.return_value = setting
				self.AccessControl.return_value.is_premium.return_value = premium
				await self.cog.on_member_ban(self.guild, self.user)
				self.share_ban.assert_not_called()


if __name__ == "__main__" :
	unittest.main()
