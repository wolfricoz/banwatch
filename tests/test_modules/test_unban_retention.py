"""What happens to a ban record after an unban, against a real database.

The retention schedule promises: "Unbanned (soft-deleted): 30 days after the unban". These tests pin that path down
(the unban listener soft-deletes, the two-hourly purge leaves the record alone until its 30 days are up) and the
paths that remove the record sooner on purpose:

- a new ban of the same user in the same server (on_member_ban), and any re-add of the same ban id through
  BanTransactions.add(remove_deleted=True): the new ban replaces the old record at once, even before a moderator
  has acted on the new one;
- /dev erase_ban and retention expiry (classes/ban/retention.py);
- purging a server record (30 days after the bot left), which takes every ban of that server with it.

Every one of these hard deletes now says in the log line which path it was, because once the row is gone the log
line is the only trace of why.
"""
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select, update

from classes.ban import retention
from classes.ban.BanChecker import BanCheckerStatus
from classes.bans import Bans as BanController
from database.current import Bans, create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from listeners.on_member_ban import BanEvents
from listeners.on_member_unban import UnBanEvents
from modules.databasetasks import DatabaseTasks
from resources.bans.ban_status import APPROVED

GUILD = 395614061393477632
USER = 188647277181665280
BAN_ID = USER + GUILD


class _NoAuditEntries :
	"""guild.audit_logs(...) with no entries: the unban listener falls back to its default reason."""

	def __call__(self, *args, **kwargs) :
		return self

	def __aiter__(self) :
		return self

	async def __anext__(self) :
		raise StopAsyncIteration


def _rows_for_user(user_id: int) -> list :
	"""Every ban row of the user, soft-deleted and hidden included: what /dev export_user reads."""
	with BanTransactions().createsession() as session :
		return session.scalars(select(Bans).where(Bans.uid == user_id)).all()


def _backdate_unban(ban_id: int, days: int) -> None :
	with BanTransactions().createsession() as session :
		session.execute(update(Bans).where(Bans.ban_id == ban_id)
		                .values(deleted_at=datetime.now() - timedelta(days=days)))
		session.commit()


