"""Tests for server groups: which servers get a server's bans and unbans, what happens there, and what is reported.

The servers are fakes with a real ban list, so "already banned" and "whose ban is this" are answered as Discord would.
Settings go through the real config table.
"""
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.ban import server_group
from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from classes.configdata import ConfigData
from classes.queue import queue
from database.current import create_bot_database, drop_bot_database
from database.transactions.ServerTransactions import ServerTransactions
from listeners.on_member_unban import UnBanEvents
from modules.Premium import Premium
from view.multiselect.servergroup import ServerGroupView

OWNER = 100000000000000001
STRANGER = 100000000000000009
MAIN = 400000000000000001
ALPHA = 400000000000000002
BETA = 400000000000000003
OTHER = 400000000000000004


def http_error(kind, status) :
	return kind(MagicMock(status=status, reason=""), "")


class User :
	id = 200000000000000002

	def __str__(self) :
		return "some_user"


USER = User()


class Server :
	def __init__(self, guild_id, name, owner_id=OWNER, bans=None) :
		self.id, self.name, self.owner_id = guild_id, name, owner_id
		self.bans = dict(bans or {})
		self.ban = AsyncMock(side_effect=self._ban)
		self.unban = AsyncMock(side_effect=self._unban)
		self.fetch_ban = AsyncMock(side_effect=self._fetch_ban)

	async def _fetch_ban(self, user) :
		if user.id not in self.bans :
			raise http_error(discord.NotFound, 404)
		return SimpleNamespace(user=user, reason=self.bans[user.id])

	async def _ban(self, user, reason=None, delete_message_days=0) :
		self.bans[user.id] = reason

	async def _unban(self, user, reason=None) :
		del self.bans[user.id]


class GroupCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ConfigData().reload()
		self.addCleanup(ConfigData().reload)
		queue().clear()
		self.addCleanup(self.empty_queue)
		ServerTransactions().add(MAIN, "owner", "Main", 100, "invite")
		self.main, self.alpha, self.beta = Server(MAIN, "Main"), Server(ALPHA, "Alpha"), Server(BETA, "Beta")
		self.other = Server(OTHER, "Not mine", owner_id=STRANGER)
		self.bot = SimpleNamespace(guilds=[self.beta, self.other, self.main, self.alpha])

		for name, new in (("resolve_ban_channel", AsyncMock(return_value="mod channel")), ("send_message", AsyncMock())) :
			patcher = patch(f"classes.ban.server_group.{name}", new=new)
			setattr(self, name, patcher.start())
			self.addCleanup(patcher.stop)

	def empty_queue(self) :
		for task in queue().get_queue_items() :
			getattr(task, "close", lambda : None)()
		queue().clear()

	def exclude(self, *guild_ids) :
		server_group.set_included(MAIN, set(guild_ids), set())

	def report(self) :
		self.send_message.assert_awaited_once()
		self.assertEqual(self.send_message.await_args.args[0], "mod channel")
		return self.send_message.await_args.args[1]


class Members(GroupCase) :
	def names(self) :
		return [server.name for server in server_group.group_servers(self.bot, self.main)]

	def test_every_server_of_the_owner_by_default(self) :
		self.assertEqual(self.names(), ["Alpha", "Beta"])

	def test_excluded_servers_are_left_out(self) :
		# One id reads back as an int, two as text.
		self.exclude(ALPHA)
		self.assertEqual(self.names(), ["Beta"])
		self.exclude(BETA)
		self.assertEqual(self.names(), [])

	def test_including_the_last_one_again_removes_the_setting(self) :
		self.exclude(ALPHA)
		server_group.set_included(MAIN, {ALPHA}, {ALPHA})
		self.assertEqual(self.names(), ["Alpha", "Beta"])
		self.assertNotIn(server_group.EXCLUDED_KEY, ConfigData().load_guild(MAIN))

	def test_a_server_that_is_not_in_the_menu_stays_excluded(self) :
		self.exclude(OTHER)
		server_group.set_included(MAIN, {ALPHA, BETA}, {ALPHA})
		self.assertEqual(server_group.excluded_ids(MAIN), {OTHER, BETA})

	def test_the_stored_list_fits_its_column(self) :
		ids = {10 ** 18 + number for number in range(150)}
		self.exclude(*ids)
		stored = ConfigData().load_guild(MAIN)[server_group.EXCLUDED_KEY]
		self.assertLessEqual(len(stored), 1980)
		self.assertEqual(len(server_group.excluded_ids(MAIN)), server_group.MAX_EXCLUDED)

	def test_unknown_owners_never_match(self) :
		self.main.owner_id = self.alpha.owner_id = self.beta.owner_id = None
		self.assertEqual(self.names(), [])


