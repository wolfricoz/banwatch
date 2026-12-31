"""From /appeal report to an evidence request and back to review, against a real database with Discord mocked.

- A report makes the ban disputed (hidden), withdraws its copies and asks the server for evidence, but only when nobody checked the ban
  yet: not when it is verified, has evidence, was checked after an earlier report, or is already hidden.
- The server is told that the ban is disputed, not what the report says. The reporter hears whether the ban is hidden, and later the outcome.
- Evidence puts the ban in the review queue with the report next to it; it stays disputed until staff decide, and
  that closes the report.
- Without evidence the ban stays hidden, for 90 days from the request. It also stays hidden when the server can't be
  asked: no usable mod channel, BanWatch left the server, or Discord refuses the message.
"""
import logging
import os
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from sqlalchemy import update

from classes import banreports, evidencerequest
from classes.ban import retention
from classes.bans import Bans
from classes.evidence import EvidenceController
from classes.tasks import queue_ban_for_review
from database.current import Bans as BanTable, create_bot_database, drop_bot_database
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanReportTransactions import BanReportTransactions, HANDLED, OPEN, REVIEW, WAITING
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from modules.Appeals import Appeals
from resources.bans.ban_status import APPROVED, DISPUTED, HIDDEN, PENDING, REJECTED, VERIFIED
from view.buttons import reportbuttons
from view.buttons.banapproval import BanApproval
from view.buttons.reportbuttons import ReportButtons
from view.v2.EvidenceSubmission import EvidenceUI

GUILD = 400000000000000001
OTHER = 512000000000000000
USER = 200000000000000002
STAFF = 12
BAN_ID = USER + GUILD
REPORT_TEXT = "I was never in that voice channel"
BANS_CHANNEL, DENIED_CHANNEL, EVIDENCE_CHANNEL = 42, 43, 44


