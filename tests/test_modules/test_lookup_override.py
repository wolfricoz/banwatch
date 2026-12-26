"""The /user lookup override toggle is for BanWatch staff only.

With override, the lookup also lists hidden, unapproved and removed (soft-deleted) bans. A server moderator with
Ban Members must be refused and must see only the shared bans; BanWatch staff (dev or rep) get everything, and each
use is written to the local log with ids only.

The guard test below keeps check_access()/check_premium()/check_blacklist() out of `if` statements: they return a
decorator, which is always truthy, so `not AccessControl().check_access()` never blocks anyone.
"""
import ast
import logging
import pathlib
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from classes.access import AccessControl
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffTransactions import StaffTransactions
from resources.bans import ban_status

SHARED = 395614061393477632
HIDDEN = 395614061393477633
UNAPPROVED = 395614061393477634
REMOVED = 395614061393477635
ASKING_GUILD = 395614061393477636
USER = 7
MODERATOR = 11
STAFF = 12

REFUSAL = "Only BanWatch staff may use the override toggle."


class LookupOverride(unittest.IsolatedAsyncioTestCase) :

	def setUp(self) :
		create_bot_database()
		for guild_id in (SHARED, HIDDEN, UNAPPROVED, REMOVED, ASKING_GUILD) :
			ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		bans = BanTransactions()
		bans.add(USER, SHARED, "Spammed invites", "staff", status=ban_status.APPROVED, approved_by="t")
		bans.add(USER, HIDDEN, "Spammed invites", "staff", status=ban_status.APPROVED, approved_by="t")
		bans.set_status(USER + HIDDEN, ban_status.HIDDEN)
		bans.add(USER, UNAPPROVED, "Spammed invites", "staff", status=ban_status.PENDING)
		bans.add(USER, REMOVED, "Spammed invites", "staff", status=ban_status.APPROVED, approved_by="t")
		bans.delete_soft(USER + REMOVED)
		StaffTransactions().add(STAFF, "rep")
		# AccessControl is a singleton that caches the staff list: load it from this database, drop it afterwards.
		AccessControl().add_staff_to_dict()
		self.addCleanup(setattr, AccessControl(), "_staff", None)

		from modules import MemberLookup as module
		self.module = module
		bot = MagicMock()
		bot.SUPPORTGUILD = 1
		bot.fetch_user = AsyncMock(side_effect=lambda uid : MagicMock(id=uid))
		self.cog = module.MemberLookup(bot)

	def tearDown(self) :
		drop_bot_database()

	def interaction(self, user_id: int) :
		interaction = MagicMock()
		interaction.user.id = user_id
		interaction.guild.id = ASKING_GUILD
		return interaction

	async def lookup(self, user_id: int, **options) :
		"""Runs the command; returns (guild ids of the bans shown, send_response calls)."""
		with patch.object(self.module, "LookUp") as view, \
				patch.object(self.module, "send_response", new=AsyncMock()) as respond :
			view.return_value.send_message = AsyncMock()
			if "user" in options :
				options["user"] = MagicMock(id=options["user"])
			await self.module.MemberLookup.lookup.callback(self.cog, self.interaction(user_id), **options)
		shown = []
		if view.return_value.send_message.await_args :
			shown = sorted(ban.gid for ban in view.return_value.send_message.await_args.args[2])
		return shown, respond.await_args_list

	def assert_refused(self, responses) :
		self.assertEqual(len(responses), 1)
		self.assertEqual(responses[0].args[1], REFUSAL)
		self.assertTrue(responses[0].kwargs.get("ephemeral"), "the refusal must only be shown to the moderator")

	# ============================================================
	async def test_moderator_with_override_is_refused_by_user(self) :
		shown, responses = await self.lookup(MODERATOR, user=USER, override=True)
		self.assertEqual(shown, [])
		self.assert_refused(responses)

	async def test_moderator_with_override_is_refused_by_ban_id(self) :
		shown, responses = await self.lookup(MODERATOR, ban_id=str(USER + HIDDEN), override=True)
		self.assertEqual(shown, [])
		self.assert_refused(responses)

	async def test_refusal_is_logged_locally_with_ids_only(self) :
		with self.assertLogs(level=logging.INFO) as logs :
			await self.lookup(MODERATOR, user=USER, override=True)
		refused = [r for r in logs.records if "override refused" in r.getMessage()]
		self.assertEqual(len(refused), 1)
		# Below WARNING, so it never becomes a Sentry breadcrumb (main.py: breadcrumb_level=WARNING).
		self.assertEqual(refused[0].levelno, logging.INFO)
		self.assertIn(str(MODERATOR), refused[0].getMessage())
		self.assertIn(str(ASKING_GUILD), refused[0].getMessage())

	async def test_staff_with_override_sees_hidden_unapproved_and_removed_bans(self) :
		shown, responses = await self.lookup(STAFF, user=USER, override=True)
		self.assertEqual(shown, sorted([SHARED, HIDDEN, UNAPPROVED, REMOVED]))
		self.assertNotIn(REFUSAL, [call.args[1] for call in responses])

	async def test_staff_with_override_gets_a_hidden_ban_by_id(self) :
		shown, _ = await self.lookup(STAFF, ban_id=str(USER + HIDDEN), override=True)
		self.assertEqual(shown, [HIDDEN])

	async def test_staff_override_use_is_logged_with_ids_at_info(self) :
		with self.assertLogs(level=logging.INFO) as logs :
			await self.lookup(STAFF, user=USER, override=True)
			await self.lookup(STAFF, ban_id=str(USER + HIDDEN), override=True)
		used = [r for r in logs.records if "override used" in r.getMessage()]
		self.assertEqual(len(used), 2)
		for record in used :
			self.assertEqual(record.levelno, logging.INFO)
			self.assertIn(f"staff {STAFF} in guild {ASKING_GUILD}", record.getMessage())
		self.assertIn(f"user {USER}", used[0].getMessage())
		self.assertIn(f"ban {USER + HIDDEN}", used[1].getMessage())

	async def test_without_override_only_shared_bans_are_shown(self) :
		for asking in (MODERATOR, STAFF) :
			with self.subTest(asking=asking) :
				shown, responses = await self.lookup(asking, user=USER)
				self.assertEqual(shown, [SHARED])
				self.assertNotIn(REFUSAL, [call.args[1] for call in responses])

	async def test_without_override_a_hidden_ban_id_is_not_found(self) :
		shown, responses = await self.lookup(MODERATOR, ban_id=str(USER + HIDDEN))
		self.assertEqual(shown, [])
		self.assertEqual(responses[-1].args[1], "Ban not found.")


class DecoratorFactoriesAreNotBooleans(unittest.TestCase) :
	"""AccessControl's check_* methods return app_commands.check(...): only usable as decorators."""

	FACTORIES = {"check_access", "check_premium", "check_blacklist"}
	ROOT = pathlib.Path(__file__).resolve().parents[2]

	def test_check_factories_are_only_used_as_decorators(self) :
		misuses = []
		for folder in ("modules", "view", "classes", "database", "api") :
			for path in (self.ROOT / folder).rglob("*.py") :
				tree = ast.parse(path.read_text(encoding="utf-8"))
				decorators = {id(node) for fn in ast.walk(tree)
				              if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
				              for dec in fn.decorator_list for node in ast.walk(dec)}
				for node in ast.walk(tree) :
					if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
							and node.func.attr in self.FACTORIES and id(node) not in decorators) :
						misuses.append(f"{path.relative_to(self.ROOT)}:{node.lineno}")
		self.assertEqual(misuses, [], "use AccessControl().access_all/access_dev/is_premium in a function body")


if __name__ == "__main__" :
	unittest.main()
