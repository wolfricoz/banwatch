"""Tests for opting out of pre-BanWatch bans: classes/ban/prebanwatch.py, the sweep, retention and the join question."""
import logging
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from sqlalchemy import delete, select, update

from classes.ban import prebanwatch, retention
from classes.ban.prebanwatch import OPT_OUT
from classes.bans import Bans
from classes.configdata import ConfigData
from data.config.mappings import IMPORT_PREBANWATCH
from database.current import Bans as BanRow, BanStatusHistory, BanSuppressions, Proof, create_bot_database, drop_bot_database
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions
from resources.bans import ban_status
from resources.bans.ban_status import APPROVED, AWAITING_EVIDENCE, DISPUTED, HIDDEN, LIFTED, PENDING, REJECTED, VERIFIED
from view.v2.OnboardingLayout import OnboardingLayout

GUILD = 400000000000000001
OTHER = 500000000000000001
STAFF = "mod (1)"


class _Iter :
	"""An async iterator that can be called like guild.bans() and guild.audit_logs()."""

	def __init__(self, entries) :
		self.entries = entries

	def __call__(self, **kwargs) :
		return self._iterate()

	async def _iterate(self) :
		for entry in self.entries :
			yield entry


class Case(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ConfigData().reload()
		self.addCleanup(ConfigData().reload)
		for gid in (GUILD, OTHER) :
			ServerTransactions().add(gid, "owner", "Origin", 100, "invite")
		self.bans = BanTransactions()
		self.guild = self.make_guild()
		self.user = SimpleNamespace(id=1, name="mod", mention="<@1>")
		self.queue = MagicMock()
		self.queued = []
		self.queue.return_value.add.side_effect = lambda task, *a, **k : self.queued.append(task)
		self.addCleanup(lambda : [task.close() for task in self.queued])
		patcher = patch("classes.ban.prebanwatch.queue", self.queue)
		patcher.start()
		self.addCleanup(patcher.stop)

	@staticmethod
	def make_guild(banned=(), since_join=()) :
		guild = MagicMock(id=GUILD)
		guild.name = "Origin"
		guild.me.joined_at = datetime.now(tz=timezone.utc) - timedelta(days=100)
		guild.me.guild_permissions.ban_members = True
		guild.bans = _Iter([SimpleNamespace(user=SimpleNamespace(id=uid, bot=False), reason="raiding the server") for uid in banned])
		guild.audit_logs = _Iter([SimpleNamespace(target=SimpleNamespace(id=uid)) for uid in since_join])
		return guild

	def add(self, uid, status=APPROVED, by=ban_status.SWEEP, message=None, gid=GUILD, history=True) :
		self.bans.add(uid, gid, "Spammed invites", "x", status=status, approved_by=by)
		if message :
			self.bans.update(uid + gid, message=message)
		if not history :
			with self.bans.createsession() as session :
				session.execute(delete(BanStatusHistory).where(BanStatusHistory.ban_id == uid + gid))
				self.bans.commit(session)

	def status(self, uid, gid=GUILD) :
		ban = self.bans.get(uid + gid, override=True)
		return ban.status if ban else None

	def flags(self) :
		return {ban_id - GUILD for ban_id in SuppressionTransactions().get_ids_for_guild(GUILD)}

	async def run_queue(self) :
		"""Runs the queued removals, without Discord. Returns the mocks of the two copy deletions."""
		removals = [task for task in self.queued if task.__name__ == "_remove_flagged"]
		self.queued = [task for task in self.queued if task not in removals]
		with patch.object(Bans, "revoke_bans", new=AsyncMock()) as revoke, \
				patch.object(retention.staffcopies, "delete_copies", new=AsyncMock()) as staff, \
				patch.object(retention, "_notify_origin", new=AsyncMock()) as notice :
			for task in removals :
				await task
		notice.assert_not_called()
		return revoke, staff

	async def choose(self, import_bans) :
		return await prebanwatch.set_choice(MagicMock(), self.guild, self.user, import_bans)


class Choice(Case) :
	async def test_default_is_to_import(self) :
		self.assertFalse(prebanwatch.opted_out(GUILD))
		await self.choose(False)
		self.assertTrue(prebanwatch.opted_out(GUILD))
		self.assertFalse(prebanwatch.opted_out(OTHER))
		await self.choose(True)
		self.assertFalse(prebanwatch.opted_out(GUILD))

	async def test_opting_out_deletes_and_flags_only_imported_bans(self) :
		self.add(1, message=11)
		self.add(2, PENDING)
		self.add(3, VERIFIED, history=False)  # from before the history, never broadcast
		self.add(4, by=STAFF, message=14)  # shared by the server
		self.add(5, by=STAFF, message=15, history=False)
		self.add(6, PENDING, by=STAFF)
		self.add(7)  # the audit log shows it was made after BanWatch joined
		self.add(1, gid=OTHER)
		self.add(9)
		self.bans.delete_soft(9 + GUILD)
		self.guild = self.make_guild(since_join=[7])
		message = await self.choose(False)
		await self.run_queue()
		self.assertEqual({uid : self.status(uid) for uid in (1, 2, 3, 4, 5, 6, 7, 9)},
		                 {1 : None, 2 : None, 3 : None, 4 : APPROVED, 5 : APPROVED, 6 : PENDING, 7 : APPROVED, 9 : LIFTED})
		self.assertEqual(self.flags(), {1, 2, 3})
		self.assertEqual(self.status(1, OTHER), APPROVED)
		self.assertIn("3 that were already imported", message)

	async def test_opting_out_and_in_cannot_undo_a_decision(self) :
		kept = {1 : HIDDEN, 2 : REJECTED, 3 : DISPUTED, 4 : AWAITING_EVIDENCE}
		for uid, status in kept.items() :
			self.add(uid, status)
		await self.choose(False)
		await self.choose(True)
		self.assertEqual({uid : self.status(uid) for uid in kept}, kept)
		self.assertEqual(self.flags(), set())

	async def test_the_evidence_goes_too(self) :
		self.add(1)
		with self.bans.createsession() as session :
			session.add(Proof(ban_id=1 + GUILD, uid=1, proof="secret", attachments="[]"))
			self.bans.commit(session)
		await self.choose(False)
		with self.bans.createsession() as session :
			self.assertEqual(session.scalars(select(Proof)).all(), [])

	async def test_opting_back_in_clears_only_its_own_flags(self) :
		self.add(1)
		SuppressionTransactions().add(5 + GUILD, GUILD, "erasure")
		await self.choose(False)
		self.assertEqual(self.flags(), {1, 5})
		message = await self.choose(True)
		self.assertEqual(self.flags(), {5})
		self.assertIn("includes 1 removed", message)

	async def test_posted_copies_go_without_a_message(self) :
		self.add(1, message=11)  # only BanWatch's own copy
		self.add(2, message=12)
		BanMessageTransactions().add_ban_message(2 + GUILD, OTHER, 99)
		self.add(3, PENDING)
		StaffChannelMessageTransactions().add(3 + GUILD, 7, 8)  # in the review queue
		self.add(4)
		await self.choose(False)
		self.assertIsNone(self.status(4))
		revoke, staff = await self.run_queue()
		self.assertEqual(sorted(call.args[1 :] for call in revoke.call_args_list), [(uid + GUILD, None) for uid in (1, 2, 3)])
		self.assertEqual(sorted([call.args[1 :] for call in staff.call_args_list], key=lambda args : args[0]),
		                 [(1 + GUILD, 11), (2 + GUILD, 12), (3 + GUILD, None)])
		self.assertEqual([self.status(uid) for uid in (1, 2, 3)], [None] * 3)

	async def test_opting_back_in_stops_removals_that_still_wait(self) :
		self.add(1, message=11)
		await self.choose(False)
		await self.choose(True)
		await self.run_queue()
		self.assertEqual(self.status(1), APPROVED)


class Sweep(Case) :
	async def sweep(self, since_join=()) :
		self.guild = self.make_guild(banned=[1, 2, 3], since_join=since_join)
		with patch("classes.bans.resolve_ban_channel", new=AsyncMock(return_value=MagicMock())), \
				patch("classes.ban.BanChecker.BanChecker") as checker :
			checker.return_value.run = AsyncMock()
			checker.return_value.evaluate_ban = AsyncMock()
			await Bans().check_guild_bans(MagicMock(), self.guild)
		return [c.args[1].user.id for c in checker.call_args_list]

	async def test_everything_is_imported_by_default(self) :
		self.assertEqual(await self.sweep(), [1, 2, 3])

	async def test_opted_out_only_adds_bans_made_since_the_join(self) :
		await self.choose(False)
		self.assertEqual(await self.sweep(since_join=[2]), [2])

	async def test_a_known_ban_is_kept_while_opted_out(self) :
		self.add(1, by=STAFF)
		await self.choose(False)
		await self.sweep()
		self.assertEqual(self.status(1), APPROVED)

	async def test_opting_back_in_fetches_the_deleted_bans_again(self) :
		self.add(1)
		self.add(2, PENDING)
		await self.choose(False)
		self.assertEqual(await self.sweep(), [])
		self.assertEqual(self.flags(), {1, 2})
		await self.choose(True)
		self.assertEqual(await self.sweep(), [1, 2, 3])

	def set_date(self, uid, date) :
		with self.bans.createsession() as session :
			session.execute(update(BanRow).where(BanRow.ban_id == uid + GUILD).values(created_at=date))
			self.bans.commit(session)

	def date(self, uid) :
		return self.bans.get(uid + GUILD, override=True).created_at.replace(tzinfo=None)

	async def test_a_returning_ban_gets_its_original_date_back_once(self) :
		old = datetime(2025, 3, 4, 5, 6, 7)
		for uid, message in ((1, None), (2, 12)) :  # deleted at once, and through the queue
			self.add(uid, message=message)
			self.set_date(uid, old)
		await self.choose(False)
		await self.run_queue()
		await self.choose(True)
		await self.sweep()  # marks what is left; the checker is mocked, so nothing is stored yet
		for uid in (1, 2) :
			self.add(uid)
			self.assertEqual(self.date(uid), old)
		self.assertEqual(SuppressionTransactions().get_ids_for_guild(GUILD, returning=True), set())
		# Banned again later: a new ban, with its own date.
		self.bans.delete_permanent(1 + GUILD)
		self.add(1)
		self.assertGreater(self.date(1), old)

	async def test_changing_the_choice_twice_before_a_sweep_keeps_the_date(self) :
		old = datetime(2025, 3, 4, 5, 6, 7)
		self.add(1)
		self.set_date(1, old)
		for choice in (False, True, False, True) :
			await self.choose(choice)
		self.add(1)
		self.assertEqual(self.date(1), old)

	async def test_a_returning_ban_lifted_meanwhile_leaves_nothing(self) :
		self.add(9)
		await self.choose(False)
		await self.choose(True)
		await self.sweep()  # user 9 is not on the ban list
		self.assertEqual(SuppressionTransactions().get_ids_for_guild(GUILD, returning=True), set())

	async def test_other_removals_store_no_date(self) :
		self.add(1)
		await self.choose(False)
		SuppressionTransactions().add(1 + GUILD, GUILD, "erasure")
		with self.bans.createsession() as session :
			self.assertIsNone(session.scalar(select(BanSuppressions)).original_created_at)

	async def test_the_sweep_clears_flags_left_after_opting_in(self) :
		SuppressionTransactions().add_bulk({1 + GUILD : None}, GUILD, OPT_OUT)
		SuppressionTransactions().add(2 + GUILD, GUILD, "erasure")
		self.assertEqual(await self.sweep(), [1, 3])

	async def test_the_sweep_finishes_a_removal_a_restart_cut_short(self) :
		self.add(1, message=11)
		await self.choose(False)
		for task in self.queued :
			task.close()
		self.queued = []
		self.assertEqual(await self.sweep(), [])
		await self.run_queue()
		self.assertIsNone(self.status(1))


class JoinQuestion(Case) :
	def interaction(self, manage_guild=True) :
		interaction = MagicMock(guild=self.guild)
		interaction.user = MagicMock(id=1, mention="<@1>")
		interaction.user.guild_permissions.manage_guild = manage_guild
		interaction.response.defer = AsyncMock()
		interaction.response.send_message = AsyncMock()
		interaction.followup.send = AsyncMock()
		return interaction

	async def press(self, custom_id, interaction) :
		view = OnboardingLayout()
		button = next(item for item in view.walk_children() if getattr(item, "custom_id", None) == custom_id)
		await button.callback(interaction)

	async def test_the_welcome_asks_before_the_setup_buttons(self) :
		view = OnboardingLayout()
		self.assertTrue(view.is_persistent())
		ids = [item.custom_id for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.custom_id]
		self.assertEqual(ids[:3], ["onboarding_import_prebanwatch", "onboarding_skip_prebanwatch",
		                           "onboarding_automatic_setup"])

	async def test_the_buttons_save_the_choice_privately(self) :
		interaction = self.interaction()
		await self.press("onboarding_skip_prebanwatch", interaction)
		self.assertTrue(prebanwatch.opted_out(GUILD))
		self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
		await self.press("onboarding_import_prebanwatch", interaction)
		self.assertFalse(prebanwatch.opted_out(GUILD))

	async def test_manage_server_is_needed(self) :
		await self.press("onboarding_skip_prebanwatch", self.interaction(manage_guild=False))
		self.assertFalse(prebanwatch.opted_out(GUILD))
		self.assertNotIn(IMPORT_PREBANWATCH.upper(), ConfigData().get_guild(GUILD))


if __name__ == "__main__" :
	unittest.main()