class FlowTestCase(unittest.IsolatedAsyncioTestCase) :
	"""One shared ban with a copy in another server, and a bot whose channels are mocks."""

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		for guild_id, name in ((GUILD, "Origin"), (OTHER, "Other")) :
			ServerTransactions().add(guild_id, "owner", name, 100, "invite")
		self.bans, self.reports = BanTransactions(), BanReportTransactions()
		self.bans.add(USER, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
		BanMessageTransactions().add_ban_message(BAN_ID, OTHER, 501)

		self.user = MagicMock(id=USER)
		self.user.send = AsyncMock()
		self.user.__str__ = lambda _ : "member"
		self.origin = MagicMock(id=GUILD)
		self.origin.__str__ = lambda _ : "Origin"
		self.origin.owner.name = "owner"
		self.guilds = {GUILD : self.origin, OTHER : MagicMock(id=OTHER)}
		self.channels = {channel : MagicMock(id=channel) for channel in (BANS_CHANNEL, DENIED_CHANNEL)}
		for channel in self.channels.values() :
			channel.send = AsyncMock(return_value=MagicMock(id=7000))
		self.bot = MagicMock(DENIALCHANNEL=DENIED_CHANNEL)
		self.bot.get_guild.side_effect = self.guilds.get
		self.bot.get_channel.side_effect = self.channels.get
		self.bot.get_user.return_value = self.user
		self.bot.fetch_user = AsyncMock(return_value=self.user)

		stack = ExitStack()
		self.addCleanup(stack.close)
		self.patch = lambda target, **kw : stack.enter_context(patch(target, **kw))
		self.mod_channel = MagicMock()
		self.mod_channel.send = AsyncMock()
		self.resolve = self.patch("classes.evidencerequest.resolve_ban_channel",
		                          new=AsyncMock(return_value=self.mod_channel))
		self.warn = self.patch("classes.evidencerequest.warn_missing_ban_channel", new=AsyncMock())
		self.patch("classes.staffcopies.track", new=AsyncMock())
		self.patch("classes.bans.ConfigData").return_value.get_channel = AsyncMock(return_value=MagicMock())
		self.patch("classes.bans.queue")
		self.delete_copy = self.patch("classes.bans.Bans.delete_message", new=MagicMock())
		stack.enter_context(patch.dict(os.environ, {"BANS" : str(BANS_CHANNEL), "EVIDENCE" : str(EVIDENCE_CHANNEL)}))

	def ban(self) :
		return self.bans.get(BAN_ID, override=True)

	def states(self) -> list :
		return [(report.status, report.outcome) for report in self.reports.get_by_ban(BAN_ID)]

	def assertHidden(self) :
		self.assertTrue(self.ban().hidden)
		self.assertEqual(self.bans.get_all_user(USER), [])  # what other servers find

	async def report(self) :
		"""Runs /appeal report. Returns (the staff post's embed, the answer to the reporter)."""
		interaction = MagicMock()
		interaction.user.id, interaction.user.name = USER, "reporter"
		interaction.followup.send = AsyncMock()
		with patch("modules.Appeals.ConfigData") as config, \
				patch("modules.Appeals.inputmodal.send_modal", new=AsyncMock(return_value=REPORT_TEXT)), \
				patch("modules.Appeals.send_message", new=AsyncMock(return_value=MagicMock(id=900))) as post :
			config.return_value.get_key.return_value = False
			await Appeals.report.callback(Appeals(self.bot), interaction, str(GUILD))
		return post.await_args.kwargs["embed"], interaction.followup.send.await_args.args[0]

	def request_text(self) -> str :
		"""Everything the server reads in the evidence request."""
		view = self.mod_channel.send.await_args.kwargs["view"]
		return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))

	async def add_evidence(self) :
		"""The server adds text evidence. Returns the embed of the review post."""
		interaction = MagicMock(client=self.bot)
		stored = MagicMock(attachments=[])
		with patch("classes.evidence.send_message", new=MagicMock(return_value=stored)) as send, \
				patch.object(EvidenceController, "create_evidence_entry_standalone", new=AsyncMock(
					return_value=([], SimpleNamespace(id=1, proof="proof")))), \
				patch("classes.evidence.queue"), patch("classes.evidence.staffcopies.send_tracked", new=MagicMock()) :
			ProofTransactions().add(ban_id=BAN_ID, user_id=USER, proof="proof", attachments=[])
			await EvidenceController.add_evidence_standalone(interaction, BAN_ID, self.user, "proof", [])
		return [call.kwargs["embed"] for call in send.call_args_list if "embed" in call.kwargs][-1]

	def told(self) -> list[str] :
		"""The DMs the reporter got."""
		return [call.kwargs["embed"].description for call in self.user.send.await_args_list]


# ============================================================
class AutomaticRequest(FlowTestCase) :
	"""A report about a ban nobody checked starts the evidence request by itself."""

	async def test_the_ban_is_hidden_and_its_copies_are_withdrawn(self) :
		before = datetime.now(tz=timezone.utc) - timedelta(seconds=5)
		embed, answer = await self.report()
		self.assertHidden()
		self.assertEqual(BanMessageTransactions().get_by_ban_id(BAN_ID), [])
		self.delete_copy.assert_called_once()
		self.assertIsNone(self.delete_copy.call_args.kwargs["reason"])  # a reply would name the user
		self.assertEqual(self.ban().status, DISPUTED)
		requested = self.ban().status_changed_at.replace(tzinfo=timezone.utc)
		self.assertGreaterEqual(requested, before)
		self.assertEqual(self.states(), [(WAITING, None)])
		self.assertIsNotNone(self.reports.get_by_ban(BAN_ID)[0].request_sent_at)
		self.assertIn("hidden from other servers", answer)
		self.assertIn("still stands", answer)
		self.assertIn("Nothing to do until evidence arrives", embed.fields[-1].value)

	async def test_the_server_hears_that_it_is_disputed_but_not_why(self) :
		await self.report()
		text = self.request_text()
		self.assertIn("The banned user disputes this ban", text)
		self.assertIn("add evidence", text)
		self.assertIn(str(BAN_ID), text)
		self.assertNotIn(REPORT_TEXT, text)

	async def test_a_pending_ban_leaves_the_queue_hidden(self) :
		self.bans.set_status(BAN_ID, PENDING)
		await self.report()
		ban = self.ban()
		self.assertEqual((ban.status, ban.approved_by), (DISPUTED, evidencerequest.REPORT_APPROVER))
		self.assertEqual(self.bans.get_all_pending(), [])

	async def test_a_long_reason_still_fits_the_request(self) :
		self.bans.update(BAN_ID, reason="x" * 4096)
		embed, _ = await self.report()
		self.assertLess(len(self.request_text()), 4000)
		self.assertLessEqual(max(len(field.value) for field in embed.fields), 1024)
		self.assertEqual(self.states(), [(WAITING, None)])

	async def test_a_second_report_joins_the_open_request(self) :
		await self.report()
		started = self.ban().status_changed_at
		_, answer = await self.report()
		self.mod_channel.send.assert_awaited_once()
		self.assertEqual(self.ban().status_changed_at, started)
		self.assertEqual(self.states(), [(WAITING, None)] * 2)
		self.assertTrue(all(report.request_sent_at for report in self.reports.get_by_ban(BAN_ID)))
		self.assertIn("hidden from other servers", answer)


