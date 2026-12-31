"""Tests for ban retention and suppression (compliance/04-dpia.md, action 12).

Lifetimes from created_at: hidden 90 days, verified 5 years (+5 once by renewal), everything else 3 years.
Removal is complete (delivered copies, staff copies, record, notice to the origin server with the reason) and
leaves a suppression row so the sweep does not re-import the ban while it stands. Nothing is deleted until the
operator confirms the first batch once.
"""
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from classes.ban import retention
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions
from resources.bans.ban_status import APPROVED, AWAITING_EVIDENCE, DISPUTED, HIDDEN, PENDING, REJECTED, VERIFIED

NOW = datetime(2030, 6, 1, tzinfo=timezone.utc)
GUILD = 395614061393477632


def row(ban_id=1, created=None, status=APPROVED, renewed_at=None, message=None,
        status_changed_at=None, previous_status=None, minor_status=None) :
	return SimpleNamespace(ban_id=ban_id, uid=ban_id, gid=GUILD, created_at=created or NOW, status=status,
	                       status_changed_at=status_changed_at, previous_status=previous_status, renewed_at=renewed_at,
	                       message=message, minor_status=minor_status)


class Lifetimes(unittest.TestCase) :
	def test_each_category_gets_its_period(self) :
		created = datetime(2025, 3, 10, tzinfo=timezone.utc)
		cases = [
			(row(created=created, status=HIDDEN), "hidden", datetime(2025, 6, 8, tzinfo=timezone.utc)),
			(row(created=created, status=VERIFIED), "verified", datetime(2030, 3, 10, tzinfo=timezone.utc)),
			(row(created=created, status=VERIFIED, renewed_at=NOW), "verified (renewed)", datetime(2035, 3, 10, tzinfo=timezone.utc)),
			(row(created=created), "regular", datetime(2028, 3, 10, tzinfo=timezone.utc)),
			(row(created=created, status=PENDING), "regular", datetime(2028, 3, 10, tzinfo=timezone.utc)),  # pending
		]
		for ban, category, expires in cases :
			with self.subTest(category=category) :
				expiry = retention.expiry_of(ban)
				self.assertEqual((expiry.category, expiry.expires_at), (category, expires))

	def test_an_evidence_request_starts_the_90_days(self) :
		old = NOW - timedelta(days=400)
		for status in (AWAITING_EVIDENCE, DISPUTED) :
			hidden = retention.expiry_of(row(created=old, status=status, status_changed_at=NOW, previous_status=APPROVED))
			self.assertEqual((hidden.category, hidden.period, hidden.expires_at),
			                 ("hidden", "90 days", NOW + timedelta(days=90)))
		# Any other hidden ban keeps counting from the day it was recorded.
		for status in (HIDDEN, REJECTED) :
			hidden = retention.expiry_of(row(created=old, status=status, status_changed_at=NOW))
			self.assertEqual(hidden.expires_at, old + timedelta(days=90))

	def test_an_evidence_request_never_outlives_the_shared_ban(self) :
		cases = [
			("regular", {}, 3), ("verified", {"status" : VERIFIED}, 5), ("age ban", {"minor_status" : "age"}, 2),
		]
		for name, flags, years in cases :
			with self.subTest(name=name) :
				created = NOW.replace(year=NOW.year - years) + timedelta(days=10)
				expiry = retention.expiry_of(row(created=created, status_changed_at=NOW, **{
					**flags, "status" : DISPUTED, "previous_status" : flags.get("status", APPROVED)}))
				self.assertEqual(expiry.expires_at, NOW + timedelta(days=10))
				self.assertEqual(expiry.expires_at, retention.expiry_of(row(created=created, **flags)).expires_at)

	def test_leap_day_and_naive_dates(self) :
		self.assertEqual(retention.expiry_of(row(created=datetime(2024, 2, 29))).expires_at,
		                 datetime(2027, 2, 28, tzinfo=timezone.utc))

	def test_find_expired_is_oldest_first(self) :
		rows = [row(1, NOW - timedelta(days=4 * 365)), row(2, NOW - timedelta(days=100)), row(3, NOW - timedelta(days=100), status=HIDDEN),
		        row(4, NOW - timedelta(days=5 * 365))]
		self.assertEqual([e.ban_id for e in retention.find_expired(rows, NOW)], [4, 1, 3])

	def test_heads_up_lists_renewable_verified_bans_only(self) :
		almost = NOW.replace(year=NOW.year - 5) + timedelta(days=10)
		rows = [row(1, almost, status=VERIFIED), row(2, almost, status=VERIFIED, renewed_at=NOW), row(3, almost),
		        row(4, NOW - timedelta(days=30), status=VERIFIED)]
		self.assertEqual([e.ban_id for e in retention.expiring_soon(rows, NOW)], [1])

	def test_the_notice_states_the_reason(self) :
		self.assertEqual(retention.reason_text("expired", "90 days", "hidden"),
		                 "it passed BanWatch's retention period for hidden bans (90 days)")
		self.assertEqual(retention.reason_text("expired", "3 years", "regular"),
		                 "it passed BanWatch's retention period for shared bans (3 years)")
		self.assertEqual(retention.reason_text("minor"), "the user is under 18")

	def test_a_minors_period_is_never_named(self) :
		# The 2-year period alone would reveal the user's age.
		for category in ("minor (age ban)", "minor (serious harm)", "minor (serious harm) (renewed)", None) :
			self.assertEqual(retention.reason_text("expired", "2 years", category), "it passed BanWatch's retention period")

	def test_the_summary_names_every_period(self) :
		many, one = retention.summary_message(3), retention.summary_message(1)
		self.assertIn("3 of your server's bans because they passed", many)
		self.assertIn("1 of your server's bans because it passed", one)
		for period in ("hidden bans (not shared with other servers) 90 days", "shared bans 3 years",
		               "BanWatch staff reviewed 5 years") :
			self.assertIn(period, many)

	def test_the_summary_file_lists_each_ban_and_hides_minors(self) :
		removals = [retention.Removal(10, 1, GUILD, "hidden ban", "90 days", datetime(2024, 11, 1, tzinfo=timezone.utc)),
		            retention.Removal(11, 2, GUILD)]
		file = retention.summary_file(removals, NOW)
		self.assertEqual(file.filename, "removed-bans-2030-06-01.csv")
		self.assertEqual(file.fp.read().decode("utf-8").splitlines(),
		                 ["ban_id,user_id,type,kept_for,expired_on", "10,1,hidden ban,90 days,2024-11-01", "11,2,,,"])


