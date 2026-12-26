"""Tests for the ban status and its history: resources/bans/ban_status.py and BanTransactions.set_status().

Every change of status is stamped and recorded, the old approved/verified/hidden columns follow, a concealed ban goes
back to what it was when it is unhidden, and the history is deleted with the ban and never holds a reason.
"""
import logging
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from database.current import BanStatusHistory, create_bot_database, drop_bot_database
from database.transactions.BanReportTransactions import BanReportTransactions, REVIEW, WAITING
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans import ban_status
from resources.bans.ban_status import (APPROVED, AWAITING_EVIDENCE, CONCEALED, DISPUTED, HIDDEN, LABELS, LIFTED, PENDING,
                                       REJECTED, RESTORABLE, SHARED, STATUSES, VERIFIED)

GUILD = 400000000000000001
USER = 200000000000000002
BAN_ID = USER + GUILD


class StatusList(unittest.TestCase) :
	def test_every_status_is_in_exactly_one_group(self) :
		self.assertEqual(sorted([*RESTORABLE, *CONCEALED, LIFTED]), sorted(STATUSES))
		self.assertLessEqual(set(SHARED), set(RESTORABLE))
		self.assertEqual(set(LABELS), set(STATUSES))
		self.assertLessEqual(max(map(len, STATUSES)), 32)  # the column

	def test_the_old_flags_agree_with_who_sees_the_ban(self) :
		for status in STATUSES :
			if status == LIFTED :
				continue
			with self.subTest(status=status) :
				flags = ban_status.legacy_flags(status)
				self.assertEqual(flags["approved"] and not flags["hidden"], status in SHARED)