# ============================================================
class LeftToStaff(FlowTestCase) :
	"""A report does not hide a ban by itself when that ban was checked before, or is not shared anyway."""

	async def assertNotStarted(self, reason, answer_part="stays as it is") :
		before = self.ban()
		embed, answer = await self.report()
		after = self.ban()
		self.assertEqual((after.status, after.status_changed_at), (before.status, before.status_changed_at))
		self.mod_channel.send.assert_not_awaited()
		self.delete_copy.assert_not_called()
		self.assertEqual(self.states()[-1], (OPEN, None))
		self.assertIn(reason, embed.fields[-1].value)
		self.assertIn(answer_part, answer)

	async def test_a_verified_ban(self) :
		self.bans.set_status(BAN_ID, VERIFIED)
		await self.assertNotStarted("staff verified this ban")

	async def test_a_ban_with_evidence(self) :
		ProofTransactions().add(ban_id=BAN_ID, user_id=USER, proof="proof", attachments=[])
		await self.assertNotStarted("evidence on record")

	async def test_a_ban_checked_after_an_earlier_report(self) :
		earlier = self.reports.add(BAN_ID, USER, GUILD, "Earlier")
		self.reports.close(earlier.id, "no_action", STAFF)
		await self.assertNotStarted("already checked")

	async def test_a_ban_staff_made_visible_during_a_request(self) :
		await self.report()
		self.bans.unhide(BAN_ID)
		self.mod_channel.send.reset_mock()
		self.delete_copy.reset_mock()
		await self.assertNotStarted("already checked")

	async def test_a_ban_that_is_already_hidden(self) :
		self.bans.set_status(BAN_ID, HIDDEN)
		await self.assertNotStarted("already can't see", "already can't see")

	async def test_a_ban_of_a_hidden_server(self) :
		ServerTransactions().update(GUILD, hidden=True)
		await self.assertNotStarted("already can't see", "already can't see")

	async def test_a_lifted_ban(self) :
		self.bans.delete_soft(BAN_ID)
		await self.assertNotStarted("already lifted")


