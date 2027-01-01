"""Tests for removing deleted accounts: /premium remove_deleted and the daily run for servers with auto_remove_deleted.

The servers are fakes with a real ban list and member list. The tasks go through the real queue, and premium and the
setting through the real tables.
"""
import asyncio
import logging
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes import deleted_accounts, premium_tips
from classes.access import AccessControl
from classes.configdata import ConfigData
from classes.queue import queue
from data.config.mappings import premium_toggles
from database.current import create_bot_database, drop_bot_database
from database.transactions.ConfigTransactions import ConfigTransactions
from database.transactions.ServerTransactions import ServerTransactions
from modules.Premium import Premium
from modules.tasks import Tasks

MAIN, SECOND, OFF, FREE, LAPSED = (400000000000000001 + number for number in range(5))


def http_error(kind, status) :
	return kind(MagicMock(status=status, reason=""), "")


def account(user_id, **changes) :
	return SimpleNamespace(**{"id" : user_id, "name" : f"deleted_user_{user_id:012x}", "global_name" : None, "bot" : False,
	                          "avatar" : None, "banner" : None, **changes})


def person(user_id) :
	return account(user_id, name=f"person{user_id}")


class Channel :
	def __init__(self) :
		self.attach_files = True
		self.messages = []

	def permissions_for(self, _) :
		return discord.Permissions(attach_files=self.attach_files)


class Server :
	def __init__(self, guild_id, bans=(), members=()) :
		self.id, self.name, self.unavailable = guild_id, str(guild_id), False
		self.banned = {user.id : user for user in bans}
		self.members = list(members)
		self.me = SimpleNamespace(guild_permissions=discord.Permissions(kick_members=True, ban_members=True))
		self.mod_channel = Channel()
		self.ban_list_error = None
		self.unban = AsyncMock(side_effect=self._unban)
		self.kick = AsyncMock(side_effect=self._kick)

	async def bans(self, limit) :
		if self.ban_list_error :
			raise self.ban_list_error
		for user in list(self.banned.values()) :
			yield SimpleNamespace(user=user, reason="spam")

	async def _unban(self, user, reason=None) :
		if user.id not in self.banned :
			raise http_error(discord.NotFound, 404)
		del self.banned[user.id]

	async def _kick(self, user, reason=None) :
		self.members.remove(user)


class CleanupCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ConfigData().reload()
		self.addCleanup(ConfigData().reload)
		queue().clear()
		self.addCleanup(self.empty_queue)
		self.addCleanup(setattr, AccessControl(), "_premium", None)
		self.servers = {}
		self.bot = SimpleNamespace(get_guild=self.servers.get)

		async def mod_channel(guild) :
			return guild.mod_channel

		async def send(channel, message, files=None, error_mode="error") :
			channel.messages.append((message, files))

		for name, new in (("resolve_ban_channel", mod_channel), ("send_message", send)) :
			patcher = patch.object(deleted_accounts, name, new)
			patcher.start()
			self.addCleanup(patcher.stop)

	def empty_queue(self) :
		for task in queue().get_queue_items() :
			task.close()
		queue().clear()

	def server(self, guild_id, bans=(), members=(), days=5, on=True) -> Server :
		ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		if days :
			ServerTransactions().update(guild_id, premium=datetime.now() + timedelta(days=days))
		if on :
			ConfigTransactions().toggle_add(guild_id, deleted_accounts.TOGGLE, True)
		self.servers[guild_id] = Server(guild_id, bans, members)
		return self.servers[guild_id]

	async def work(self) :
		while not queue().empty() :
			await queue().start()

	async def daily(self) :
		await Tasks.remove_deleted_accounts.coro(SimpleNamespace(bot=self.bot))
		await self.work()


class IsDeleted(unittest.TestCase) :
	def test_only_an_account_that_matches_everything(self) :
		name = "deleted_user_0123456789ab"
		self.assertTrue(deleted_accounts.is_deleted(account(1)))
		self.assertTrue(deleted_accounts.is_deleted(account(1, name=name, global_name=name)))
		for changes in ({"bot" : True}, {"global_name" : "Someone"}, {"name" : "deleted_user_bob"}, {"avatar" : "a"},
		                {"banner" : "b"}, {"name" : f"{name}_x"}) :
			with self.subTest(**changes) :
				self.assertFalse(deleted_accounts.is_deleted(account(1, **changes)))


