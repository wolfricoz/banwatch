"""Tests for the premium settings: who may change them, and that a change really takes effect.

The trap role and warning limits kept their first value while the bot reported success, any member could use
/premium toggle_feature, and the full ban feed kept running after premium ended.
"""
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import discord
from discord import app_commands

from classes.access import AccessControl
from classes.bans import Bans
from classes.configdata import ConfigData
from data.config.mappings import WarningConfigs
from database.current import create_bot_database, drop_bot_database
from database.transactions.ServerTransactions import ServerTransactions
from modules.Premium import Premium
from modules.Warnings import Warnings
from modules.tasks import Tasks
from test_permission_feedback import make_guild, make_interaction

SERVER = 1  # make_guild's id
LAPSED = 2
FREE = 3


class PremiumCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		create_bot_database()
		self.addCleanup(drop_bot_database)
		now = datetime.now()
		for server, premium in ((SERVER, now + timedelta(days=5)), (LAPSED, now - timedelta(days=5)), (FREE, None)) :
			ServerTransactions().add(server, "owner", f"server {server}", 100, "invite")
			if premium :
				ServerTransactions().update(server, premium=premium)
		for target in ("modules.Premium.queue", "modules.Premium.ConfigUtils", "modules.Warnings.queue",
		               "modules.Warnings.ConfigUtils") :
			patcher = patch(target)
			patcher.start()
			self.addCleanup(patcher.stop)
		ConfigData().reload()
		self.addCleanup(ConfigData().reload)
		AccessControl().reload_premium()
		self.addCleanup(setattr, AccessControl(), "_premium", None)
		self.interaction = make_interaction(guild=make_guild())

	def reply(self) :
		return self.interaction.response.send_message.call_args.args[0]


class TogglePermission(PremiumCase) :
	async def _allowed(self, **permissions) :
		self.interaction.permissions = discord.Permissions(**permissions)
		for check in Premium.toggle_feature.checks :
			await discord.utils.maybe_coroutine(check, self.interaction)

	async def test_needs_manage_server(self) :
		with self.assertRaises(app_commands.MissingPermissions) :
			await self._allowed(send_messages=True, ban_members=True)
		await self._allowed(manage_guild=True)


class TrapRole(PremiumCase) :
	async def _set(self, role_id, default=False) :
		role = MagicMock(id=role_id, mention=f"<@&{role_id}>")
		role.is_default.return_value = default
		await Premium.traprole.callback(MagicMock(), self.interaction, role)

	async def test_can_be_changed_and_counts_at_once(self) :
		await self._set(111)
		self.assertEqual(ConfigData().get_key(SERVER, "trap_role"), 111)
		await self._set(222)
		self.assertEqual(ConfigData().get_key(SERVER, "trap_role"), 222)
		ConfigData().reload()
		self.assertEqual(ConfigData().get_key(SERVER, "trap_role"), 222, "stored, not only cached")

	async def test_everyone_is_refused(self) :
		await self._set(SERVER, default=True)
		self.assertIsNone(ConfigData().get_key(SERVER, "trap_role"))
		self.assertIn("@everyone", self.reply())

	async def test_hourly_run_never_bans_everyone(self) :
		for default, bans in ((True, 0), (False, 1)) :
			with self.subTest(default=default), patch("modules.tasks.queue") as queue :
				guild = MagicMock(ban=MagicMock())
				guild.get_role.return_value.is_default.return_value = default
				guild.get_role.return_value.members = [MagicMock()]
				cog = MagicMock()
				cog.bot.get_guild.return_value = guild
				await Tasks.purge_bot_roles.coro(cog)
				self.assertEqual(queue.return_value.add.call_count, bans)


class WarningLimits(PremiumCase) :
	async def _set(self, count) :
		option = app_commands.Choice(name="Ban", value=WarningConfigs.BAN_WARNINGS.value)
		await Warnings.punishments.callback(MagicMock(), self.interaction, option, count)
		return ConfigData().get_key(SERVER, WarningConfigs.BAN_WARNINGS)

	async def test_can_be_changed_and_removed(self) :
		self.assertEqual(await self._set(5), 5)
		self.assertEqual(await self._set(3), 3)
		self.assertIsNone(await self._set(0))


class FullBanFeed(PremiumCase) :
	async def test_only_premium_servers_get_it(self) :
		guilds = []
		for server in (SERVER, LAPSED, FREE) :
			ConfigData().add_key(server, "receive_all", True)
			guilds.append(MagicMock(id=server, members=[]))
		inform = MagicMock()
		with patch("classes.bans.queue"), patch("classes.bans.BanTransactions"), patch("classes.bans.inform_user", new=MagicMock()), \
			patch.object(Bans, "status_of", return_value="pending"), \
			patch.object(Bans, "send_to_ban_channel", new=MagicMock()), \
			patch.object(Bans, "inform_server", new=inform) :
			await Bans().check_guilds(None, MagicMock(guilds=guilds), MagicMock(id=99), MagicMock(), MagicMock(), 100,
			                          False, approved_by="test")
		self.assertEqual([call.args[1].id for call in inform.call_args_list], [SERVER])


if __name__ == "__main__" :
	unittest.main()
