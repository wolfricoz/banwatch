"""Tests for the minors policy (compliance/04-dpia.md, risk 5.6).

A ban about a credibly under-18 user is either an age ban (reason reduced to the catalogue's age reason) or a
serious-harm record (reason kept, verified only). Both are kept 2 years, a serious-harm record renewable once for
2 more; their evidence is shown to Banwatch staff only; and the origin server is never told why one was removed.
"""
import importlib.util
import logging
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from classes.ban import retention
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.BanCheckVariables import AGE_REASON, MINOR_AGE, MINOR_SERIOUS
from resources.bans.ban_status import APPROVED, HIDDEN, VERIFIED

GUILD = 395614061393477632
CREATED = datetime(2025, 3, 10, tzinfo=timezone.utc)
NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
MIGRATION = os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions",
                         "a8d3f6c1e5b2_add_minor_status_to_bans.py")


def row(minor_status=None, status=APPROVED, renewed_at=None, created=CREATED, ban_id=1) :
	return SimpleNamespace(ban_id=ban_id, uid=ban_id, gid=GUILD, created_at=created, status=status,
	                       status_changed_at=None, previous_status=None, renewed_at=renewed_at, message=None, minor_status=minor_status)


class Lifetimes(unittest.TestCase) :
	def test_minors_get_two_years(self) :
		cases = [
			(row(MINOR_AGE), "minor (age ban)", datetime(2027, 3, 10, tzinfo=timezone.utc)),
			(row(MINOR_SERIOUS, status=VERIFIED), "minor (serious harm)", datetime(2027, 3, 10, tzinfo=timezone.utc)),
			(row(MINOR_SERIOUS, status=VERIFIED, renewed_at=NOW), "minor (serious harm) (renewed)",
			 datetime(2029, 3, 10, tzinfo=timezone.utc)),
			# An age ban is never extended, even if a renewal was somehow recorded.
			(row(MINOR_AGE, status=VERIFIED, renewed_at=NOW), "minor (age ban)", datetime(2027, 3, 10, tzinfo=timezone.utc)),
			# Hidden still wins: 90 days.
			(row(MINOR_AGE, status=HIDDEN), "hidden", datetime(2025, 6, 8, tzinfo=timezone.utc)),
		]
		for ban, category, expires in cases :
			with self.subTest(category=category) :
				expiry = retention.expiry_of(ban)
				self.assertEqual((expiry.category, expiry.expires_at), (category, expires))

	def test_heads_up_skips_age_bans(self) :
		almost = datetime(2027, 3, 1, tzinfo=timezone.utc)
		rows = [row(MINOR_AGE, status=VERIFIED, ban_id=1), row(MINOR_SERIOUS, status=VERIFIED, ban_id=2),
		        row(MINOR_SERIOUS, status=VERIFIED, renewed_at=NOW, ban_id=3)]
		self.assertEqual([e.ban_id for e in retention.expiring_soon(rows, almost)], [2])

	def test_the_migration_marks_the_same_age_reason(self) :
		spec = importlib.util.spec_from_file_location("minor_migration", MIGRATION)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		self.assertEqual(module.AGE_REASON, AGE_REASON)


class DatabaseBacked(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		ServerTransactions().add(GUILD, "owner", "server", 100, "invite")
		self.bans = BanTransactions()
		self.bans.add(1, GUILD, AGE_REASON, "staff", status=APPROVED, approved_by="t")
		self.bans.add(2, GUILD, "Threatened to share a member's address", "staff", status=VERIFIED, approved_by="t")
		self.bans.add(3, GUILD, "Spammed invites", "staff", status=APPROVED, approved_by="t")

	def tearDown(self) :
		drop_bot_database()

	def test_age_reason_bans_are_marked_automatically(self) :
		self.assertEqual(self.bans.get(1 + GUILD, override=True).minor_status, MINOR_AGE)
		self.assertIsNone(self.bans.get(3 + GUILD, override=True).minor_status)
		self.bans.update(3 + GUILD, reason=AGE_REASON)
		self.assertEqual(self.bans.get(3 + GUILD, override=True).minor_status, MINOR_AGE)

	def test_renewal_rules(self) :
		self.assertEqual(self.bans.renew(1 + GUILD, "x", "age ban"), "age bans cannot be renewed")
		self.bans.update(2 + GUILD, minor_status=MINOR_SERIOUS)
		self.assertIsNone(self.bans.renew(2 + GUILD, "staffer (5)", "Still threatening members elsewhere"))
		ban = self.bans.get(2 + GUILD, override=True)
		self.assertEqual(retention.expiry_of(ban).category, "minor (serious harm) (renewed)")
		self.assertEqual(self.bans.renew(2 + GUILD, "x", "again"), "this ban has already been renewed once")

	def test_retention_rows_carry_minor_status(self) :
		statuses = {r.ban_id : r.minor_status for r in self.bans.get_retention_rows()}
		self.assertEqual(statuses, {1 + GUILD : MINOR_AGE, 2 + GUILD : None, 3 + GUILD : None})

	def test_minors_evidence_is_staff_only(self) :
		proofs = ProofTransactions()
		proofs.add(1 + GUILD, 1, "age proof", ["http://example.com/a.png"], status="public")
		proofs.add(3 + GUILD, 3, "spam proof", ["http://example.com/b.png"], status="public")
		self.assertEqual(proofs.get(ban_id=1 + GUILD), [])
		self.assertEqual(len(proofs.get(ban_id=1 + GUILD, staff=True)), 1)
		self.assertEqual(len(proofs.get(ban_id=3 + GUILD)), 1)
		self.assertEqual(proofs.get(user_id=1), [])
		self.assertEqual(len(proofs.get(user_id=1, staff=True)), 1)

	async def test_an_expired_minor_record_is_removed_without_a_reason(self) :
		with patch("classes.bans.Bans.revoke_bans", new=AsyncMock()), \
				patch.object(retention.staffcopies, "delete_copies", new=AsyncMock()), \
				patch.object(retention, "_notify_origin", new=AsyncMock()) as notify :
			self.assertTrue(await retention.remove_ban(MagicMock(), 1 + GUILD, retention.EXPIRED, "2 years"))
		self.assertIsNone(notify.await_args.args[-1])

	async def test_an_expired_minor_record_shows_no_type_or_period(self) :
		with patch("classes.bans.Bans.revoke_bans", new=AsyncMock()) as revoke, 				patch.object(retention.staffcopies, "delete_copies", new=AsyncMock()) :
			removal = await retention.remove_ban(MagicMock(), 1 + GUILD, retention.EXPIRED, "2 years", "minor (age ban)",
			                                     notify=False)
		self.assertEqual((removal.ban_type, removal.period, removal.expired_on), (None, None, None))
		self.assertNotIn("2 years", revoke.await_args.args[-1])

	async def test_the_generic_notice_names_no_reason(self) :
		channel = MagicMock(send=AsyncMock())
		bot = MagicMock()
		with patch("classes.ban.retention.ConfigData") as config :
			config.return_value.get_channel = AsyncMock(return_value=channel)
			await retention._notify_origin(bot, GUILD, 7, 8, None)
		text = channel.send.await_args.args[0]
		self.assertIn("was removed from BanWatch. Other servers", text)
		self.assertNotIn("18", text)


if __name__ == "__main__" :
	unittest.main()
