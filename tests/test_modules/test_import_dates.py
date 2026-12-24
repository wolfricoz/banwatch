"""Tests for clearing the wrong "Imported ... (Pre-BanWatch record ...)" date labels (classes/ban/import_dates.py).

An April 2026 command gave every ban recorded before 2026 that it found in the approved-bans channel that label,
BanWatch-era bans included. The fix clears it where the ban has a broadcast message, keeps it where it has none,
backs up the old values first and can put them back. The lookup labels created_at as the date BanWatch recorded
the ban. Retention counts from created_at and never reads date_override.
"""
import csv
import logging
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import update

from classes.ban import import_dates, retention
from database.current import Bans, create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED
from view.buttons.lookup import record_date

GUILD = 395614061393477632
LABEL = "Imported 04/10/2026 (Pre-BanWatch record; actual date unknown. Contact server for details.)"


def set_row(ban_id, **values) :
	with BanTransactions().createsession() as session :
		session.execute(update(Bans).where(Bans.ban_id == ban_id).values(**values))
		session.commit()


def override_of(ban_id) :
	return BanTransactions().get(ban_id, override=True).date_override


class Database(unittest.IsolatedAsyncioTestCase) :
	"""Labelled bans from 2024 and 2025, a labelled pre-BanWatch ban, and two unlabelled controls."""

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ServerTransactions().add(GUILD, "owner", "server", 100, "invite")
		bans = BanTransactions()
		for uid in (1, 2, 3, 4, 5) :
			bans.add(uid, GUILD, "Spammed invites", "staff", status=APPROVED, approved_by="t")
		self.era_2025, self.era_2024, self.pre, self.other, self.plain = (uid + GUILD for uid in (1, 2, 3, 4, 5))
		set_row(self.era_2025, message=1, created_at=datetime(2025, 7, 30, tzinfo=timezone.utc), date_override=LABEL)
		set_row(self.era_2024, message=2, created_at=datetime(2024, 11, 2, tzinfo=timezone.utc), date_override=LABEL)
		set_row(self.pre, message=None, created_at=datetime(2024, 10, 30, tzinfo=timezone.utc), date_override=LABEL)
		set_row(self.other, message=4, date_override="Some other note")
		set_row(self.plain, message=5)
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.backups = os.path.join(folder.name, "backups")
		patcher = patch.object(import_dates, "BACKUP_DIR", self.backups)
		patcher.start()
		self.addCleanup(patcher.stop)


class FindAndReport(Database) :
	def test_split_by_broadcast_message(self) :
		split = import_dates.find()
		self.assertEqual([row.ban_id for row in split.wrong], sorted([self.era_2025, self.era_2024]))
		self.assertEqual([row.ban_id for row in split.kept], [self.pre])

	def test_summary_counts_by_year_recorded(self) :
		text = import_dates.summary(import_dates.find())
		self.assertTrue(text.startswith("2 bans have a broadcast message"))
		self.assertIn("2024: 1, 2025: 1", text)
		self.assertIn("1 without a broadcast message keep it", text)

	def test_report_lists_every_affected_ban(self) :
		lines = list(csv.DictReader(import_dates.report(import_dates.find()).splitlines()))
		actions = {int(line["ban_id"]) : line["action"] for line in lines}
		self.assertEqual(actions, {self.era_2025 : "clear", self.era_2024 : "clear", self.pre : "keep"})
		self.assertEqual({line["date_override"] for line in lines}, {LABEL})


