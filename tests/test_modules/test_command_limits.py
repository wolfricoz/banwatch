"""Every extension must load and stay inside Discord's application-command limits.

Discord allows 25 subcommands or subgroups in one group, and 100 top-level slash commands per scope (global, and
each guild). discord.py raises when a GroupCog with more than 25 children is built, so a group that grows past it
takes its whole extension down at start-up: BANWATCH-K0, where /dev reached 26 and modules.DevTools stopped loading.

The test runs every extension's setup() the way main.setup_hook loads them (the "modules" and "listeners" folders), with the
background task loops and the logging setup stubbed out so nothing runs, then counts what landed in the command tree.
"""
import importlib
import os
import pathlib
import sys
import unittest
from unittest.mock import patch

import discord
from discord import app_commands
from discord.ext import commands, tasks

ROOT = pathlib.Path(__file__).resolve().parents[2]
EXTENSION_DIRS = ["commands", "modules", "listeners"]
MAX_CHILDREN = 25
MAX_TOP_LEVEL = 100
# modules.DevTools reads the support guild from GUILD at import; tests/main.env leaves it empty.
PLACEHOLDER_GUILD = "100000000000000001"


def extension_names() -> list[str] :
	names = []
	for folder in EXTENSION_DIRS :
		path = ROOT / folder
		if path.is_dir() :
			names += [f"{folder}.{file.stem}" for file in sorted(path.glob("*.py"))]
	return names


def walk_groups(cmds) :
	for cmd in cmds :
		if isinstance(cmd, app_commands.Group) :
			yield cmd
			yield from walk_groups(cmd.commands)


class CommandLimits(unittest.IsolatedAsyncioTestCase) :

	async def asyncSetUp(self) :
		self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
		self.failures = {}
		self.loaded = []
		guild = os.getenv("GUILD") or PLACEHOLDER_GUILD
		with patch.dict(os.environ, {"GUILD" : guild}), patch.object(tasks.Loop, "start") :
			for name in extension_names() :
				# Each extension's own setup(bot), as bot.load_extension runs it; the cog's group is built (and the
				# 25-children check made) in add_cog. Imported normally so setup_logging can be stubbed out.
				try :
					module = importlib.import_module(name)
					with patch.object(module, "setup_logging", create=True) :
						await module.setup(self.bot)
				except Exception as e :
					self.failures[name] = repr(e)
				else :
					self.loaded.append(name)
		# Scopes the commands were registered in: global, and the support guild /dev is limited to.
		self.scopes = {"global" : None, "support guild" : discord.Object(int(guild))}

	def slash_commands(self, guild) :
		return self.bot.tree.get_commands(guild=guild, type=discord.AppCommandType.chat_input)

	def test_every_extension_loads(self) :
		self.assertEqual({}, self.failures)
		self.assertIn("modules.DevTools", self.loaded)

	def test_no_group_has_more_than_25_children(self) :
		too_big = {}
		for scope, guild in self.scopes.items() :
			for group in walk_groups(self.slash_commands(guild)) :
				if len(group.commands) > MAX_CHILDREN :
					too_big[f"{scope}: /{group.qualified_name}"] = len(group.commands)
		# A GroupCog over the limit never reaches the tree (its extension fails), so count the classes as well.
		for name in extension_names() :
			module = sys.modules.get(name)
			for cog in vars(module).values() if module else () :
				if isinstance(cog, type) and issubclass(cog, commands.GroupCog) and cog.__module__ == name :
					children = {cmd.name for cmd in cog.__cog_app_commands__}
					if len(children) > MAX_CHILDREN :
						too_big[f"class {cog.__name__}: /{cog.__cog_group_name__}"] = len(children)
		self.assertEqual({}, too_big, f"Discord allows at most {MAX_CHILDREN} subcommands or subgroups per group.")

	def test_no_more_than_100_top_level_commands(self) :
		for scope, guild in self.scopes.items() :
			with self.subTest(scope=scope) :
				self.assertLessEqual(len(self.slash_commands(guild)), MAX_TOP_LEVEL)

	def test_dev_blacklist_subgroup(self) :
		"""The four /dev blacklist commands moved into one subgroup to bring /dev back under the limit."""
		dev = self.bot.tree.get_command("dev", guild=self.scopes["support guild"])
		self.assertIsNotNone(dev)
		blacklist = dev.get_command("blacklist")
		self.assertIsInstance(blacklist, app_commands.Group)
		self.assertEqual({"add_server", "remove_server", "add_user", "remove_user"},
		                 {cmd.name for cmd in blacklist.commands})
		for old in ("blacklist_server", "unblacklist_server", "blacklist_user", "unblacklist_user") :
			self.assertIsNone(dev.get_command(old))


if __name__ == "__main__" :
	unittest.main()
