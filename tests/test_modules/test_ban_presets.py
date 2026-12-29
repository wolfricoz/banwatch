"""Tests for /premium ban_presets and the presets in the ban reason menu.

Every operation used to fail (it called a ConfigTransactions method that did not exist), a server could only
store one preset, and nothing showed the presets when banning.
"""
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from discord.app_commands import Choice

from database.current import create_bot_database, drop_bot_database
from database.transactions.BanReasonTransactions import BanReasonsTransactions
from database.transactions.ConfigTransactions import ConfigTransactions
from database.transactions.ServerTransactions import ServerTransactions
from modules.Premium import Premium
from modules.Tools import Tools
from test_permission_feedback import make_guild, make_interaction
from view.multiselect.selectreason import BAN_PRESET_KEY, SelectReason

SERVER = 1  # make_guild's id
OTHER_SERVER = 2


class PresetCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		for server in (SERVER, OTHER_SERVER) :
			ServerTransactions().add(server, "owner", f"server {server}", 100, "invite")

	@staticmethod
	def store(*names, server=SERVER) :
		for name in names :
			ConfigTransactions().config_key_add(server, BAN_PRESET_KEY, name, overwrite=False)

	@staticmethod
	def stored(server=SERVER) :
		return ConfigTransactions().config_key_get(server, BAN_PRESET_KEY)


class PresetCommand(PresetCase) :
	def setUp(self) :
		super().setUp()
		for target in ("queue", "ConfigUtils") :
			patcher = patch(f"modules.Premium.{target}")
			setattr(self, target, patcher.start())
			self.addCleanup(patcher.stop)
		patcher = patch("modules.Premium.AccessControl")
		self.access = patcher.start().return_value
		self.addCleanup(patcher.stop)
		self.access.is_premium.return_value = True
		self.access.offer_premium = AsyncMock()

	async def run_command(self, operation, name=None) :
		self.interaction = make_interaction(guild=make_guild())
		await Premium.ban_presets.callback(MagicMock(), self.interaction, Choice(name=operation, value=operation), name)
		call = self.interaction.response.send_message.call_args
		self.assertTrue(call.kwargs["ephemeral"])
		return call.args[0]

	async def test_several_presets_are_added_and_listed_in_order(self) :
		self.assertEqual(await self.run_command("add", "Spam bot"), "Added ban preset `Spam bot`.")
		await self.run_command("add", " Alt account ")
		self.assertEqual(self.stored(), ["Spam bot", "Alt account"])
		self.assertEqual(self.stored(OTHER_SERVER), [])
		self.assertEqual(await self.run_command("list"), "Current Ban Presets:\n- Spam bot\n- Alt account")

	async def test_the_first_preset_is_free_and_a_second_needs_premium(self) :
		self.access.is_premium.return_value = False
		await self.run_command("add", "Spam bot")
		interaction = make_interaction(guild=make_guild())
		await Premium.ban_presets.callback(MagicMock(), interaction, Choice(name="add", value="add"), "Alt account")
		self.access.offer_premium.assert_awaited_once_with(interaction)
		self.assertEqual(self.stored(), ["Spam bot"])
		await self.run_command("remove", "Spam bot")
		await self.run_command("add", "Alt account")
		self.assertEqual(self.stored(), ["Alt account"])

	async def test_remove_only_removes_the_named_preset(self) :
		self.store("Spam bot", "Alt account")
		self.store("Spam bot", server=OTHER_SERVER)
		self.assertEqual(await self.run_command("remove", "spam BOT"), "Removed ban preset `Spam bot`.")
		self.assertEqual(self.stored(), ["Alt account"])
		self.assertEqual(self.stored(OTHER_SERVER), ["Spam bot"])

	async def test_refused_input_changes_nothing(self) :
		self.store("Spam bot")
		for operation, name, message in (
				("add", "SPAM bot", "already exists"),
				("add", "custom", "pick another name"),
				("add", "  ", "Please provide"),
				("add", None, "Please provide"),
				("remove", "Unknown", "does not exist"),
				("remove", None, "Please provide"),
		) :
			with self.subTest(operation=operation, name=name) :
				self.assertIn(message, await self.run_command(operation, name))
		self.assertEqual(self.stored(), ["Spam bot"])
		self.queue.return_value.add.assert_not_called()

	async def test_empty_list(self) :
		self.assertEqual(await self.run_command("list"), "No ban presets found.")

	async def test_long_list_is_split_and_stays_private(self) :
		names = [f"{number:02}".ljust(99, "x") for number in range(45)]
		self.store(*names)
		pages = [await self.run_command("list")]
		for call in self.interaction.followup.send.call_args_list :
			self.assertTrue(call.kwargs["ephemeral"])
			pages.append(call.args[0])
		self.assertEqual(len(pages), 3)
		self.assertTrue(all(len(page) <= 2000 for page in pages))
		self.assertEqual([line[2 :] for line in "\n".join(pages).split("\n") if line.startswith("- ")], names)

	def test_name_fits_a_menu_option(self) :
		name = next(param for param in Premium.ban_presets.parameters if param.name == "name")
		self.assertEqual((name.min_value, name.max_value), (1, 99))
		self.assertFalse(name.required)


class PresetMenu(PresetCase) :
	@staticmethod
	def names(view) :
		return [reason["reason"] for reason in view.all_reasons]

	async def test_presets_are_on_top_and_give_their_text(self) :
		BanReasonsTransactions().add(SERVER, "Own reason", "own", "The server's own reason")
		self.store("Spam bot", "Alt account")
		self.store("Elsewhere", server=OTHER_SERVER)
		view = SelectReason(guild_id=SERVER, include_presets=True)
		self.assertEqual(self.names(view)[:3], ["Spam bot", "Alt account", "Own reason"])
		self.assertEqual([option.value for option in view.children[0].options[:2]], ["Spam bot", "Alt account"])
		self.assertNotIn("Elsewhere", self.names(view))
		view.reason = "Alt account"
		self.assertEqual(view.get_reason(), "Alt account")

	async def test_presets_replace_reasons_with_the_same_name(self) :
		BanReasonsTransactions().add(SERVER, "Own reason", "own", "The server's own reason")
		built_in = self.names(SelectReason())
		taken = [built_in[2].upper(), built_in[5]]
		self.store(*taken, "own reason")
		names = self.names(SelectReason(guild_id=SERVER, include_presets=True))
		self.assertEqual(names[:3], [*taken, "own reason"])
		self.assertEqual(names[3 :], [name for name in built_in if name not in (built_in[2], built_in[5])])

	async def test_other_menus_do_not_list_presets(self) :
		self.store("Spam bot")
		self.assertNotIn("Spam bot", self.names(SelectReason(guild_id=SERVER)))

	async def test_ban_commands_use_the_picked_preset(self) :
		self.store("Spam bot")

		async def pick_first(channel, content, view) :
			view.reason = view.children[0].options[0].value
			view.stop()

		cog = MagicMock()
		cog.bot.fetch_user = AsyncMock()
		for command, target in ((Tools.ban, MagicMock()), (Tools.mass_ban, "5")) :
			with self.subTest(command=command.name), patch("modules.Tools.send_message", new=pick_first), \
				patch("modules.Tools.ban_user", new=AsyncMock()) as ban_user, \
				patch("modules.Tools.asyncio.sleep", new=AsyncMock()) :
				await command.callback(cog, make_interaction(guild=make_guild()), target)
				self.assertEqual(ban_user.await_args.args[3], "Spam bot")


if __name__ == "__main__" :
	unittest.main()