# ============================================================
class NotDelivered(FlowTestCase) :
	"""The server can't be asked: the ban is hidden all the same, and staff see that nobody was asked."""

	async def assertUndelivered(self, part) :
		embed, answer = await self.report()
		self.assertHidden()
		report = self.reports.get_by_ban(BAN_ID)[0]
		self.assertEqual((report.status, report.request_sent_at), (WAITING, None))
		self.assertIn(part, embed.fields[-1].value)
		self.assertIn("Request evidence", embed.fields[-1].value)
		self.assertIn("not delivered", banreports.state_line(report))
		self.assertIn("hidden from other servers", answer)

	async def test_no_usable_mod_channel(self) :
		self.resolve.return_value = None
		await self.assertUndelivered("no usable mod channel")
		self.warn.assert_awaited_once()

	async def test_banwatch_left_the_server(self) :
		del self.guilds[GUILD]
		await self.assertUndelivered("no longer in this server")

	async def test_discord_refuses_the_message(self) :
		self.mod_channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "down")
		await self.assertUndelivered("could not be delivered")

	async def test_withdrawing_copies_fails(self) :
		with patch.object(Bans, "revoke_bans", new=AsyncMock(side_effect=RuntimeError("down"))) :
			await self.report()
		self.assertHidden()
		self.mod_channel.send.assert_awaited_once()

	async def test_the_report_reaches_staff_when_the_request_breaks(self) :
		with patch("modules.Appeals.evidencerequest.request", new=AsyncMock(side_effect=RuntimeError("bug"))) :
			embed, answer = await self.report()
		self.assertIn("Failed to start", embed.fields[-1].value)
		self.assertIn("staff will read your report", answer)


