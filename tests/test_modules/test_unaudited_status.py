"""Tests for the unaudited status: the migration that sets it, who sees such a ban, and what an audit makes of it."""
import importlib.util
import logging
import pathlib
import unittest
from unittest.mock import patch

from sqlalchemy import text, update

from database.current import Bans, create_bot_database, drop_bot_database, engine
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED, HIDDEN, PENDING, SWEEP, UNAUDITED, VERIFIED

GUILD = 400000000000000001
MIGRATION = pathlib.Path(__file__).resolve().parents[2] / "alembic/versions/a4c8e1f6b2d7_add_unaudited_status.py"


class UnauditedCase(unittest.TestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ServerTransactions().add(GUILD, "owner", "Origin", 100, "invite")
		self.bans = BanTransactions()

	def add(self, uid, status, approved_by=None, message=None) :
		self.bans.add(uid, GUILD, "Spammed invites", "x", status=status, approved_by="t")
		with self.bans.createsession() as session :
			session.execute(update(Bans).where(Bans.ban_id == uid + GUILD).values(approved_by=approved_by, message=message))
			self.bans.commit(session)

	def status(self, uid) :
		return self.bans.get(uid + GUILD, override=True).status

	def migrate(self, step) :
		spec = importlib.util.spec_from_file_location("unaudited_migration", MIGRATION)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		with engine.begin() as connection, patch.object(module, "op") as op :
			op.execute.side_effect = lambda sql : connection.execute(text(sql))
			getattr(module, step)()

	def test_the_migration_marks_only_unchecked_bans(self) :
		self.add(1, APPROVED)
		self.add(2, APPROVED, message=5)  # broadcast
		self.add(3, APPROVED, approved_by=SWEEP)  # the checker approved it
		self.add(4, VERIFIED)
		self.add(5, PENDING)
		self.add(6, HIDDEN)
		self.migrate("upgrade")
		self.assertEqual([self.status(uid) for uid in range(1, 7)],
		                 [UNAUDITED, APPROVED, APPROVED, VERIFIED, PENDING, HIDDEN])

	def test_a_hidden_unchecked_ban_becomes_visible_as_unaudited(self) :
		self.add(1, APPROVED)
		self.bans.set_status(1 + GUILD, HIDDEN)
		with engine.begin() as connection :
			connection.execute(text("UPDATE ban_status_history SET source = 'migration'"))
			connection.execute(text("UPDATE bans SET approved_by = NULL"))
		self.migrate("upgrade")
		ban = self.bans.unhide(1 + GUILD, "mod (1)")
		self.assertEqual((ban.status, ban.approved_by), (UNAUDITED, None))

	def test_the_downgrade_leaves_no_new_statuses(self) :
		self.add(1, UNAUDITED)
		self.migrate("downgrade")
		self.assertEqual(self.status(1), APPROVED)

	def test_it_is_shared_listed_for_audit_and_leaves_with_a_verdict(self) :
		self.add(1, UNAUDITED)
		self.add(2, APPROVED, approved_by=SWEEP, message=5)
		self.assertEqual(len(self.bans.get_all_user(1)), 1)
		self.assertEqual([ban.uid for ban in self.bans.get_audit()], [1])
		# What evaluate_ban() does with a ban that passes: it is re-added as approved.
		self.bans.add(1, GUILD, "Spammed invites", "x", status=APPROVED, approved_by="system: /staff audit_bans")
		ban = self.bans.get(1 + GUILD, override=True)
		self.assertEqual((ban.status, ban.approved_by), (APPROVED, "system: /staff audit_bans"))

	def test_opting_out_covers_it(self) :
		self.add(1, UNAUDITED)
		self.assertEqual([row.uid for row in self.bans.get_prebanwatch(GUILD)], [1])


if __name__ == "__main__" :
	unittest.main()