class DatabaseBacked(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		ServerTransactions().add(GUILD, "owner", "server", 100, "invite")
		self.bans = BanTransactions()
		self.bans.add(1, GUILD, "Raided the server repeatedly", "staff", status=VERIFIED, approved_by="t")
		self.bans.add(2, GUILD, "Spammed invites", "staff", status=APPROVED, approved_by="t")
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		marker = patch.object(retention, "CONFIRM_MARKER", os.path.join(folder.name, "settings", "confirmed"))
		marker.start()
		self.addCleanup(marker.stop)

	def tearDown(self) :
		drop_bot_database()

	def test_renewal_is_once_and_verified_only(self) :
		self.assertIsNone(self.bans.renew(1 + GUILD, "staffer (5)", "Groomed members over months, still relevant"))
		ban = self.bans.get(1 + GUILD, override=True)
		self.assertEqual((ban.renewed_by, ban.renewal_reason[:7]), ("staffer (5)", "Groomed"))
		self.assertEqual(self.bans.renew(1 + GUILD, "x", "again"), "this ban has already been renewed once")
		self.assertEqual(self.bans.renew(2 + GUILD, "x", "not verified"), "only verified bans can be renewed")
		self.assertEqual(self.bans.renew(999, "x", "missing"), "ban not found")

	def test_retention_rows_skip_soft_deleted_bans(self) :
		self.bans.delete_soft(2 + GUILD)
		self.assertEqual([r.ban_id for r in self.bans.get_retention_rows()], [1 + GUILD])

	def test_suppression_table(self) :
		rows = SuppressionTransactions()
		rows.add(10, GUILD, "expired")
		rows.add(11, GUILD, "minor")
		rows.add(12, 7, "erasure")
		self.assertTrue(rows.exists(10))
		self.assertEqual(rows.get_ids_for_guild(GUILD), {10, 11})
		self.assertEqual(rows.clear_missing(GUILD, still_banned={11}), 1)
		self.assertEqual(rows.get_ids_for_guild(GUILD), {11})
		self.assertTrue(rows.clear(11))
		self.assertFalse(rows.clear(11))
		self.assertEqual(rows.count(), 1)

	async def _remove(self, failing=False, reason_code="erasure") :
		revoke = AsyncMock(side_effect=RuntimeError("discord down") if failing else None)
		with patch("classes.bans.Bans.revoke_bans", new=revoke), \
				patch.object(retention.staffcopies, "delete_copies", new=AsyncMock()) as copies, \
				patch.object(retention, "_notify_origin", new=AsyncMock()) as notify :
			removed = await retention.remove_ban(MagicMock(), 2 + GUILD, reason_code)
		return removed, revoke, copies, notify

	async def test_remove_ban_is_complete_and_suppresses(self) :
		removed, revoke, copies, notify = await self._remove()
		self.assertTrue(removed)
		revoke.assert_awaited_once()
		copies.assert_awaited_once()
		self.assertEqual(notify.await_args.args[-1], "the user's erasure request was upheld")
		self.assertIsNone(self.bans.get(2 + GUILD, override=True))
		self.assertTrue(SuppressionTransactions().exists(2 + GUILD))

	async def test_a_minor_removal_gives_the_origin_no_reason(self) :
		removed, revoke, _, notify = await self._remove(reason_code="minor")
		self.assertTrue(removed)
		self.assertIsNone(notify.await_args.args[-1])
		self.assertTrue(SuppressionTransactions().exists(2 + GUILD))

	async def test_a_discord_failure_does_not_stop_the_removal(self) :
		removed, *_ = await self._remove(failing=True)
		self.assertTrue(removed)
		self.assertIsNone(self.bans.get(2 + GUILD, override=True))
		self.assertTrue(SuppressionTransactions().exists(2 + GUILD))

	async def test_nothing_is_deleted_before_the_confirmation(self) :
		later = datetime.now(tz=timezone.utc) + timedelta(days=11 * 365)
		with patch.object(retention, "remove_ban", new=AsyncMock(return_value=retention.Removal(1, 1, GUILD))) as remove, 				patch.object(retention, "notify_removals", new=AsyncMock(return_value=1)) as summary :
			self.assertEqual(await retention.apply(MagicMock(), later), 0)
			remove.assert_not_awaited()
			retention.confirm("operator (1)")
			self.assertTrue(retention.is_confirmed())
			self.assertEqual(await retention.apply(MagicMock(), later), 2)
		self.assertEqual({c.args[1] for c in remove.await_args_list}, {1 + GUILD, 2 + GUILD})
		# Expiry sends no notice per ban: one summary for the run instead.
		self.assertTrue(all(c.kwargs["notify"] is False for c in remove.await_args_list))
		summary.assert_awaited_once()
		self.assertEqual(len(summary.await_args.args[1]), 2)

	async def test_an_expired_ban_is_removed_without_its_own_notice(self) :
		with patch("classes.bans.Bans.revoke_bans", new=AsyncMock()) as revoke, 				patch.object(retention.staffcopies, "delete_copies", new=AsyncMock()), 				patch.object(retention, "_notify_origin", new=AsyncMock()) as notify :
			removal = await retention.remove_ban(MagicMock(), 2 + GUILD, retention.EXPIRED, "3 years", "regular",
			                                     NOW, notify=False)
		notify.assert_not_awaited()
		self.assertEqual((removal.ban_type, removal.period, removal.expired_on), ("shared ban", "3 years", NOW))
		self.assertIn("for shared bans (3 years)", revoke.await_args.args[-1])

	async def test_each_server_gets_one_message_with_its_file(self) :
		removals = [retention.Removal(1, 1, GUILD, "hidden ban", "90 days", NOW),
		            retention.Removal(2, 2, GUILD, "shared ban", "3 years", NOW),
		            retention.Removal(3, 3, 42)]
		with patch.object(retention, "notify_origin", new=AsyncMock(return_value=True)) as notify :
			self.assertEqual(await retention.notify_removals(MagicMock(), removals, NOW), 2)
		self.assertEqual(notify.await_count, 2)
		sent = {c.args[1] : c for c in notify.await_args_list}
		self.assertIn("2 of your server's bans", sent[GUILD].args[2])
		self.assertIn("1 of your server's bans", sent[42].args[2])
		self.assertEqual(sent[GUILD].args[3].filename, "removed-bans-2030-06-01.csv")


class _Bans :
	def __init__(self, entries) :
		self.entries = entries

	def __call__(self, **kwargs) :
		return self

	def __aiter__(self) :
		return self._iterate()

	async def _iterate(self) :
		for entry in self.entries :
			yield entry


class SweepSuppression(unittest.IsolatedAsyncioTestCase) :
	async def test_suppressed_bans_are_skipped_and_lifted_ones_cleared(self) :
		from classes.bans import Bans
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		entries = [SimpleNamespace(user=SimpleNamespace(id=uid, bot=False), reason="raiding") for uid in (1, 2)]
		guild = MagicMock(id=GUILD, bans=_Bans(entries))
		guild.name = "server"
		guild.me.guild_permissions.ban_members = True
		with patch("classes.bans.ServerTransactions") as servers, \
				patch("classes.bans.resolve_ban_channel", new=AsyncMock(return_value=MagicMock())), \
				patch("classes.bans.Server") as server, \
				patch("classes.bans.prebanwatch.opted_out", return_value=False), \
				patch("classes.bans.prebanwatch.sync", new=AsyncMock()), \
				patch("classes.bans.recently_banned_ids", new=AsyncMock(return_value=set())), \
				patch("classes.bans.SuppressionTransactions") as suppressions, \
				patch("classes.ban.BanChecker.BanChecker") as checker :
			servers.return_value.get.return_value = MagicMock(hidden=False)
			server.return_value.check_ban.return_value = False
			server.return_value.check_missed_ids.return_value = []
			suppressions.return_value.get_ids_for_guild.return_value = {1 + GUILD, 99}
			checker.return_value.run = AsyncMock()
			checker.return_value.evaluate_ban = AsyncMock()
			await Bans().check_guild_bans(MagicMock(), guild)
		# User 1 is suppressed, so only user 2 is evaluated.
		self.assertEqual([c.args[1].user.id for c in checker.call_args_list], [2])
		suppressions.return_value.clear_missing.assert_called_once_with(GUILD, {1 + GUILD, 2 + GUILD})


class LiftingClearsSuppression(unittest.IsolatedAsyncioTestCase) :
	async def test_unban_clears_it(self) :
		from listeners.on_member_unban import UnBanEvents
		guild = MagicMock(id=GUILD)
		guild.audit_logs = _Bans([])
		user = MagicMock(id=5)
		with patch("listeners.on_member_unban.Bans") as bans, \
				patch("listeners.on_member_unban.ConfigData") as config, \
				patch("listeners.on_member_unban.TempBanTransactions") as temp_bans, \
				patch("listeners.on_member_unban.SuppressionTransactions") as suppressions :
			config.return_value.get_toggle.return_value = False
			temp_bans.return_value.remove.return_value = False
			bans.return_value.revoke_bans = AsyncMock()
			bans.return_value.delete_ban = AsyncMock()
			cog = UnBanEvents.__new__(UnBanEvents)
			cog.bot = MagicMock()
			await UnBanEvents.on_member_unban(cog, guild, user)
		suppressions.return_value.clear.assert_called_once_with(5 + GUILD)


class WeeklyHeadsUp(unittest.TestCase) :
	def test_the_report_shows_expiring_bans_and_the_pending_confirmation(self) :
		from classes.support import weeklyreport
		from test_modules.test_weekly_report import _report
		report = _report(retention={"expiring_soon" : [(42, NOW)], "awaiting_confirmation" : 7})
		fields = {f.name : f.value for embed in weeklyreport.build_embeds(report) for f in embed.fields}
		self.assertIn("`42` on 2030-06-01", fields["Retention"])
		self.assertIn("**7** expired bans await the one-time confirmation", fields["Retention"])

	def test_once_confirmed_only_the_heads_up_remains(self) :
		from classes.support import weeklyreport
		from test_modules.test_weekly_report import _report
		report = _report(retention={"expiring_soon" : [], "awaiting_confirmation" : None})
		fields = {f.name : f.value for embed in weeklyreport.build_embeds(report) for f in embed.fields}
		self.assertNotIn("retention_confirm", fields["Retention"])


if __name__ == "__main__" :
	unittest.main()