# ============================================================
class Review(FlowTestCase) :
	"""Evidence brings the ban back to staff with the report; their decision closes it."""

	def approval(self) :
		view = BanApproval.__new__(BanApproval)
		view.bot, view.wait_id, view.silent, view.create_thread = self.bot, BAN_ID, False, False
		view.update_embed, view.send_feedback = AsyncMock(), MagicMock()
		return view

	async def press(self, button) :
		interaction = MagicMock()
		interaction.user.id = STAFF
		interaction.response.defer = AsyncMock()
		queued = []
		with patch("view.buttons.banapproval.queue") as queue, \
				patch("view.buttons.banapproval.send_response", new=MagicMock()) as respond, \
				patch("view.buttons.banapproval.inform_user", new=MagicMock()), \
				patch("classes.bans.inform_user", new=MagicMock()), \
				patch("classes.bans.ConfigData") as config, \
				patch.object(Bans, "send_to_ban_channel", new=MagicMock()) :
			config.return_value.get_key.return_value = False
			respond.side_effect = AsyncMock()
			queue.return_value.add.side_effect = lambda coro, *a, **k : queued.append(coro)
			self.bot.guilds = []
			view = self.approval()
			await getattr(BanApproval, button)(view, interaction, MagicMock())
			for coro in queued :
				if hasattr(coro, "__await__") :
					await coro

	async def test_evidence_brings_back_the_review_with_the_report(self) :
		await self.report()
		embed = await self.add_evidence()
		ban = self.ban()
		self.assertEqual(ban.status, DISPUTED)
		self.assertEqual([queued.ban_id for queued in self.bans.get_all_pending()], [BAN_ID])
		self.assertEqual(self.bans.get_all_user(USER), [])  # in review: still not visible to other servers
		self.assertIn(REPORT_TEXT, embed.fields[-1].value)
		self.assertEqual(self.states(), [(REVIEW, None)])

	async def test_a_report_during_the_review_joins_it(self) :
		await self.report()
		await self.add_evidence()
		_, answer = await self.report()
		self.assertEqual(self.states(), [(REVIEW, None)] * 2)
		self.assertIn("being reviewed", answer)
		self.mod_channel.send.assert_awaited_once()

	async def test_approving_shares_the_ban_and_closes_the_reports(self) :
		for button in ("verify", "approve_no_proof") :
			with self.subTest(button=button) :
				self.setUp_again()
				await self.report()
				await self.report()
				await self.add_evidence()
				if button == "verify" :
					# Unreviewed evidence is not enough to verify a ban.
					await self.press(button)
					self.assertEqual(self.ban().status, DISPUTED)
					proofs = ProofTransactions()
					proofs.mark(proofs.get(ban_id=BAN_ID, staff=True)[0].id, "public", STAFF, "pending")
				await self.press(button)
				ban = self.ban()
				self.assertEqual(ban.status, VERIFIED if button == "verify" else APPROVED)
				self.assertEqual(self.bans.get_history(BAN_ID)[-1].old_status, DISPUTED)
				self.assertEqual(self.states(), [(HANDLED, "ban_shared")] * 2)
				self.assertEqual(self.reports.get_by_ban(BAN_ID)[0].handled_by, STAFF)
				self.assertEqual(len(self.told()), 1)  # one DM, not one per report
				self.assertIn("can see the ban again", self.told()[0])

	def setUp_again(self) :
		"""A fresh ban for the next subtest."""
		self.bans.delete_permanent(BAN_ID, reason="test")
		self.bans.add(USER, GUILD, "Spammed invites", "mod (1)", status=APPROVED, approved_by="t")
		self.user.send.reset_mock()

	async def test_hiding_keeps_it_hidden_and_closes_the_report(self) :
		await self.report()
		await self.add_evidence()
		await self.press("hidesilent")
		self.assertHidden()
		self.assertEqual(self.states(), [(HANDLED, "ban_hidden")])
		self.assertIn("stays hidden", self.told()[0])
		self.assertEqual(self.ban().status, REJECTED)

	async def test_staff_making_the_ban_visible_ends_the_request(self) :
		from modules.Staff import Staff
		await self.report()
		interaction = MagicMock()
		interaction.user.id = STAFF
		interaction.response.defer = AsyncMock()
		interaction.followup.send = AsyncMock()
		await Staff.banvisibility.callback(Staff(self.bot), interaction, str(BAN_ID), False)
		self.assertFalse(self.ban().hidden)
		self.assertEqual(self.states(), [(HANDLED, "ban_shared")])
		self.assertIn("can see the ban again", self.told()[0])

	async def test_the_review_buttons_wait_for_the_server(self) :
		await self.report()  # no evidence yet: an old review post can't decide on it
		await self.press("approve_no_proof")
		self.assertEqual(self.ban().status, DISPUTED)
		self.assertEqual(self.states(), [(WAITING, None)])

	async def test_bulk_approval_leaves_a_disputed_ban(self) :
		await self.report()
		await self.add_evidence()
		self.assertFalse(await Bans().approve_ban(self.bot, self.ban()))
		self.assertEqual(self.ban().status, DISPUTED)

	async def test_an_open_request_is_not_closed_while_the_ban_is_hidden(self) :
		await self.report()
		self.assertEqual(await banreports.decided(self.bot, BAN_ID, STAFF), 0)
		self.assertEqual(self.states(), [(WAITING, None)])

	async def test_a_failed_dm_does_not_undo_the_decision(self) :
		self.user.send.side_effect = discord.Forbidden(MagicMock(status=403), "closed")
		await self.report()
		await self.add_evidence()
		await self.press("hidesilent")
		self.assertEqual(self.states(), [(HANDLED, "ban_hidden")])

	async def test_a_decision_leaves_a_report_nobody_saw_with_the_ban(self) :
		self.reports.add(BAN_ID, USER, GUILD, REPORT_TEXT)
		self.assertEqual(await banreports.decided(self.bot, BAN_ID, STAFF), 0)
		self.assertEqual(self.states(), [(OPEN, None)])

	async def test_the_queue_rebuilt_after_a_restart_shows_the_report(self) :
		await self.report()
		await self.add_evidence()
		self.channels[BANS_CHANNEL].send = MagicMock()
		with patch("classes.tasks.queue"), patch("classes.tasks.staffcopies.send_tracked", new=MagicMock()) :
			self.assertTrue(await queue_ban_for_review(self.bot, self.ban(), channel=self.channels[BANS_CHANNEL]))
		embed = self.channels[BANS_CHANNEL].send.call_args.kwargs["embed"]
		self.assertIn(REPORT_TEXT, embed.fields[-1].value)