class DatabaseCase(unittest.TestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ServerTransactions().add(GUILD, "owner", "Origin", 100, "invite")
		self.bans = BanTransactions()

	def add(self, status=PENDING, uid=USER) :
		return self.bans.add(uid, GUILD, "Spammed invites", "mod (1)", status=status, approved_by="t")

	def ban(self) :
		return self.bans.get(BAN_ID, override=True)

	def steps(self) :
		return [(row.old_status, row.new_status) for row in self.bans.get_history(BAN_ID)]


class SetStatus(DatabaseCase) :
	def test_a_new_ban_starts_its_history(self) :
		self.add()
		self.assertEqual(self.steps(), [(None, PENDING)])
		self.assertIsNotNone(self.ban().status_changed_at)

	def test_a_change_is_stamped_and_recorded(self) :
		self.add()
		before = datetime.now(tz=timezone.utc) - timedelta(seconds=5)
		ban = self.bans.set_status(BAN_ID, VERIFIED, "staffer (2)", ban_status.DECIDED)
		self.assertEqual((ban.status, ban.approved, ban.verified, ban.hidden), (VERIFIED, True, True, False))
		self.assertGreaterEqual(ban.status_changed_at.replace(tzinfo=timezone.utc), before)
		row = self.bans.get_history(BAN_ID)[-1]
		self.assertEqual((row.old_status, row.new_status, row.changed_by, row.source, row.reason_code),
		                 (PENDING, VERIFIED, "staffer (2)", "bot", "decided"))
		self.assertEqual(row.changed_at, ban.status_changed_at)

	def test_the_same_status_changes_nothing(self) :
		self.add(APPROVED)
		before = self.ban().status_changed_at
		self.bans.set_status(BAN_ID, APPROVED, "someone (3)")
		self.assertEqual((self.ban().status_changed_at, len(self.steps())), (before, 1))

	def test_an_unknown_status_is_refused(self) :
		self.add()
		with self.assertRaises(ValueError) :
			self.bans.set_status(BAN_ID, "banned")
		with self.assertRaises(ValueError) :
			self.add("banned", uid=5)

	def test_a_missing_or_lifted_ban_is_left_alone(self) :
		self.assertIsNone(self.bans.set_status(BAN_ID, HIDDEN))
		self.add(VERIFIED)
		self.assertTrue(self.bans.delete_soft(BAN_ID, "system: test"))
		self.assertFalse(self.bans.delete_soft(BAN_ID))
		self.assertIsNone(self.bans.set_status(BAN_ID, APPROVED, "x (1)"))
		self.assertIsNone(self.bans.unhide(BAN_ID))
		ban = self.ban()
		self.assertEqual((ban.status, ban.verified), (LIFTED, True))
		self.assertIsNotNone(ban.deleted_at)
		self.assertEqual(self.steps(), [(None, VERIFIED), (VERIFIED, LIFTED)])

	def test_the_decision_on_a_dispute_records_who_took_it(self) :
		self.add(APPROVED)
		self.bans.set_status(BAN_ID, DISPUTED, "system: report")
		self.assertEqual(self.ban().approved_by, "t")
		self.bans.set_status(BAN_ID, REJECTED, "staffer (2)")
		self.assertEqual(self.ban().approved_by, "staffer (2)")

	def test_the_bulk_versions_record_every_ban(self) :
		self.add(APPROVED)
		self.add(DISPUTED, uid=5)
		ids = [BAN_ID, 5 + GUILD]
		self.assertEqual(self.bans.hide_bulk(ids, changed_by="staffer (2)"), 1)  # a disputed ban is hidden already
		self.assertEqual(self.bans.get(5 + GUILD, override=True).status, DISPUTED)
		self.assertEqual(self.bans.delete_soft_bulk(ids), 2)
		self.assertEqual(self.bans.delete_soft_bulk(ids), 0)
		self.assertEqual(self.steps(), [(None, APPROVED), (APPROVED, HIDDEN), (HIDDEN, LIFTED)])
		self.assertIsNotNone(self.ban().deleted_at)

	def test_the_history_goes_with_the_ban(self) :
		self.add()
		self.bans.delete_permanent(BAN_ID, reason="test")
		with self.bans.createsession() as session :
			self.assertEqual(session.scalar(select(func.count(BanStatusHistory.id))), 0)


class Unhide(DatabaseCase) :
	def test_every_concealed_ban_gets_its_status_back(self) :
		for status in RESTORABLE :
			for concealed in CONCEALED :
				with self.subTest(status=status, concealed=concealed) :
					self.add(status)
					self.bans.set_status(BAN_ID, concealed, "x (1)")
					self.assertEqual(self.bans.unhide(BAN_ID, "x (1)").status, status)
					self.bans.delete_permanent(BAN_ID, reason="test")

	def test_it_looks_past_a_second_concealed_status(self) :
		self.add(VERIFIED)
		self.bans.set_status(BAN_ID, DISPUTED)
		self.bans.set_status(BAN_ID, REJECTED, "x (1)")
		self.assertEqual(self.bans.unhide(BAN_ID, "x (1)").status, VERIFIED)

	def test_a_ban_that_was_never_approved_goes_to_review(self) :
		self.add(HIDDEN)
		self.assertEqual(self.bans.unhide(BAN_ID).status, PENDING)

	def test_a_readd_does_not_bring_a_verification_back(self) :
		self.add(VERIFIED)
		self.bans.set_status(BAN_ID, HIDDEN, "x (1)")
		self.add(APPROVED)
		self.assertEqual(self.ban().status, HIDDEN)
		self.assertEqual(self.bans.unhide(BAN_ID, "x (1)").status, APPROVED)

	def test_a_readd_of_a_visible_ban_replaces_its_status(self) :
		self.add(VERIFIED)
		self.add(APPROVED)
		self.assertEqual(self.steps()[-1], (VERIFIED, APPROVED))
		self.assertEqual(self.bans.get_history(BAN_ID)[-1].reason_code, "readded")


class Queries(DatabaseCase) :
	def setUp(self) :
		super().setUp()
		for uid, status in enumerate(STATUSES, 1) :
			self.add(PENDING if status == LIFTED else status, uid=uid)
			if status == LIFTED :
				self.bans.delete_soft(uid + GUILD)
		self.ids = {status : uid + GUILD for uid, status in enumerate(STATUSES, 1)}

	def test_other_servers_only_see_shared_bans(self) :
		seen = [status for uid, status in enumerate(STATUSES, 1) if self.bans.get_all_user(uid)]
		self.assertEqual(sorted(seen), sorted(SHARED))

	def test_every_ban_but_a_lifted_one_can_be_appealed(self) :
		seen = [status for uid, status in enumerate(STATUSES, 1) if self.bans.get_appealable(uid)]
		self.assertEqual(sorted(seen), sorted(s for s in STATUSES if s != LIFTED))

	def test_the_review_queue(self) :
		self.assertEqual([ban.status for ban in self.bans.get_all_pending()], [PENDING])
		report = BanReportTransactions().add(self.ids[DISPUTED], 3, GUILD, "Not me")
		for status, queued in ((WAITING, False), (REVIEW, True)) :
			BanReportTransactions().set_status([report.id], status)
			ban = self.bans.get(self.ids[DISPUTED], override=True)
			self.assertEqual((self.bans.in_review(ban), len(self.bans.get_all_pending())), (queued, 1 + queued))
		self.assertFalse(self.bans.in_review(self.bans.get(self.ids[APPROVED], override=True)))
		# Bulk approval never takes a disputed ban along.
		self.assertEqual([ban.status for ban in self.bans.get_pending_by_reason("spam")], [PENDING])

	def test_counts(self) :
		self.assertEqual({status : self.bans.count(status) for status in STATUSES}, dict.fromkeys(STATUSES, 1))
		self.assertEqual((self.bans.count(), self.bans.count("available"), self.bans.count("concealed", GUILD),
		                  self.bans.count(server_id=1)), (8, 3, 4, 0))
		self.assertEqual(self.bans.status_statistic(GUILD), {label : 1 for label in LABELS.values()})

	def test_retention_rows_know_what_a_disputed_ban_was(self) :
		self.bans.set_status(self.ids[VERIFIED], DISPUTED)
		rows = {row.ban_id : row for row in self.bans.get_retention_rows()}
		self.assertNotIn(self.ids[LIFTED], rows)
		self.assertEqual((rows[self.ids[VERIFIED]].status, rows[self.ids[VERIFIED]].previous_status), (DISPUTED, VERIFIED))
		self.assertIsNone(rows[self.ids[HIDDEN]].previous_status)


if __name__ == "__main__" :
	unittest.main()