class ShareBan(GroupCase) :
	async def share(self) :
		await server_group.share_ban(self.bot, self.main, USER)

	async def test_bans_in_the_group_only(self) :
		self.exclude(BETA)
		await self.share()
		self.assertTrue(server_group.is_copy_of(self.alpha.bans[USER.id], self.main, USER.id))
		for server in (self.main, self.beta, self.other) :
			server.ban.assert_not_awaited()
		self.assertIn("✅ Banned (1):\n- Alpha", self.report())
		self.assertNotIn("Main", self.report())

	async def test_an_existing_ban_is_kept_and_reported(self) :
		self.alpha.bans[USER.id] = "Raided us"
		await self.share()
		self.alpha.ban.assert_not_awaited()
		self.assertEqual(self.alpha.bans[USER.id], "Raided us")
		self.assertIn("Already banned (1):\n- Alpha", self.report())

	async def test_failures_are_reported_and_do_not_stop_the_rest(self) :
		cases = ((self.alpha.fetch_ban, http_error(discord.Forbidden, 403), server_group.NO_BAN_PERMISSION),
		         (self.alpha.ban, http_error(discord.Forbidden, 403), server_group.ROLE_TOO_LOW),
		         (self.alpha.ban, http_error(discord.HTTPException, 500), server_group.DISCORD_ERROR))
		for call, error, text in cases :
			with self.subTest(text=text) :
				self.send_message.reset_mock()
				self.beta.bans.clear()
				working, call.side_effect = call.side_effect, error
				await self.share()
				call.side_effect = working
				self.assertIn(USER.id, self.beta.bans)
				self.assertIn(f"Not banned (1):\n- Alpha: {text}", self.report())

	async def test_owner_is_compared_right_before_the_ban(self) :
		async def transfer(user, **kwargs) :
			self.beta.owner_id = STRANGER

		self.alpha.ban.side_effect = transfer
		await self.share()
		self.beta.fetch_ban.assert_not_awaited()
		self.beta.ban.assert_not_awaited()
		self.assertIn(f"Beta: {server_group.OWNER_CHANGED}", self.report())

	async def test_without_a_mod_channel_the_bans_still_happen(self) :
		self.resolve_ban_channel.return_value = None
		await self.share()
		self.assertIn(USER.id, self.alpha.bans)
		self.send_message.assert_not_awaited()

	async def test_nothing_to_say_without_other_servers(self) :
		self.exclude(ALPHA, BETA)
		await self.share()
		self.send_message.assert_not_awaited()

	async def test_names_cannot_mention_or_format(self) :
		self.alpha.name = "@everyone *x*"
		await self.share()
		self.assertNotIn("@everyone", self.report())

	async def test_a_copy_is_hidden_and_so_never_shared_further(self) :
		checker = BanChecker(MagicMock(), SimpleNamespace(user=USER, reason=server_group.copy_reason(self.main, USER.id)))
		await checker.short_run()
		self.assertEqual(checker.get_status(), BanCheckerStatus.HIDE)


class ShareUnban(GroupCase) :
	async def share(self) :
		await server_group.share_unban(self.bot, self.main, USER)

	async def test_lifts_the_copies_also_after_a_rename(self) :
		await server_group.share_ban(self.bot, self.main, USER)
		self.send_message.reset_mock()
		self.main.name = "New name"
		await self.share()
		self.assertEqual((self.alpha.bans, self.beta.bans), ({}, {}))
		self.assertIn("✅ Unbanned (2):\n- Alpha\n- Beta", self.report())

	async def test_other_bans_stay(self) :
		ban_id = USER.id + MAIN
		for reason in (None, "Raided us",
		               f"Cross-ban from Main with ban id: {ban_id}",                         # a moderator's button
		               f"Cross-ban from Main with ban id: {ban_id} with reason: raiding",
		               server_group.copy_reason(self.beta, USER.id),                         # another server's copy
		               server_group.copy_reason(self.main, USER.id + 1)) :                   # another user's ban
			with self.subTest(reason=reason) :
				self.alpha.bans[USER.id] = reason
				await self.share()
				self.alpha.unban.assert_not_awaited()
		self.send_message.assert_not_awaited()

	async def test_excluded_and_transferred_servers_are_left_alone(self) :
		for server in (self.alpha, self.beta) :
			server.bans[USER.id] = server_group.copy_reason(self.main, USER.id)
		self.exclude(ALPHA)
		self.beta.owner_id = STRANGER
		await self.share()
		self.alpha.unban.assert_not_awaited()
		self.beta.unban.assert_not_awaited()

	async def test_failure_is_reported(self) :
		self.alpha.fetch_ban.side_effect = http_error(discord.Forbidden, 403)
		await self.share()
		self.assertIn(f"Alpha: {server_group.NO_BAN_PERMISSION}", self.report())