# ============================================================
class NoEvidence(FlowTestCase) :
	"""The server doesn't answer, or hides the ban itself."""

	def expired(self, days) :
		now = datetime.now(tz=timezone.utc) + timedelta(days=days)
		return [expiry.ban_id for expiry in retention.find_expired(self.bans.get_retention_rows(), now)]

	async def test_it_stays_hidden_for_90_days_from_the_request(self) :
		with self.bans.createsession() as session :
			session.execute(update(BanTable).where(BanTable.ban_id == BAN_ID)
			                .values(created_at=datetime.now(tz=timezone.utc) - timedelta(days=400)))
			session.commit()
		await self.report()
		self.assertHidden()
		self.assertEqual(self.expired(89), [])
		self.assertEqual(self.expired(91), [BAN_ID])
		self.assertEqual(self.states(), [(WAITING, None)])

	async def test_an_old_ban_hidden_any_other_way_keeps_the_old_rule(self) :
		with self.bans.createsession() as session :
			session.execute(update(BanTable).where(BanTable.ban_id == BAN_ID)
			                .values(created_at=datetime.now(tz=timezone.utc) - timedelta(days=400)))
			session.commit()
		self.bans.set_status(BAN_ID, HIDDEN)
		self.assertEqual(self.expired(0), [BAN_ID])

	async def test_the_server_hides_it_instead(self) :
		await self.report()
		view = EvidenceUI(None, None, None, None)
		view.ban, view.user, view.guild = self.ban(), self.user, self.origin
		interaction = MagicMock(client=self.bot)
		interaction.guild.id = GUILD
		interaction.message.delete = AsyncMock()
		with patch.object(view, "load_data", new=AsyncMock(return_value=True)), \
				patch("view.v2.EvidenceSubmission.send_response", new=AsyncMock()) :
			await view.hide(interaction)
		self.assertHidden()
		self.assertEqual(self.states(), [(HANDLED, "ban_hidden")])
		self.assertIsNone(self.reports.get_by_ban(BAN_ID)[0].handled_by)
		self.assertIn("closed automatically", self.channels[BANS_CHANNEL].send.await_args.args[0])
		self.assertIn("stays hidden", self.told()[0])


# ============================================================
class ClosingADispute(FlowTestCase) :
	"""A disputed ban needs a decision on the ban; closing its report alone would leave it in limbo."""

	async def close(self, outcome) :
		report = self.reports.get_by_ban(BAN_ID)[0]
		interaction = MagicMock(client=self.bot)
		interaction.user.id, interaction.user.name = STAFF, "staffer"
		interaction.response.edit_message = AsyncMock()
		interaction.followup.send = AsyncMock()
		picker = reportbuttons.ReportOutcome(report.id)
		picker.select._values = [outcome]
		with patch.object(reportbuttons, "AccessControl") as access :
			access.return_value.access_all.return_value = True
			await picker.pick(interaction)
		return interaction.response.edit_message.await_args.kwargs["content"]

	async def test_other_outcomes_are_refused(self) :
		await self.report()
		for outcome in ("no_action", "ban_edited", "ban_shared") :
			with self.subTest(outcome=outcome) :
				self.assertIn("This ban is disputed", await self.close(outcome))
		self.assertEqual(self.ban().status, DISPUTED)
		self.assertEqual(self.states(), [(WAITING, None)])

	async def test_ban_hidden_rejects_the_ban_and_closes_every_report(self) :
		await self.report()
		await self.report()
		await self.close("ban_hidden")
		self.assertEqual((self.ban().status, self.bans.get_history(BAN_ID)[-1].changed_by), (REJECTED, "staffer (12)"))
		self.assertEqual(self.states(), [(HANDLED, "ban_hidden")] * 2)
		self.assertEqual(len(self.told()), 1)

	async def test_an_undisputed_ban_only_closes_the_report(self) :
		self.bans.set_status(BAN_ID, VERIFIED)
		await self.report()
		await self.close("no_action")
		self.assertEqual(self.ban().status, VERIFIED)
		self.assertEqual(self.states(), [(HANDLED, "no_action")])


