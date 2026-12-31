"""Tests for temporary bans: /ban with days, what is stored, and what happens when the time is up."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.access import AccessControl
from classes.ban import server_group, temp_ban
from classes.queue import queue
from database.transactions.ConfigTransactions import ConfigTransactions
from database.transactions.TempBanTransactions import TempBanTransactions
from listeners.on_member_unban import UnBanEvents
from modules.Tools import Tools
from test_server_group import MAIN, USER, GroupCase, http_error

NOW = datetime.now(tz=timezone.utc)


class TempBanCase(GroupCase) :
	def setUp(self) :
		super().setUp()
		self.main.get_channel_or_thread = MagicMock()
		self.bot.get_guild = lambda guild_id : next((g for g in self.bot.guilds if g.id == guild_id), None)
		self.bot.fetch_user = AsyncMock(return_value=USER)
		self.tell = self.start("classes.ban.temp_ban._tell", AsyncMock())

	def start(self, target, new) :
		patcher = patch(target, new=new)
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	@staticmethod
	def rows() :
		return TempBanTransactions().expired(NOW + timedelta(days=4000))

	async def run_queue(self) :
		for task in queue().get_queue_items() :
			await task
		queue().clear()


class Banning(TempBanCase) :
	def setUp(self) :
		super().setUp()
		self.user = MagicMock(id=USER.id, mention="@user")
		self.user.send = AsyncMock()
		self.interaction = MagicMock(guild=self.main, client=self.bot)
		self.message = self.start("classes.ban.temp_ban.send_message", AsyncMock())

		async def ban_user(interaction, user, ban_type, reason, **kwargs) :
			await self.main.ban(user, reason=f"{ban_type}{reason}")

		self.ban_user = self.start("classes.ban.temp_ban.ban_user", AsyncMock(side_effect=ban_user))

	async def ban(self, reason="Spamming", days=7, **kwargs) :
		return await temp_ban.ban(self.interaction, self.user, reason, days, **kwargs)

	async def test_the_ban_is_hidden_says_when_it_ends_and_is_stored(self) :
		self.assertTrue(await self.ban())
		row, = self.rows()
		self.assertAlmostEqual(temp_ban.utc(row.expires_at).timestamp(), (NOW + timedelta(days=7)).timestamp(), delta=120)
		self.assertEqual(self.main.bans[USER.id], f"[hidden]Spamming{temp_ban.mark(row.expires_at)}")
		self.assertIn("The ban ends", self.user.send.await_args.args[0])

	async def test_a_long_reason_keeps_its_end_date(self) :
		await self.ban(reason="x" * 600)
		reason = self.main.bans[USER.id]
		self.assertLessEqual(len(reason), 512)
		self.assertTrue(reason.endswith(temp_ban.mark(self.rows()[0].expires_at)))

	async def test_someone_already_banned_stays_banned_for_good(self) :
		self.main.bans[USER.id] = "permanent"
		self.assertFalse(await self.ban())
		self.assertEqual((self.main.bans[USER.id], self.rows()), ("permanent", []))

	async def test_a_refused_or_failed_ban_leaves_nothing_behind(self) :
		self.ban_user.side_effect = None
		self.assertFalse(await self.ban())
		self.ban_user.side_effect = RuntimeError
		with self.assertRaises(RuntimeError) :
			await self.ban()
		self.assertEqual(self.rows(), [])
		self.user.send.assert_not_awaited()

	async def test_it_is_copied_to_the_group_only_with_cross_ban_on(self) :
		await self.ban(inform=False)
		self.assertEqual(queue().get_queue_items(), [])
		self.user.send.assert_not_awaited()
		await self.main.unban(self.user)
		ConfigTransactions().toggle_add(MAIN, "cross_ban", True)
		await self.ban()
		await self.run_queue()
		self.assertIn(USER.id, self.alpha.bans)

	async def test_days_need_premium(self) :
		self.interaction.command.qualified_name = "ban"
		self.interaction.response.send_message = AsyncMock()
		with patch.object(AccessControl, "is_premium", return_value=False) :
			await Tools.ban.callback(MagicMock(), self.interaction, self.user, days=7)
		self.assertIn("Temporary bans", self.interaction.response.send_message.await_args.kwargs["embed"].description)
		self.ban_user.assert_not_awaited()


class Ending(TempBanCase) :
	def store(self, expires_at=None) :
		expires_at = (expires_at or NOW - timedelta(minutes=1)).replace(microsecond=0)
		TempBanTransactions().add(USER.id, MAIN, expires_at)
		self.main.bans[USER.id] = "[hidden]Spamming" + temp_ban.mark(expires_at)

	async def test_a_ban_that_is_over_is_lifted_without_premium(self) :
		self.store()
		with patch.object(AccessControl, "is_premium", return_value=False) :
			await temp_ban.end_expired(self.bot)
		self.assertNotIn(USER.id, self.main.bans)
		self.assertIn("has ended", self.tell.await_args.args[1])

	async def test_a_ban_that_is_not_over_stays(self) :
		self.store(NOW + timedelta(hours=1))
		await temp_ban.end_expired(self.bot)
		self.assertIn(USER.id, self.main.bans)

	async def test_a_newer_permanent_ban_stays(self) :
		self.store()
		self.main.bans[USER.id] = "permanent"
		await temp_ban.end_expired(self.bot)
		self.assertEqual((self.main.bans[USER.id], self.rows()), ("permanent", []))

	async def test_a_ban_lifted_while_offline_still_frees_the_group(self) :
		self.store()
		del self.main.bans[USER.id]
		self.alpha.bans[USER.id] = server_group.copy_reason(self.main, USER.id)
		await temp_ban.end_expired(self.bot)
		await self.run_queue()
		self.assertEqual((self.alpha.bans, self.rows()), ({}, []))

	async def test_without_permission_the_moderators_are_told_once(self) :
		self.store()
		self.main.unban.side_effect = http_error(discord.Forbidden, 403)
		await temp_ban.end_expired(self.bot)
		await temp_ban.end_expired(self.bot)
		self.tell.assert_awaited_once()
		self.assertIn("Ban Members", self.tell.await_args.args[1])

	async def test_a_discord_error_is_tried_again(self) :
		self.store()
		self.main.unban.side_effect = http_error(discord.HTTPException, 500)
		await temp_ban.end_expired(self.bot)
		self.assertEqual(len(self.rows()), 1)

	async def test_a_server_the_bot_left_is_kept_for_a_while(self) :
		self.bot.guilds = []
		self.store()
		await temp_ban.end_expired(self.bot)
		self.assertEqual(len(self.rows()), 1)
		self.store(NOW - timedelta(days=31))
		await temp_ban.end_expired(self.bot)
		self.assertEqual(self.rows(), [])

	async def test_lifting_it_by_hand_frees_the_group_without_unban_sync(self) :
		self.store(NOW + timedelta(days=3))
		self.alpha.bans[USER.id] = server_group.copy_reason(self.main, USER.id)
		self.beta.bans[USER.id] = "Beta's own ban"

		async def no_logs(**kwargs) :
			for entry in () :
				yield entry

		self.main.audit_logs = no_logs
		cog = UnBanEvents(self.bot)
		with patch("listeners.on_member_unban.Bans") as bans :
			bans.return_value = SimpleNamespace(revoke_bans=AsyncMock(), delete_ban=AsyncMock())
			await cog.on_member_unban(self.main, USER)
		await self.run_queue()
		self.assertEqual((self.alpha.bans, list(self.beta.bans), self.rows()), ({}, [USER.id], []))
