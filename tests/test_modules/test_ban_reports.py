"""Stored ban reports (database.current.BanReports), against a real database.

A /appeal report used to exist only as a post in the staff channel, which is purged after 90 days. Now:

- submitting a report writes a row with the reporter, the server, the text and a UTC timestamp, and links the post;
- "Close report" (staff, staff channel only) records the outcome, who closed it and when; the reporter's DM copy of
  the buttons has no Close button;
- the row goes with its ban record on every hard-delete path: the 30-day purge after an unban, /dev erase_ban and
  retention expiry (retention.remove_ban), a re-ban or re-add replacing a soft-deleted record, a server purge, and a
  direct SQL delete (ON DELETE CASCADE);
- /dev export_user includes the reports the user made and the reports about the user's bans, and no one else's.
"""
import json
import logging
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord
from sqlalchemy import delete, select, update

from classes import banreports
from classes.ban import retention
from classes.bans import Bans as BanController
from classes.support import subject_export
from database.current import BanReports, Bans, create_bot_database, drop_bot_database
from database.transactions.BanReportTransactions import BanReportTransactions, HANDLED, OPEN, OUTCOMES
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from modules.Appeals import Appeals
from modules.databasetasks import DatabaseTasks
from resources.bans.ban_status import APPROVED
from view.buttons import reportbuttons
from view.buttons.reportbuttons import ReportButtons, ReportOutcome

GUILD = 400000000000000001
OTHER_GUILD = 512000000000000000
USER = 200000000000000002
SOMEONE_ELSE = 917000000000000000
BAN_ID = USER + GUILD
STAFF = 12
STAFF_MESSAGE = 900000000000000001


def _reports(ban_id: int | None = None) -> list :
	with BanReportTransactions().createsession() as session :
		query = select(BanReports)
		if ban_id is not None :
			query = query.where(BanReports.ban_id == ban_id)
		return session.scalars(query.order_by(BanReports.id)).all()