# ============================================================
class StaffButton(FlowTestCase) :
	""""Request evidence" on the staff post of a report."""

	async def press(self, staff=True, message="Please add evidence.") :
		interaction = MagicMock(client=self.bot)
		interaction.user.id = STAFF
		interaction.message.embeds = [SimpleNamespace(footer=SimpleNamespace(text=str(BAN_ID)))]
		interaction.followup.send = AsyncMock()
		with patch.object(reportbuttons, "AccessControl") as access, \
				patch.object(reportbuttons, "choose_message", new=AsyncMock(return_value=message)), \
				patch.object(reportbuttons, "send_message", new=AsyncMock()) as post, \
				patch.object(reportbuttons, "send_response", new=AsyncMock()) as refuse :
			access.return_value.access_all.return_value = staff
			await ReportButtons().request_evidence.callback(interaction)
		return post, refuse

	async def test_it_starts_the_request_on_a_verified_ban_and_tells_the_reporter(self) :
		self.bans.set_status(BAN_ID, VERIFIED)
		await self.report()
		post, _ = await self.press()
		self.assertHidden()
		self.assertEqual(self.ban().status, DISPUTED)
		self.assertEqual(self.states(), [(WAITING, None)])
		self.assertIn("The banned user disputes this ban", self.request_text())
		self.assertIn("Please add evidence.", self.request_text())
		self.assertIn("was asked for evidence", post.await_args.args[1])
		self.assertIn("now hidden", self.told()[0])

	async def test_it_can_send_an_open_request_again(self) :
		self.resolve.return_value = None
		await self.report()
		self.resolve.return_value = self.mod_channel
		await self.press()
		self.mod_channel.send.assert_awaited_once()
		self.assertIsNotNone(self.reports.get_by_ban(BAN_ID)[0].request_sent_at)
		self.assertEqual(self.told(), [])  # the reporter already knows it is hidden

	async def test_it_refuses_a_ban_that_was_hidden_already(self) :
		self.bans.set_status(BAN_ID, HIDDEN)
		_, refuse = await self.press()
		self.assertIn("Nothing was changed", refuse.await_args.args[1])
		self.mod_channel.send.assert_not_awaited()

	async def test_only_staff(self) :
		_, refuse = await self.press(staff=False)
		refuse.assert_awaited_once()
		self.assertFalse(self.ban().hidden)

	async def test_nothing_happens_without_a_message(self) :
		for message in (None, "") :
			await self.press(message=message)
		self.assertFalse(self.ban().hidden)


# ============================================================
class OpenReportList(FlowTestCase) :
	"""/staff reports, and the bulk approval that leaves reported bans out."""

	async def list(self) :
		from modules.Staff import Staff
		interaction = MagicMock()
		interaction.response.defer = AsyncMock()
		interaction.followup.send = AsyncMock()
		with patch("modules.Staff.send_response", new=AsyncMock()) as empty :
			await Staff.reports.callback(Staff(self.bot), interaction)
		if interaction.followup.send.await_args is None :
			return empty.await_args.args[1]
		return interaction.followup.send.await_args.args[0]

	async def test_it_lists_what_each_report_waits_for(self) :
		self.assertIn("no open reports", await self.list())
		await self.report()
		self.assertIn("**0** report(s) need staff, **1** wait for the server", await self.list())
		await self.add_evidence()
		text = await self.list()
		self.assertIn("**1** report(s) need staff", text)
		self.assertIn("in the review queue", text)
		self.assertNotIn(REPORT_TEXT, text)

	async def test_a_lifted_ban_is_not_listed(self) :
		await self.report()
		self.bans.delete_soft(BAN_ID)
		self.assertIn("no open reports", await self.list())

	async def test_bulk_approval_skips_a_reported_ban(self) :
		await self.report()
		await self.add_evidence()
		self.assertFalse(await Bans().approve_ban(self.bot, self.ban()))
		self.assertEqual(self.ban().status, DISPUTED)


if __name__ == "__main__" :
	unittest.main()
