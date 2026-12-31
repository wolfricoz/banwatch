"""Who sees which evidence.

Server moderators see evidence only where the ban itself is shown to other servers (the lookup's rule: not
hidden, approved, not soft-deleted, from a visible, active server), plus the evidence of their own server's live
bans. Banwatch staff see everything. Evidence of a ban about a minor stays staff-only, the origin server included.
"""
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from classes.access import AccessControl
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import (CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, REMOVAL,
                                                     ProofTransactions)
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.BanCheckVariables import AGE_REASON
from resources.bans import ban_status
from resources.bans.ban_status import APPROVED

ORIGIN = 395614061393477632
OTHER = 395614061393477633
USER = 7


class EvidenceVisibility(unittest.TestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		ServerTransactions().add(ORIGIN, "owner", "origin", 100, "invite")
		ServerTransactions().add(OTHER, "owner", "other", 100, "invite")
		self.bans = BanTransactions()
		self.proofs = ProofTransactions()
		self.ban_id = USER + ORIGIN

	def tearDown(self) :
		drop_bot_database()

	def ban(self, proof_status=PUBLIC, **flags) :
		self.bans.add(USER, ORIGIN, flags.pop("reason", "Spammed invites"), "staff",
		              status=flags.pop("status", APPROVED), approved_by="t")
		if flags :
			self.bans.update(self.ban_id, **flags)
		self.proofs.add(self.ban_id, USER, "proof", ["http://example.com/a.png"], status=proof_status)

	def seen(self, **kwargs) -> int :
		"""How many entries each way of asking returns; both must agree."""
		by_ban = len(self.proofs.get(ban_id=self.ban_id, **kwargs))
		by_user = len(self.proofs.get(user_id=USER, **kwargs))
		self.assertEqual(by_ban, by_user)
		return by_ban

	def assert_only_origin_and_staff(self) :
		self.assertEqual(self.seen(), 0)
		self.assertEqual(self.seen(guild_id=OTHER), 0)
		self.assertEqual(self.seen(guild_id=ORIGIN), 1)
		self.assertEqual(self.seen(staff=True), 1)

	# ============================================================
	def test_shared_ban_evidence_is_visible_to_every_server(self) :
		self.ban()
		self.assertEqual(self.seen(), 1)
		self.assertEqual(self.seen(guild_id=OTHER), 1)
		self.assertEqual(self.seen(guild_id=ORIGIN), 1)
		self.assertEqual(self.seen(staff=True), 1)

	def test_the_mark_decides_who_sees_evidence_of_a_shared_ban(self) :
		self.ban()
		proof_id = self.proofs.get(ban_id=self.ban_id, staff=True)[0].id
		for status, other, origin in ((PENDING, 0, 1), (PUBLIC, 1, 1), (CONFIDENTIAL, 0, 1), (HIDDEN, 0, 0), (REMOVAL, 0, 1)) :
			with self.subTest(status=status) :
				self.proofs._change(proof_id, self.proofs.get_one(proof_id).status, status=status)
				self.assertEqual(self.seen(), other)
				self.assertEqual(self.seen(guild_id=OTHER), other)
				self.assertEqual(self.seen(guild_id=ORIGIN), origin)
				self.assertEqual(self.seen(staff=True), 1)

	def test_new_evidence_is_not_shared_until_approved(self) :
		self.ban()
		self.assertEqual(self.proofs.add(self.ban_id, USER, "new", []).status, PENDING)
		self.assertEqual(self.seen(guild_id=OTHER), 1)
		self.assertEqual(self.seen(guild_id=ORIGIN), 2)

	def test_hidden_ban_evidence_is_for_origin_and_staff(self) :
		self.ban(status=ban_status.HIDDEN)
		self.assert_only_origin_and_staff()

	def test_unapproved_ban_evidence_is_for_origin_and_staff(self) :
		self.ban(status=ban_status.PENDING)
		self.assert_only_origin_and_staff()

	def test_soft_deleted_ban_evidence_is_staff_only(self) :
		self.ban()
		self.bans.delete_soft(self.ban_id)
		self.assertEqual(self.seen(), 0)
		self.assertEqual(self.seen(guild_id=OTHER), 0)
		self.assertEqual(self.seen(guild_id=ORIGIN), 0)
		self.assertEqual(self.seen(staff=True), 1)

	def test_hidden_or_inactive_server_evidence_is_for_origin_and_staff(self) :
		for change in ({"hidden" : True}, {"active" : False}) :
			with self.subTest(change=change) :
				self.ban()
				ServerTransactions().update(ORIGIN, **change)
				self.assert_only_origin_and_staff()
				ServerTransactions().update(ORIGIN, hidden=False, active=True)
				self.proofs.delete(self.proofs.get(ban_id=self.ban_id, staff=True)[0].id)

	def test_minors_evidence_stays_staff_only_for_the_origin_too(self) :
		self.ban(reason=AGE_REASON)
		self.assertEqual(self.seen(), 0)
		self.assertEqual(self.seen(guild_id=OTHER), 0)
		self.assertEqual(self.seen(guild_id=ORIGIN), 0)
		self.assertEqual(self.seen(staff=True), 1)

	def test_only_the_visible_entries_of_a_user_are_returned(self) :
		self.ban()
		self.bans.add(USER, OTHER, "Raided", "staff", status=APPROVED, approved_by="t")
		self.bans.set_status(USER + OTHER, ban_status.HIDDEN)
		self.proofs.add(USER + OTHER, USER, "hidden proof", [], status=PUBLIC)
		self.assertEqual([p.ban_id for p in self.proofs.get(user_id=USER)], [self.ban_id])
		self.assertEqual(len(self.proofs.get(user_id=USER, guild_id=OTHER)), 2)
		self.assertEqual(len(self.proofs.get(user_id=USER, staff=True)), 2)


class EvidenceCallers(unittest.IsolatedAsyncioTestCase) :
	"""Every path that shows evidence to a server moderator passes who is asking and from which server."""

	def interaction(self, guild_id=OTHER) :
		interaction = MagicMock()
		interaction.user.id = 1
		interaction.guild.id = guild_id
		return interaction

	async def test_evidence_commands_pass_staff_and_guild(self) :
		from modules import Evidence as module
		cog = module.Evidence(MagicMock())
		with patch.object(module, "AccessControl") as access, \
				patch.object(module, "ProofTransactions") as proofs, \
				patch.object(module, "EvidenceController") as controller, \
				patch.object(module, "Pagination") as pagination :
			access.return_value.sees_all_evidence.return_value = False
			controller.return_value.send_proof = AsyncMock()
			pagination.return_value.send_view = AsyncMock()
			user = MagicMock(id=USER)
			await module.Evidence.get.callback(cog, self.interaction(), user=user)
			await module.Evidence.get.callback(cog, self.interaction(), ban_id="5")
			await module.Evidence.manage.callback(cog, self.interaction(), user=user)
		calls = [c.kwargs for c in proofs.return_value.get.call_args_list]
		self.assertEqual(len(calls), 3)
		for kwargs in calls :
			self.assertEqual((kwargs["staff"], kwargs["guild_id"]), (False, OTHER))

	async def test_lookup_and_broadcast_buttons_pass_staff_and_guild(self) :
		from view.buttons import baninform, lookup
		for module, view, method in ((lookup, lookup.LookUp(), "get_user_id"),
		                             (baninform, baninform.BanInform(MagicMock()), "get_ban_id")) :
			with self.subTest(view=type(view).__name__), \
					patch.object(module, "AccessControl") as access, \
					patch.object(module, "ProofTransactions") as proofs, \
					patch.object(type(view), method, new=AsyncMock(return_value=5)), \
					patch.object(module, "EvidenceController", create=True) as controller, \
					patch.object(type(view), "send_proof", new=AsyncMock(), create=True) :
				access.return_value.sees_all_evidence.return_value = False
				controller.return_value.send_proof = AsyncMock()
				await view.evidence.callback(self.interaction())
				kwargs = proofs.return_value.get.call_args.kwargs
				self.assertEqual((kwargs["staff"], kwargs["guild_id"]), (False, OTHER))


class StaffElsewhere(unittest.TestCase) :
	"""Evidence is posted in the channel it is asked for in, so staff see everything only where that is private."""

	def test_only_the_support_server_and_dms_show_everything(self) :
		access = AccessControl()
		with patch.object(AccessControl, "access_all", return_value=True), patch.dict("os.environ", {"GUILD" : str(ORIGIN)}) :
			self.assertTrue(access.sees_all_evidence(MagicMock(guild=MagicMock(id=ORIGIN))))
			self.assertTrue(access.sees_all_evidence(MagicMock(guild=None)))
			self.assertFalse(access.sees_all_evidence(MagicMock(guild=MagicMock(id=OTHER))))
		with patch.object(AccessControl, "access_all", return_value=False) :
			self.assertFalse(access.sees_all_evidence(MagicMock(guild=None)))


if __name__ == "__main__" :
	unittest.main()