class DailyRun(CleanupCase) :
	async def test_removes_deleted_accounts_and_posts_one_summary(self) :
		guild = self.server(MAIN, bans=[account(1), person(2), account(3)], members=[person(4), account(5)])
		await self.daily()
		self.assertEqual(list(guild.banned), [2])
		self.assertEqual([member.id for member in guild.members], [4])
		[(message, files)] = guild.mod_channel.messages
		self.assertIn("2 from your ban list, 1 from your members", message)
		self.assertIn(deleted_accounts.TOGGLE, message)
		listed = files[0].fp.read().decode()
		self.assertTrue(all(f"({user_id})" in listed for user_id in (1, 3, 5)))
		self.assertEqual(premium_tips._number(MAIN, premium_tips.ACCOUNTS_REMOVED), 3)

	async def test_silent_when_nothing_was_removed(self) :
		nothing = self.server(MAIN, bans=[person(1)])
		refused = self.server(SECOND, members=[account(2)])
		refused.kick.side_effect = http_error(discord.Forbidden, 403)
		await self.daily()
		refused.kick.assert_awaited_once()
		self.assertEqual(nothing.mod_channel.messages + refused.mod_channel.messages, [])

	async def test_only_with_premium_and_the_setting(self) :
		self.assertIn(deleted_accounts.TOGGLE, premium_toggles)
		off = self.server(OFF, bans=[account(1)], on=False)
		free = self.server(FREE, bans=[account(1)], days=None)
		lapsed = self.server(LAPSED, bans=[account(1)], days=-1)
		# What the cached list still says: premium ended after it was read.
		AccessControl()._premium = [OFF, LAPSED]
		await self.daily()
		for guild in (off, free, lapsed) :
			guild.unban.assert_not_awaited()

	async def test_stops_halfway_when_premium_or_the_setting_ends(self) :
		def end_premium() :
			ServerTransactions().update(MAIN, premium=datetime.now() - timedelta(days=1))
			AccessControl().reload_premium()

		def turn_off() :
			ConfigTransactions().toggle_add(MAIN, deleted_accounts.TOGGLE, False)

		for end in (end_premium, turn_off) :
			with self.subTest(end=end.__name__) :
				guild = self.server(MAIN, bans=[account(1), account(2), account(3)])
				await deleted_accounts.clean_all(self.bot)
				await queue().start()
				end()
				await self.work()
				self.assertEqual(guild.unban.await_count, 1)
				self.assertIn("1 from your ban list", guild.mod_channel.messages[0][0])

	async def test_one_server_never_stops_the_others(self) :
		broken = self.server(MAIN, bans=[account(1)])
		broken.ban_list_error = RuntimeError("broken")
		self.server(OFF, bans=[account(1)]).unavailable = True
		self.server(FREE)
		self.servers[FREE] = None
		fine = self.server(SECOND, bans=[account(1)])
		await self.daily()
		self.assertEqual(fine.banned, {})
		self.servers[OFF].unban.assert_not_awaited()

	async def test_one_failing_account_never_stops_the_others(self) :
		guild = self.server(MAIN, bans=[account(1), account(2), account(3), account(4)])
		guild.unban.side_effect = [http_error(discord.Forbidden, 403), RuntimeError("broken"),
		                           http_error(discord.NotFound, 404), None]
		await self.daily()
		message = guild.mod_channel.messages[0][0]
		self.assertIn("1 from your ban list", message)
		self.assertIn("Not removed: 1", message)

	async def test_servers_take_turns_and_other_tasks_go_first(self) :
		order = []
		for guild_id in (MAIN, SECOND) :
			guild = self.server(guild_id, bans=[account(number) for number in range(1, 4)])
			guild.unban.side_effect = lambda user, reason, guild_id=guild_id : order.append(guild_id)
		await deleted_accounts.clean_all(self.bot)
		self.assertEqual(len(queue().low_priority_queue), 2, "one task per server, not one per account")
		await queue().start()
		queue().add(lambda : order.append("other"))
		await self.work()
		self.assertEqual(order[1], "other")
		self.assertEqual(set(order[2 :4]), {MAIN, SECOND})

	async def test_runs_at_17_utc(self) :
		[at] = Tasks.remove_deleted_accounts.time
		self.assertEqual((at.hour, at.minute, at.tzinfo), (17, 0, timezone.utc))


class Command(CleanupCase) :
	async def use(self, guild) -> Channel :
		interaction = MagicMock(guild=guild, channel=Channel())
		with patch("modules.Premium.send_response", new=AsyncMock()) :
			await Premium.remove_deleted.callback(MagicMock(), interaction)
		await self.work()
		return interaction.channel

	async def test_answers_where_it_was_used_without_the_setting(self) :
		guild = self.server(MAIN, bans=[account(1)], members=[account(2)], on=False)
		[(message, files)] = (await self.use(guild)).messages
		self.assertIn("1 from your ban list, 1 from your members", message)
		self.assertNotIn(deleted_accounts.TOGGLE, message)
		self.assertEqual(len(files), 1)
		self.assertEqual(guild.mod_channel.messages, [])

	async def test_always_answers(self) :
		[(message, files)] = (await self.use(self.server(MAIN))).messages
		self.assertEqual((message, files), ("No deleted accounts were removed.", None))

	async def test_says_what_it_is_not_allowed_to_do(self) :
		guild = self.server(MAIN, bans=[account(1)], members=[account(2), account(3)])
		guild.ban_list_error = http_error(discord.Forbidden, 403)
		guild.me.guild_permissions = discord.Permissions.none()
		[(message, _)] = (await self.use(guild)).messages
		self.assertIn("can't read your ban list", message)
		self.assertIn("Not removed: 2", message)
		guild.kick.assert_not_awaited()

	async def test_no_file_without_attach_files(self) :
		guild = self.server(MAIN, bans=[account(1)])
		with patch.object(Channel, "permissions_for", return_value=discord.Permissions.none()) :
			[(_, files)] = (await self.use(guild)).messages
		self.assertIsNone(files)

	async def test_two_servers_at_once_get_their_own_list(self) :
		first, second = self.server(MAIN, bans=[account(1)]), self.server(SECOND, bans=[account(2)])
		channels = await asyncio.gather(self.use(first), self.use(second))
		lists = [channel.messages[0][1][0].fp.read().decode() for channel in channels]
		self.assertIn("(1)", lists[0])
		self.assertNotIn("(2)", lists[0])
		self.assertIn("(2)", lists[1])


if __name__ == "__main__" :
	unittest.main()
