"""Tests for the approval audit trail: Bans.approved_by / approved_at (compliance/04-dpia.md, action 2).

The rule lives in BanTransactions: the approver and time are recorded when a ban leaves the review queue
(approved False -> True), kept when an approved ban is approved again (a verification, a re-add), and
cleared when it goes back into the queue (evidence submitted after Inform Server). The controller tests
check that the approval paths actually hand an approver down.
"""
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from classes.bans import Bans as BanController
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED, HIDDEN, PENDING, VERIFIED


class ApprovalTrail(unittest.TestCase) :
	guild_id = 395614061393477632
	user_id = 188647277181665280

	def setUp(self) :
		create_bot_database()
		ServerTransactions().add(self.guild_id, "owner", "server_name", 100, "invite")
		self.bans = BanTransactions()
		self.ban_id = self.user_id + self.guild_id

	def tearDown(self) :
		drop_bot_database()

	def _reload(self) :
		return self.bans.get(self.ban_id, override=True)

	# ============================================================
	def test_a_pending_ban_has_no_approver(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		ban = self._reload()
		self.assertIsNone(ban.approved_by)
		self.assertIsNone(ban.approved_at)

	def test_adding_an_approved_ban_records_the_approver(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff", status=APPROVED, approved_by="mod (1)")
		ban = self._reload()
		self.assertEqual(ban.approved_by, "mod (1)")
		self.assertIsNotNone(ban.approved_at)

	def test_leaving_the_queue_records_the_approver(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		self.bans.set_status(self.ban_id, HIDDEN, changed_by="staffer (2)")
		ban = self._reload()
		self.assertEqual(ban.approved_by, "staffer (2)")
		self.assertIsNotNone(ban.approved_at)

	def test_approving_again_keeps_the_first_decision(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		self.bans.set_status(self.ban_id, APPROVED, changed_by="first (1)")
		first_at = self._reload().approved_at
		# A later verification or re-add of an approved ban is not a new approval.
		self.bans.set_status(self.ban_id, VERIFIED, changed_by="second (2)")
		self.bans.add(self.user_id, self.guild_id, "reason", "staff", status=APPROVED, approved_by="third (3)")
		ban = self._reload()
		self.assertEqual(ban.approved_by, "first (1)")
		self.assertEqual(ban.approved_at, first_at)

	def test_returning_to_the_queue_clears_the_approver(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		self.bans.set_status(self.ban_id, HIDDEN, changed_by="staffer (2)")
		# Evidence submitted after Inform Server puts the ban back in the queue.
		self.bans.set_status(self.ban_id, PENDING)
		ban = self._reload()
		self.assertIsNone(ban.approved_by)
		self.assertIsNone(ban.approved_at)
		# ...and the next decision is recorded afresh.
		self.bans.set_status(self.ban_id, APPROVED, changed_by="reviewer (3)")
		self.assertEqual(self._reload().approved_by, "reviewer (3)")

	def test_an_approval_without_an_approver_is_recorded_as_unknown(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		with self.assertLogs(level=logging.WARNING) as logs :
			self.bans.set_status(self.ban_id, APPROVED)
		self.assertEqual(self._reload().approved_by, "unknown")
		self.assertTrue(any("without an approver" in line for line in logs.output))

	def test_update_log_line_names_fields_but_not_the_reason(self) :
		self.bans.add(self.user_id, self.guild_id, "reason", "staff")
		with self.assertLogs(level=logging.INFO) as logs :
			self.bans.update(self.ban_id, reason="a very specific allegation", edited_by="System")
		self.assertTrue(any("reason" in line for line in logs.output), "the field name is still logged")
		self.assertFalse(any("very specific allegation" in line for line in logs.output))


class ApproverLabel(unittest.TestCase) :
	def test_label_has_name_and_id(self) :
		user = MagicMock(id=42)
		user.name = "staffer"
		self.assertEqual(BanTransactions.approver(user), "staffer (42)")
		self.assertEqual(BanTransactions.approver(user, via="/staff approve_pending"),
		                 "staffer (42) via /staff approve_pending")


class ControllerPassesTheApprover(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		# The queue is mocked, so anything handed to it would never be awaited: stub those coroutines.
		# A plain MagicMock: patch() would make inform_user an AsyncMock whose coroutine is never awaited.
		for target in ("classes.bans.queue", "classes.bans.inform_user") :
			patcher = patch(target, new=MagicMock())
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = patch.object(BanController, "send_to_ban_channel", new=MagicMock())
		patcher.start()
		self.addCleanup(patcher.stop)
		# check_guilds reads the stored status; these bans are pending.
		patcher = patch.object(BanController, "status_of", return_value=PENDING)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.change = patch("classes.bans.BanTransactions")
		transactions = self.change.start()
		transactions.approver = BanTransactions.approver
		self.change_mock = transactions.return_value.set_status
		self.addCleanup(self.change.stop)

	async def _check_guilds(self, **kwargs) :
		bot = MagicMock(guilds=[])
		await BanController().check_guilds(kwargs.pop("interaction", None), bot, MagicMock(id=1), MagicMock(), MagicMock(),
		                                   99, **kwargs)
		return self.change_mock.call_args.args[2]

	async def test_check_guilds_uses_the_button_presser(self) :
		interaction = MagicMock()
		interaction.user.name = "moderator"
		interaction.user.id = 7
		interaction.message.delete = AsyncMock()
		self.assertEqual(await self._check_guilds(interaction=interaction), "moderator (7)")

	async def test_an_explicit_approver_wins(self) :
		self.assertEqual(await self._check_guilds(approved_by="system: ban sweep"), "system: ban sweep")
