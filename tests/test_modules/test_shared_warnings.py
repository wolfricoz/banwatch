"""Tests for shared warnings: whose warnings a server can read, and that it can only read them."""
from unittest.mock import AsyncMock, MagicMock, patch

from classes.access import AccessControl
from classes.warnings import shared
from database.current import Warnings
from database.transactions.ConfigTransactions import ConfigTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.WarningTransactions import WarningTransactions
from modules.Warnings import Warnings as WarningCommands
from test_server_group import ALPHA, BETA, MAIN, OTHER, USER, GroupCase
from view.v2.WarningManager import WarningManager


class SharedCase(GroupCase) :
	def setUp(self) :
		super().setUp()
		for guild_id in (ALPHA, BETA, OTHER) :
			ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		self.premium = {MAIN, OTHER}
		patcher = patch.object(AccessControl, "is_premium", side_effect=lambda guild_id : guild_id in self.premium)
		patcher.start()
		self.addCleanup(patcher.stop)
		ConfigTransactions().toggle_add(MAIN, shared.KEY, True)
		ConfigTransactions().toggle_add(OTHER, shared.KEY, True)
		for guild_id, reason in ((MAIN, "Main warning"), (OTHER, "Stranger's warning"), (ALPHA, "Own warning")) :
			self.warn(guild_id, reason)

	@staticmethod
	def warn(guild_id, reason) :
		with WarningTransactions().createsession() as session :
			session.add(Warnings(user_id=USER.id, guild_id=guild_id, reason=reason))
			session.commit()

	def seen_from(self, guild) :
		return [(name, [w.reason for w in found]) for name, found in shared.warnings_elsewhere(self.bot, guild, USER.id)]


class Reading(SharedCase) :
	def test_only_warnings_of_the_same_owner_are_shared(self) :
		self.assertEqual(self.seen_from(self.alpha), [("Main", ["Main warning"])])
		self.assertEqual(self.seen_from(self.other), [])

	def test_a_server_that_does_not_share_stays_private(self) :
		self.assertEqual(self.seen_from(self.main), [])

	def test_sharing_stops_with_the_setting_the_group_and_premium(self) :
		self.exclude(ALPHA)
		self.assertEqual(self.seen_from(self.alpha), [])
		self.assertEqual(len(self.seen_from(self.beta)), 1)
		self.premium.clear()
		self.assertEqual(self.seen_from(self.beta), [])
		self.premium.add(MAIN)
		ConfigTransactions().toggle_add(MAIN, shared.KEY, False)
		self.assertEqual(self.seen_from(self.beta), [])

	def test_the_summary_counts_per_server(self) :
		self.warn(MAIN, "Another")
		self.assertEqual(shared.summary(shared.warnings_elsewhere(self.bot, self.alpha, USER.id)),
		                 "2 warnings in this owner's other servers: Main (2)")


class Managing(SharedCase) :
	def setUp(self) :
		super().setUp()
		self.interaction = MagicMock(guild=self.alpha, client=self.bot)
		self.interaction.response.edit_message = AsyncMock()

	def view(self) :
		own = WarningTransactions().get_all(USER.id, ALPHA)
		return WarningManager(MagicMock(id=USER.id, global_name="user"), own,
		                      shared.warnings_elsewhere(self.bot, self.alpha, USER.id))

	async def test_a_shared_warning_can_be_read_but_not_changed(self) :
		view = self.view()
		self.assertFalse(view.delete_btn.disabled)
		await view.next_page_callback(self.interaction)
		self.assertIn("**From:** Main", view.get_display_content())
		self.assertTrue(all(b.disabled for b in (view.add_evidence_btn, view.view_evidence_btn, view.delete_btn, view.ban_btn)))
		with patch("view.v2.WarningManager.send_response", new=AsyncMock()) :
			await view.delete_warning_callback(self.interaction)
		self.assertEqual(WarningTransactions().count_warnings(USER.id, MAIN), 1)

	async def test_deleting_the_last_own_warning_leaves_the_shared_ones(self) :
		view = self.view()
		with patch("view.v2.WarningManager.send_message", new=AsyncMock()) :
			await view.delete_warning_callback(self.interaction)
		self.assertEqual(WarningTransactions().count_warnings(USER.id, ALPHA), 0)
		self.assertIn("Main warning", view.get_display_content())
		self.assertTrue(view.delete_btn.disabled)

	async def test_the_buttons_need_the_moderators_permissions(self) :
		view = self.view()
		self.interaction.permissions.manage_messages = False
		with patch("view.v2.WarningManager.send_response", new=AsyncMock()) as reply :
			self.assertFalse(await view.interaction_check(self.interaction))
			self.interaction.permissions.manage_messages = True
			self.assertTrue(await view.interaction_check(self.interaction))
			self.interaction.permissions.ban_members = False
			await view.ban_user_callback(self.interaction)
		self.assertIn("Ban Members", reply.await_args.args[1])

	async def test_the_command_shows_shared_warnings_only_to_the_moderator(self) :
		with patch("modules.Warnings.send_response", new=AsyncMock()) as reply :
			self.interaction.guild = self.beta
			await WarningCommands.manage.callback(MagicMock(), self.interaction, USER_MOCK)
			self.assertTrue(reply.await_args.kwargs["ephemeral"])
			self.interaction.guild = self.main
			await WarningCommands.manage.callback(MagicMock(), self.interaction, USER_MOCK)
			self.assertFalse(reply.await_args.kwargs["ephemeral"])


USER_MOCK = MagicMock(id=USER.id, global_name="user")