class UnbanThenPurge(unittest.IsolatedAsyncioTestCase) :
	"""An unban soft-deletes the record; the purge removes it only after 30 days."""

	def setUp(self) :
		create_bot_database()
		ServerTransactions().add(GUILD, "owner", "server", 100, "invite")
		BanTransactions().add(USER, GUILD, "Abused the report feature", "staff", status=APPROVED, approved_by="t")

	def tearDown(self) :
		drop_bot_database()

	async def unban(self) :
		guild = MagicMock(id=GUILD)
		guild.audit_logs = _NoAuditEntries()
		cog = UnBanEvents.__new__(UnBanEvents)
		cog.bot = MagicMock()
		# revoke_bans pulls the delivered copies from Discord; there are none here.
		with patch.object(BanController, "revoke_bans", new=AsyncMock()) :
			await UnBanEvents.on_member_unban(cog, guild, MagicMock(id=USER))

	async def purge(self) :
		cog = DatabaseTasks.__new__(DatabaseTasks)
		cog.bot = MagicMock()
		with patch("modules.databasetasks.staffcopies.delete_copies", new=AsyncMock()), \
				patch("modules.databasetasks.asyncio.sleep", new=AsyncMock()) :
			await DatabaseTasks.delete_old_bans.coro(cog)

	async def test_the_unban_keeps_the_record_soft_deleted(self) :
		with self.assertLogs(level="INFO") as logs :
			await self.unban()
		rows = _rows_for_user(USER)
		self.assertEqual(len(rows), 1)
		self.assertIsNotNone(rows[0].deleted_at)
		self.assertIn(f"Ban soft removed {BAN_ID}.", "\n".join(logs.output))
		self.assertNotIn("Permanently removing ban", "\n".join(logs.output))

	async def test_the_purge_keeps_it_for_30_days_then_removes_it(self) :
		await self.unban()
		await self.purge()
		self.assertEqual(len(_rows_for_user(USER)), 1, "a fresh unban must survive the purge")

		_backdate_unban(BAN_ID, days=29)
		await self.purge()
		self.assertEqual(len(_rows_for_user(USER)), 1, "29 days after the unban it is still kept")

		_backdate_unban(BAN_ID, days=31)
		with self.assertLogs(level="INFO") as logs :
			await self.purge()
		self.assertEqual(_rows_for_user(USER), [])
		self.assertIn(f"Permanently removing ban: {BAN_ID} (30 days after the unban; soft-deleted",
		              "\n".join(logs.output))

	async def test_a_re_ban_removes_the_unbanned_record_at_once(self) :
		# A new ban of the same user in the same server replaces the old record straight away, 30 days or not.
		# With the review prompt nothing new is written until a moderator acts (or the sweep records it), so for
		# that time the user has no record in this server at all.
		await self.unban()
		user = SimpleNamespace(id=USER, bot=False, name="target")
		guild = MagicMock(id=GUILD)
		guild.name = "server"
		guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason="Abused the report feature", user=user))
		cog = BanEvents.__new__(BanEvents)
		cog.bot = MagicMock()
		with patch("listeners.on_member_ban.resolve_ban_channel", new=AsyncMock(return_value=MagicMock())), \
				patch("listeners.on_member_ban.ConfigData"), \
				patch("listeners.on_member_ban.BanChecker") as checker, \
				self.assertLogs(level="INFO") as logs :
			checker.return_value.short_run = AsyncMock()
			checker.return_value.get_status = MagicMock(return_value=BanCheckerStatus.PROMPT)
			checker.return_value.send_review_prompt = AsyncMock()
			await BanEvents.on_member_ban(cog, guild, user)
		self.assertEqual(_rows_for_user(USER), [])
		self.assertIn(f"Permanently removing ban: {BAN_ID} (banned again in the same server; the old record was "
		              f"soft-deleted)", "\n".join(logs.output))

	async def test_a_re_add_replaces_the_unbanned_record(self) :
		# The sweep, the review buttons and /staff audit_bans add through add_ban, which defaults to
		# remove_deleted=True: the soft-deleted record goes and a fresh one takes its place.
		await self.unban()
		with self.assertLogs(level="INFO") as logs :
			BanTransactions().add(USER, GUILD, "Abused the report feature", "staff", remove_deleted=True)
		rows = _rows_for_user(USER)
		self.assertEqual(len(rows), 1)
		self.assertIsNone(rows[0].deleted_at)
		self.assertIn(f"Permanently removing ban: {BAN_ID} (replaced by a new record of the same ban; it was "
		              f"soft-deleted", "\n".join(logs.output))


class OtherHardDeletesSayWhy(unittest.IsolatedAsyncioTestCase) :
	"""Erasure and a server purge name their path in the log too."""

	def setUp(self) :
		create_bot_database()
		ServerTransactions().add(GUILD, "owner", "server", 100, "invite")
		BanTransactions().add(USER, GUILD, "Abused the report feature", "staff", status=APPROVED, approved_by="t")

	def tearDown(self) :
		drop_bot_database()

	async def test_erasure(self) :
		with patch.object(BanController, "revoke_bans", new=AsyncMock()), \
				patch("classes.ban.retention.staffcopies.delete_copies", new=AsyncMock()), \
				self.assertLogs(level="INFO") as logs :
			await retention.remove_ban(MagicMock(), BAN_ID, "inaccurate", notify=False)
		self.assertEqual(_rows_for_user(USER), [])
		self.assertIn(f"Permanently removing ban: {BAN_ID} (removed from BanWatch: inaccurate)", "\n".join(logs.output))

	async def test_a_server_purge_counts_the_bans_it_takes(self) :
		with self.assertLogs(level="INFO") as logs :
			self.assertTrue(ServerTransactions().delete_permanent(GUILD))
		self.assertEqual(_rows_for_user(USER), [])
		self.assertIn(f"({GUILD}) with 1 ban records", "\n".join(logs.output))


if __name__ == "__main__" :
	unittest.main()