def _aware(value: datetime) -> datetime :
	return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class _DatabaseTest(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		ServerTransactions().add(GUILD, "owner", "Origin", 100, "invite")
		ServerTransactions().add(OTHER_GUILD, "owner", "Other", 100, "invite")
		BanTransactions().add(USER, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")

	def tearDown(self) :
		drop_bot_database()


# ============================================================
class Submitting(_DatabaseTest) :
	"""/appeal report stores the report, then posts it."""

	async def report(self, posted) :
		bot = MagicMock()
		bot.get_guild.return_value = SimpleNamespace(name="Origin")
		cog = Appeals(bot)
		interaction = MagicMock()
		interaction.user.id = USER
		interaction.user.name = "reporter"
		interaction.followup.send = AsyncMock()
		with patch("modules.Appeals.ConfigData") as config, \
				patch("modules.Appeals.inputmodal.send_modal", new=AsyncMock(return_value="The ban is not mine")), \
				patch("modules.Appeals.send_message", new=AsyncMock(return_value=posted)) as send, \
				patch("modules.Appeals.staffcopies.track", new=AsyncMock()), \
				patch("modules.Appeals.evidencerequest.automatic", return_value="not part of this test"), \
				patch.dict("os.environ", {"BANS" : "42"}) :
			config.return_value.get_key.return_value = False  # the server takes no appeals: no appeal needed first
			await Appeals.report.callback(cog, interaction, str(GUILD))
		return send

	async def test_a_report_creates_a_row_with_a_timestamp(self) :
		before = datetime.now(tz=timezone.utc) - timedelta(seconds=5)
		send = await self.report(MagicMock(id=STAFF_MESSAGE))
		send.assert_awaited_once()
		rows = _reports(BAN_ID)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual((row.reporter_id, row.guild_id, row.reason), (USER, GUILD, "The ban is not mine"))
		self.assertEqual((row.status, row.outcome, row.handled_by, row.handled_at), (OPEN, None, None, None))
		self.assertEqual(row.message_id, STAFF_MESSAGE)
		created = _aware(row.created_at)
		self.assertTrue(before <= created <= datetime.now(tz=timezone.utc) + timedelta(seconds=5), created)

	async def test_the_report_is_stored_even_if_the_post_fails(self) :
		await self.report(None)
		rows = _reports(BAN_ID)
		self.assertEqual(len(rows), 1)
		self.assertIsNone(rows[0].message_id)

	async def test_a_second_report_is_a_second_row(self) :
		await self.report(MagicMock(id=STAFF_MESSAGE))
		await self.report(MagicMock(id=STAFF_MESSAGE + 1))
		self.assertEqual([row.message_id for row in _reports(BAN_ID)], [STAFF_MESSAGE, STAFF_MESSAGE + 1])


# ============================================================
class Handling(_DatabaseTest) :
	"""Staff close a report with "Close report" and pick the outcome."""

	def setUp(self) :
		super().setUp()
		self.report = BanReportTransactions().add(BAN_ID, USER, GUILD, "The ban is not mine")
		BanReportTransactions().set_message(self.report.id, STAFF_MESSAGE)

	def interaction(self, user_id=STAFF, message_id=STAFF_MESSAGE, dm=False) :
		interaction = MagicMock()
		interaction.user.id = user_id
		interaction.channel = MagicMock(spec=discord.DMChannel) if dm else MagicMock()
		interaction.message.id = message_id
		interaction.message.embeds = [SimpleNamespace(footer=SimpleNamespace(text=str(BAN_ID)))]
		interaction.response.send_message = AsyncMock()
		interaction.response.edit_message = AsyncMock()
		interaction.followup.send = AsyncMock()
		return interaction

	async def press_close(self, interaction, staff=True) :
		view = ReportButtons()
		with patch.object(reportbuttons, "AccessControl") as access, \
				patch.object(reportbuttons, "send_response", new=AsyncMock()) as refuse :
			access.return_value.access_all.return_value = staff
			await view.close_report.callback(interaction)
		return refuse

	async def pick(self, report_id, outcome, staff=True, user_id=STAFF) :
		picker = ReportOutcome(report_id)
		interaction = self.interaction(user_id)
		self.reporter = MagicMock()
		self.reporter.send = AsyncMock()
		interaction.client.get_user.return_value = self.reporter
		with patch.object(discord.ui.Select, "values", new_callable=PropertyMock, return_value=[outcome]), \
				patch.object(reportbuttons, "AccessControl") as access, \
				patch.object(reportbuttons, "send_response", new=AsyncMock()) as refuse :
			access.return_value.access_all.return_value = staff
			await picker.pick(interaction)
		return interaction, refuse

	async def test_close_offers_the_outcomes_for_this_report(self) :
		interaction = self.interaction()
		await self.press_close(interaction)
		interaction.response.send_message.assert_awaited_once()
		picker = interaction.response.send_message.await_args.kwargs["view"]
		self.assertIsInstance(picker, ReportOutcome)
		self.assertEqual(picker.report_id, self.report.id)
		self.assertEqual([option.value for option in picker.select.options], list(OUTCOMES))
		self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

	async def test_staff_handling_updates_the_row(self) :
		before = datetime.now(tz=timezone.utc) - timedelta(seconds=5)
		interaction, refuse = await self.pick(self.report.id, "ban_hidden")
		refuse.assert_not_awaited()
		row = _reports(BAN_ID)[0]
		self.assertEqual((row.status, row.outcome, row.handled_by), (HANDLED, "ban_hidden", STAFF))
		self.assertTrue(before <= _aware(row.handled_at) <= datetime.now(tz=timezone.utc) + timedelta(seconds=5))
		self.assertIn(OUTCOMES["ban_hidden"], interaction.response.edit_message.await_args.kwargs["content"])

	async def test_closing_again_replaces_the_outcome(self) :
		await self.pick(self.report.id, "no_action")
		await self.pick(self.report.id, "ban_edited", user_id=STAFF + 1)
		row = _reports(BAN_ID)[0]
		self.assertEqual((row.outcome, row.handled_by), ("ban_edited", STAFF + 1))

	async def test_closing_tells_the_reporter_the_outcome_once(self) :
		await self.pick(self.report.id, "no_action")
		text = self.reporter.send.await_args.kwargs["embed"].description
		self.assertIn("changed nothing about the ban", text)
		self.assertNotIn(str(STAFF), text)
		await self.pick(self.report.id, "no_action")  # the same outcome again
		self.reporter.send.assert_not_awaited()
		await self.pick(self.report.id, "ban_hidden")  # a correction
		self.reporter.send.assert_awaited_once()

	def test_every_outcome_has_a_text_for_the_reporter(self) :
		self.assertEqual(set(banreports.OUTCOME_MESSAGES), set(OUTCOMES))

	async def test_only_staff_can_close(self) :
		interaction = self.interaction(user_id=USER)
		refuse = await self.press_close(interaction, staff=False)
		refuse.assert_awaited_once()
		interaction.response.send_message.assert_not_awaited()
		_, refuse = await self.pick(self.report.id, "ban_revoked", staff=False, user_id=USER)
		refuse.assert_awaited_once()
		self.assertEqual(_reports(BAN_ID)[0].status, OPEN)

	async def test_not_from_a_dm(self) :
		interaction = self.interaction(dm=True)
		refuse = await self.press_close(interaction)
		refuse.assert_awaited_once()
		interaction.response.send_message.assert_not_awaited()

	async def test_the_reporters_dm_copy_has_no_close_button(self) :
		self.assertIn("Close_report", [item.custom_id for item in ReportButtons().children])
		self.assertEqual([item.custom_id for item in ReportButtons(staff=False).children], ["Respond_report"])

	def test_a_relayed_reply_finds_the_open_report(self) :
		# The reporter's DM replies are new staff-channel posts with their own message id.
		older = self.report
		newer = BanReportTransactions().add(BAN_ID, USER, GUILD, "Second report")
		self.assertEqual(BanReportTransactions().find(BAN_ID, STAFF_MESSAGE).id, older.id)
		self.assertEqual(BanReportTransactions().find(BAN_ID, 1).id, newer.id)
		BanReportTransactions().close(newer.id, "no_action", STAFF)
		self.assertEqual(BanReportTransactions().find(BAN_ID, 1).id, older.id)
		BanReportTransactions().close(older.id, "no_action", STAFF)
		self.assertEqual(BanReportTransactions().find(BAN_ID, 1).id, newer.id)
		self.assertIsNone(BanReportTransactions().find(USER + OTHER_GUILD, 1))

	def test_an_unknown_outcome_is_refused(self) :
		with self.assertRaises(ValueError) :
			BanReportTransactions().close(self.report.id, "deleted_everything", STAFF)


# ============================================================
class DeletedWithTheBan(_DatabaseTest) :
	"""A report never outlives its ban record."""

	def setUp(self) :
		super().setUp()
		BanTransactions().add(SOMEONE_ELSE, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
		BanReportTransactions().add(BAN_ID, USER, GUILD, "The ban is not mine")
		BanReportTransactions().add(BAN_ID, USER, GUILD, "Again")
		BanReportTransactions().add(SOMEONE_ELSE + GUILD, SOMEONE_ELSE, GUILD, "Another ban")

	def assertOnlyTheOtherReportLeft(self) :
		self.assertEqual(_reports(BAN_ID), [])
		self.assertEqual([row.ban_id for row in _reports()], [SOMEONE_ELSE + GUILD])

	def backdate_unban(self, days) :
		BanTransactions().delete_soft(BAN_ID)
		with BanTransactions().createsession() as session :
			session.execute(update(Bans).where(Bans.ban_id == BAN_ID)
			                .values(deleted_at=datetime.now() - timedelta(days=days)))
			session.commit()

	async def purge(self) :
		cog = DatabaseTasks.__new__(DatabaseTasks)
		cog.bot = MagicMock()
		with patch("modules.databasetasks.staffcopies.delete_copies", new=AsyncMock()), \
				patch("modules.databasetasks.asyncio.sleep", new=AsyncMock()) :
			await DatabaseTasks.delete_old_bans.coro(cog)

	def test_hard_delete(self) :
		self.assertTrue(BanTransactions().delete_permanent(BAN_ID, reason="test"))
		self.assertOnlyTheOtherReportLeft()

	async def test_an_unban_keeps_them_until_the_30_day_purge(self) :
		self.backdate_unban(days=29)
		await self.purge()
		self.assertEqual(len(_reports(BAN_ID)), 2)
		self.backdate_unban(days=31)
		await self.purge()
		self.assertOnlyTheOtherReportLeft()

	async def test_erasure_and_retention_expiry(self) :
		for code in ("erasure", retention.EXPIRED) :
			with self.subTest(code=code) :
				if not BanTransactions().get(BAN_ID, override=True) :
					BanTransactions().add(USER, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
					BanReportTransactions().add(BAN_ID, USER, GUILD, "Report")
				with patch.object(BanController, "revoke_bans", new=AsyncMock()), \
						patch("classes.ban.retention.staffcopies.delete_copies", new=AsyncMock()) :
					await retention.remove_ban(MagicMock(), BAN_ID, code, notify=False)
				self.assertOnlyTheOtherReportLeft()

	def test_a_re_add_replacing_a_soft_deleted_record(self) :
		BanTransactions().delete_soft(BAN_ID)
		BanTransactions().add(USER, GUILD, "Spammed invites", "mod (1)", remove_deleted=True)
		self.assertIsNotNone(BanTransactions().get(BAN_ID, override=True))
		self.assertOnlyTheOtherReportLeft()

	def test_a_server_purge(self) :
		self.assertTrue(ServerTransactions().delete_permanent(GUILD))
		self.assertEqual(_reports(), [])

	def test_a_direct_delete_cascades_in_the_database(self) :
		with BanTransactions().createsession() as session :
			session.execute(delete(Bans).where(Bans.ban_id == BAN_ID))
			session.commit()
		self.assertOnlyTheOtherReportLeft()


# ============================================================
class InTheExport(_DatabaseTest) :
	"""/dev export_user: the user's own reports in full, and reports about the user's bans."""

	def setUp(self) :
		super().setUp()
		BanTransactions().add(SOMEONE_ELSE, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
		BanTransactions().add(SOMEONE_ELSE, OTHER_GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
		own = BanReportTransactions().add(BAN_ID, USER, GUILD, "My ban is wrong")
		BanReportTransactions().close(own.id, "ban_edited", STAFF)
		# The user reports someone else's ban, and someone else reports the user's ban.
		BanReportTransactions().add(SOMEONE_ELSE + GUILD, USER, GUILD, "Their ban is wrong")
		BanReportTransactions().add(BAN_ID, SOMEONE_ELSE, GUILD, "That user's ban is wrong")
		# Not about the user at all.
		BanReportTransactions().add(SOMEONE_ELSE + OTHER_GUILD, SOMEONE_ELSE, OTHER_GUILD, "Unrelated")

	async def test_export_includes_them(self) :
		with patch.object(subject_export, "legacy_appeal_rows", return_value=[]), \
				patch.object(subject_export, "blacklist_rows", return_value=[]) :
			export = await subject_export.build(USER)
		rows = export["sections"]["ban_reports"]
		self.assertEqual([(row["reason"], row["role"]) for row in rows], [
			("My ban is wrong", "both"), ("Their ban is wrong", "reporter"), ("That user's ban is wrong", "subject")])
		own = rows[0]
		self.assertEqual((own["status"], own["outcome"], own["handled_by"]), (HANDLED, "ban_edited", STAFF))
		self.assertEqual(own["ban_id"], str(BAN_ID))  # large ids as text
		self.assertEqual(own["server_name"], "Origin")
		self.assertTrue(own["created_at"].endswith("+00:00"), own["created_at"])
		self.assertIsNotNone(own["handled_at"])
		json.dumps(export)
		readme = subject_export.readme(export)
		self.assertIn("- ban_reports (3):", readme)
		self.assertIn("handled_by", readme)


if __name__ == "__main__" :
	unittest.main()
