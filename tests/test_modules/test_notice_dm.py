"""Tests for the banned-user notice and the rights route (compliance/04-dpia.md action 3, risk 5.11).

The notice must say where the ban came from and how to use data rights, which go to the contact email at
any time and never depend on an appeal or a blacklist. Silent broadcasts stay silent towards servers, but the
sweep still notifies users banned in the last SWEEP_NOTICE_DAYS, read from the audit log.
"""
import logging
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes import bans as bans_module
from classes.access import AccessControl, BlacklistedUser
from classes.appeal import build_notice
from classes.bans import Bans, recently_banned_ids
from data.variables.messages import BotMessages
from modules.logs import _expected_app_error_message
from project.data import CONTACT_EMAIL, PRIVACY_POLICY


class NoticeText(unittest.TestCase) :
	def test_notice_names_the_source_rights_email_and_policy(self) :
		notice = build_notice("Example Server", True, "https://discord.gg/example")
		self.assertIn('"Example Server"', notice)
		self.assertIn("/appeal create", notice)
		for right in ("copy", "correct", "delete", "object") :
			self.assertIn(right, notice)
		self.assertIn(CONTACT_EMAIL, notice)
		self.assertIn(PRIVACY_POLICY, notice)
		self.assertIn("never blocked by a blacklist", notice)

	def test_without_appeals_or_invite(self) :
		notice = build_notice("Example Server", False, None)
		self.assertIn("doesn't accept appeals", notice)
		self.assertNotIn("/appeal create", notice)
		self.assertNotIn("support server", notice)
		self.assertIn(CONTACT_EMAIL, notice)

	def test_notice_fits_in_one_discord_message(self) :
		self.assertLess(len(build_notice("x" * 100, True, "https://discord.gg/" + "y" * 20)), 2000)


class BlacklistedUsersKeepTheirRights(unittest.IsolatedAsyncioTestCase) :
	async def test_check_raises_a_blacklist_failure(self) :
		# Unbound call: AccessControl() is a singleton that loads the staff table on first use, which these
		# database-free tests must not trigger. check_blacklist does not use self.
		check = AccessControl.check_blacklist(None)(lambda : None).__discord_app_commands_checks__[0]
		with patch("classes.access.Configer.is_user_blacklisted", new=AsyncMock(return_value=True)) :
			with self.assertRaises(BlacklistedUser) :
				await check(MagicMock())
		with patch("classes.access.Configer.is_user_blacklisted", new=AsyncMock(return_value=False)) :
			self.assertTrue(await check(MagicMock()))

	def test_handler_replies_with_the_blacklist_message(self) :
		message = _expected_app_error_message(BlacklistedUser(), None)
		self.assertEqual(message, str(BotMessages.BLACKISTED))
		self.assertIn(CONTACT_EMAIL, message)
		self.assertIn("data rights", message)

	def test_other_check_failures_keep_the_generic_message(self) :
		message = _expected_app_error_message(discord.app_commands.CheckFailure(), None)
		self.assertIn("do not have permission", message)


class _AuditLog :
	def __init__(self, entries=(), error=None) :
		self.entries, self.error, self.kwargs = list(entries), error, None

	def __call__(self, **kwargs) :
		self.kwargs = kwargs
		return self

	def __aiter__(self) :
		return self._iterate()

	async def _iterate(self) :
		if self.error :
			raise self.error
		for entry in self.entries :
			yield entry


class RecentlyBanned(unittest.IsolatedAsyncioTestCase) :
	async def test_reads_ban_entries_from_the_window(self) :
		log = _AuditLog([SimpleNamespace(target=SimpleNamespace(id=1)), SimpleNamespace(target=None),
		                 SimpleNamespace(target=SimpleNamespace(id=2))])
		guild = MagicMock(audit_logs=log)
		self.assertEqual(await recently_banned_ids(guild, days=30), {1, 2})
		self.assertEqual(log.kwargs["action"], discord.AuditLogAction.ban)
		window = datetime.now(tz=timezone.utc) - log.kwargs["after"]
		self.assertAlmostEqual(window.total_seconds(), timedelta(days=30).total_seconds(), delta=60)

	async def test_no_audit_log_access_means_nobody_is_notified(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		forbidden = discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Access")
		guild = MagicMock(audit_logs=_AuditLog(error=forbidden))
		self.assertEqual(await recently_banned_ids(guild), set())


class SilentBroadcastNotice(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		# A plain MagicMock for inform_user: patch() would make it an AsyncMock, whose coroutine goes into the
		# mocked queue and is never awaited.
		for target in ("classes.bans.queue", "classes.bans.inform_user") :
			patcher = patch(target, new=MagicMock())
			setattr(self, target.rsplit(".", 1)[1], patcher.start())
			self.addCleanup(patcher.stop)
		for name in ("change_ban_approval_status", "send_to_ban_channel") :
			patcher = patch.object(Bans, name, new=AsyncMock() if name == "change_ban_approval_status" else MagicMock())
			patcher.start()
			self.addCleanup(patcher.stop)
		# check_guilds reads the stored hidden flag; these bans are visible.
		patcher = patch.object(Bans, "is_hidden", return_value=False)
		patcher.start()
		self.addCleanup(patcher.stop)

	async def _broadcast(self, **kwargs) :
		await Bans().check_guilds(None, MagicMock(guilds=[]), MagicMock(id=1), MagicMock(), MagicMock(), 99, **kwargs)

	async def test_a_normal_broadcast_notifies(self) :
		await self._broadcast()
		self.inform_user.assert_called_once()

	async def test_a_silent_broadcast_does_not(self) :
		await self._broadcast(silent=True)
		self.inform_user.assert_not_called()

	async def test_a_silent_broadcast_of_a_recent_ban_does(self) :
		await self._broadcast(silent=True, notify_user=True)
		self.inform_user.assert_called_once()


class SweepPassesRecency(unittest.TestCase) :
	def test_window_is_thirty_days(self) :
		self.assertEqual(bans_module.SWEEP_NOTICE_DAYS, 30)


if __name__ == "__main__" :
	unittest.main()