class ApplyAndUndo(Database) :
	def test_apply_clears_banwatch_records_only_and_backs_up(self) :
		cleared, path = import_dates.apply("dev (1)")
		self.assertEqual(cleared, 2)
		self.assertIsNone(override_of(self.era_2025))
		self.assertIsNone(override_of(self.era_2024))
		self.assertEqual(override_of(self.pre), LABEL)
		self.assertEqual(override_of(self.other), "Some other note")
		with open(path, newline="", encoding="utf-8") as file :
			backup = {int(line["ban_id"]) : line["date_override"] for line in csv.DictReader(file)}
		self.assertEqual(backup, {self.era_2025 : LABEL, self.era_2024 : LABEL})

	def test_created_at_is_untouched(self) :
		import_dates.apply("dev (1)")
		created = BanTransactions().get(self.era_2025, override=True).created_at
		self.assertEqual(created.replace(tzinfo=None), datetime(2025, 7, 30))

	def test_second_apply_finds_nothing(self) :
		import_dates.apply("dev (1)")
		self.assertEqual(import_dates.apply("dev (1)"), (0, None))

	def test_undo_restores_and_skips_bans_relabelled_since(self) :
		import_dates.apply("dev (1)")
		set_row(self.era_2024, date_override="Set by staff later")
		restored, skipped, path = import_dates.undo("dev (1)")
		self.assertEqual((restored, skipped), (1, 1))
		self.assertEqual(override_of(self.era_2025), LABEL)
		self.assertEqual(override_of(self.era_2024), "Set by staff later")
		self.assertTrue(os.path.exists(path + import_dates.RESTORED_SUFFIX))
		self.assertEqual(import_dates.undo("dev (1)"), (0, 0, None))

	def test_undo_without_backup(self) :
		self.assertEqual(import_dates.undo("dev (1)"), (0, 0, None))


class Retention(Database) :
	def test_retention_ignores_date_override(self) :
		rows = {row.ban_id : row for row in BanTransactions().get_retention_rows()}
		self.assertNotIn("date_override", rows[self.era_2025]._fields)
		before = retention.expiry_of(rows[self.era_2025]).expires_at
		import_dates.apply("dev (1)")
		rows = {row.ban_id : row for row in BanTransactions().get_retention_rows()}
		self.assertEqual(retention.expiry_of(rows[self.era_2025]).expires_at, before)
		self.assertEqual(before, datetime(2028, 7, 30, tzinfo=timezone.utc))


class LookupLabel(unittest.TestCase) :
	def ban(self, message=1, date_override=None) :
		return SimpleNamespace(message=message, date_override=date_override, created_at=datetime(2025, 7, 30))

	def test_banwatch_record_says_when_banwatch_recorded_it(self) :
		self.assertEqual(record_date(self.ban()), "Recorded by BanWatch on 07/30/2025")

	def test_without_broadcast_message_is_pre_banwatch(self) :
		self.assertIn("pre-BanWatch", record_date(self.ban(message=None)))

	def test_override_replaces_the_date(self) :
		self.assertEqual(record_date(self.ban(date_override=LABEL)), f"Date: {LABEL}")


class Script(Database) :
	"""fix_import_dates.py: preview changes nothing, apply and undo ask for "yes" first."""

	def setUp(self) :
		super().setUp()
		import fix_import_dates
		self.script = fix_import_dates
		preview = patch.object(fix_import_dates, "PREVIEW_FILE", os.path.join(self.backups + "-preview.csv"))
		preview.start()
		self.addCleanup(preview.stop)
		self.addCleanup(lambda : os.path.exists(fix_import_dates.PREVIEW_FILE) and os.remove(fix_import_dates.PREVIEW_FILE))

	def run_script(self, *argv, answer="yes") :
		with patch("builtins.input", return_value=answer) as asked, patch("builtins.print") :
			code = self.script.main(list(argv))
		return code, asked

	def test_preview_changes_nothing_and_asks_nothing(self) :
		code, asked = self.run_script()
		self.assertEqual(code, 0)
		asked.assert_not_called()
		self.assertEqual(override_of(self.era_2025), LABEL)
		with open(self.script.PREVIEW_FILE, encoding="utf-8") as file :
			self.assertIn(str(self.era_2025), file.read())

	def test_apply_without_yes_changes_nothing(self) :
		self.run_script("--apply", answer="no")
		self.assertEqual(override_of(self.era_2025), LABEL)
		self.assertIsNone(import_dates.latest_backup())

	def test_apply_then_undo(self) :
		self.run_script("--apply")
		self.assertIsNone(override_of(self.era_2025))
		self.assertEqual(override_of(self.pre), LABEL)
		self.run_script("--undo")
		self.assertEqual(override_of(self.era_2025), LABEL)
		self.assertEqual(override_of(self.era_2024), LABEL)

	def test_undo_without_backup_fails(self) :
		self.assertEqual(self.run_script("--undo")[0], 1)

if __name__ == "__main__" :
	unittest.main()