class UnbanListener(GroupCase) :
	async def queued(self, setting, premium) :
		self.empty_queue()
		if setting is not None :
			ConfigData().add_key(MAIN, "unban_sync", setting, overwrite=True)
		guild = MagicMock(id=MAIN)
		guild.audit_logs = MagicMock(side_effect=http_error(discord.Forbidden, 403))
		# The owner's DMs are closed: this makes the rest of the listener fail.
		guild.owner.send = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
		with patch("listeners.on_member_unban.AccessControl") as access :
			access.return_value.is_premium.return_value = premium
			try :
				await UnBanEvents(self.bot).on_member_unban(guild, USER)
			except discord.Forbidden :
				pass
		return [task.__name__ for task in queue().get_queue_items()].count("share_unban")

	async def test_needs_the_setting_and_premium(self) :
		for setting, premium, expected in ((None, True, 0), (False, True, 0), (True, False, 0), (True, True, 1)) :
			with self.subTest(setting=setting, premium=premium) :
				self.assertEqual(await self.queued(setting, premium), expected)


class Menu(GroupCase) :
	def interaction(self, user_id=OWNER) :
		interaction = MagicMock(client=self.bot, guild=self.main)
		interaction.user.id, interaction.user.mention = user_id, f"<@{user_id}>"
		interaction.response.send_message = AsyncMock()
		interaction.response.edit_message = AsyncMock()
		return interaction

	async def command(self, interaction) :
		await Premium.server_group.callback(MagicMock(), interaction)
		return interaction.response.send_message.await_args

	async def test_command_shows_the_current_choice(self) :
		self.exclude(BETA)
		view = (await self.command(self.interaction())).kwargs["view"]
		self.assertEqual([(o.label, o.default) for o in view.children[0].options], [("Alpha", True), ("Beta", False)])
		self.assertIn("1 of your 2", view.text())

	async def test_command_refuses_others_and_owners_without_servers(self) :
		self.assertIn("Only the server owner", (await self.command(self.interaction(STRANGER))).args[0])
		self.bot.guilds = [self.main, self.other]
		self.assertIn("not in any other server", (await self.command(self.interaction())).args[0])

	async def test_a_choice_is_saved_and_shown(self) :
		interaction = self.interaction()
		view = ServerGroupView(self.bot, self.main)
		view.children[0]._values = [str(BETA)]
		await view.children[0].callback(interaction)
		self.assertEqual(server_group.excluded_ids(MAIN), {ALPHA})
		self.assertIn("1 of your 2", interaction.response.edit_message.await_args.kwargs["content"])
		self.assertIn("log_change", [task.__name__ for task in queue().get_queue_items()])

	async def test_menu_is_for_the_current_owner_only(self) :
		view = ServerGroupView(self.bot, self.main)
		with patch("view.base.secureview.Configer.is_user_blacklisted", new=AsyncMock(return_value=False)) :
			self.assertTrue(await view.interaction_check(self.interaction()))
			self.main.owner_id = STRANGER
			self.assertFalse(await view.interaction_check(self.interaction()))

	async def test_many_servers_are_split_over_menus(self) :
		self.bot.guilds = [Server(ALPHA + number, f"Server {number:03}") for number in range(80)]
		view = ServerGroupView(self.bot, self.main)
		self.assertEqual([len(menu.options) for menu in view.children], [25, 25, 25])
		self.assertIn("first 75", view.text())
		self.assertLess(len(view.text()), 2000)


if __name__ == "__main__" :
	unittest.main()
