"""The daily post of bans that wait for evidence, and its Verify and Hide buttons (real database, Discord mocked)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes import tasks
from classes.bans import Bans
from database.transactions.BanReportTransactions import HANDLED, WAITING
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED, AWAITING_EVIDENCE, DISPUTED, PENDING, REJECTED, VERIFIED
from test_evidence_request import (BAN_ID, BANS_CHANNEL, DENIED_CHANNEL, FlowTestCase as _Flow, GUILD, REPORT_TEXT, STAFF,
                                   USER)
from view.buttons.evidencewaitbuttons import EvidenceWaitButtons

MODULE = "view.buttons.evidencewaitbuttons"


class WaitCase(_Flow) :
	"""A bot with one ban, and helpers to run the daily post and press its buttons."""

	def setUp(self) :
		super().setUp()
		self.bot.BANCHANNEL = BANS_CHANNEL
		self.bot.guilds = []
		self.channel = self.channels[BANS_CHANNEL]

	def add_proof(self) :
		ProofTransactions().add(ban_id=BAN_ID, user_id=USER, proof="proof", attachments=[])

	async def daily(self, limit=100) :
		"""Runs the daily post. Returns (the posts as send kwargs, the plain messages)."""
		self.channel.send.reset_mock()
		queued = []
		with patch("classes.tasks.queue") as queue, patch("classes.tasks.send_message", new=AsyncMock()) as send :
			queue.return_value.add.side_effect = lambda coro, *a, **k : queued.append(coro)
			await tasks.pending_bans(self.bot, limit=limit)
			for coro in queued :
				await coro
		return [call.kwargs for call in self.channel.send.await_args_list], [call.args[1] for call in send.await_args_list]

	async def press(self, button, evidence=False, staff=True, during=None) :
		"""Presses a button. evidence: what staff send when asked; during: runs while that prompt is open."""
		interaction = MagicMock(client=self.bot)
		interaction.user.id, interaction.user.name = STAFF, "staffer"
		interaction.response.defer = AsyncMock()
		interaction.message.edit = AsyncMock()
		embed = discord.Embed(title="member was banned")
		embed.set_footer(text=f"Ban ID: {BAN_ID}")
		interaction.message.embeds = [embed]

		async def ask(*_) :
			if during :
				during()
			return evidence

		async def store(*_) :
			self.add_proof()
			return [], SimpleNamespace(id=1)

		with patch(f"{MODULE}.AccessControl") as access, patch(f"{MODULE}.send_response", new=AsyncMock()) as respond, \
				patch(f"{MODULE}.ask_for_message", new=AsyncMock(side_effect=ask)) as self.asked, \
				patch(f"{MODULE}.EvidenceController.create_evidence_entry", new=AsyncMock(side_effect=store)) as self.stored, \
				patch(f"{MODULE}.queue"), patch.object(Bans, "notify_origin_server", new=MagicMock()), \
				patch.object(Bans, "check_guilds", autospec=True, side_effect=Bans.check_guilds) as self.shared, \
				patch.object(Bans, "send_to_ban_channel", new=MagicMock()), \
				patch("classes.bans.inform_user", new=MagicMock()) :
			access.return_value.access_all.return_value = staff
			view = EvidenceWaitButtons()
			await getattr(view, button).callback(interaction)
			self.view_untouched = not any(child.disabled for child in view.children)
		self.interaction = interaction
		return respond.await_args.args[1] if respond.await_args else None


# ============================================================
class DailyPost(WaitCase) :
	"""Which bans the daily post lists."""

	async def test_a_waiting_ban_is_posted_with_the_buttons(self) :
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		posts, messages = await self.daily()
		self.assertEqual(len(posts), 1)
		self.assertIsInstance(posts[0]["view"], EvidenceWaitButtons)
		self.assertIn(str(BAN_ID), posts[0]["embed"].footer.text)
		self.assertIn("Awaiting evidence", posts[0]["embed"].fields[1].value)
		self.assertIn("No pending bans", messages[0])
		self.assertIn("1 of 1", messages[1])

	async def test_posting_a_reported_ban_does_not_put_it_in_review(self) :
		await self.report()
		posts, _ = await self.daily()
		self.assertEqual(len(posts), 1)
		self.assertNotIn(REPORT_TEXT, str(posts[0]["embed"].to_dict()))
		self.assertEqual(self.states(), [(WAITING, None)])
		self.assertEqual(self.bans.get_all_pending(), [])

	async def test_a_disputed_ban_with_evidence_is_only_in_the_review_queue(self) :
		await self.report()
		await self.add_evidence()
		self.assertEqual(self.bans.get_awaiting_evidence(), [])
		posts, _ = await self.daily()
		self.assertEqual(len(posts), 1)
		self.assertNotIsInstance(posts[0]["view"], EvidenceWaitButtons)

	async def test_other_bans_are_left_out(self) :
		for status in (APPROVED, PENDING, VERIFIED, REJECTED) :
			self.bans.set_status(BAN_ID, status)
			self.assertEqual(self.bans.get_awaiting_evidence(), [])
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		ServerTransactions().update(GUILD, hidden=True)
		self.assertEqual(self.bans.get_awaiting_evidence(), [])

	async def test_the_longest_waiting_come_first_up_to_the_limit(self) :
		self.bans.add(USER + 1, GUILD, "Later", "mod (1)", status=APPROVED, approved_by="t")
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		self.bans.set_status(USER + 1 + GUILD, AWAITING_EVIDENCE)
		posts, messages = await self.daily(limit=1)
		self.assertIn(str(BAN_ID), posts[0]["embed"].footer.text)
		self.assertEqual(len(posts), 1)
		self.assertIn("1 of 2", messages[-1])

	async def test_a_server_banwatch_left_is_still_posted(self) :
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		del self.guilds[GUILD]
		posts, _ = await self.daily()
		self.assertIn("Origin (BanWatch is no longer", posts[0]["embed"].title)


# ============================================================
class Buttons(WaitCase) :
	"""Deciding on a waiting ban without its server."""

	async def test_verify_with_evidence_on_record_shares_the_ban(self) :
		self.add_proof()
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		await self.press("verify")
		self.asked.assert_not_awaited()
		self.shared.assert_awaited_once()
		self.assertEqual((self.ban().status, self.ban().approved_by), (VERIFIED, f"staffer ({STAFF})"))
		self.assertEqual(self.bans.get_history(BAN_ID)[-1].old_status, AWAITING_EVIDENCE)
		self.assertEqual(len(self.bans.get_all_user(USER)), 1)
		self.assertTrue(all(child.disabled for child in self.interaction.message.edit.await_args.kwargs["view"].children))
		self.assertTrue(self.view_untouched)  # one registered view serves every post

	async def test_verify_asks_for_missing_evidence_first(self) :
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		await self.press("verify")  # cancelled
		self.assertEqual(self.ban().status, AWAITING_EVIDENCE)
		self.shared.assert_not_awaited()
		await self.press("verify", evidence=MagicMock())
		self.stored.assert_awaited_once()
		self.assertEqual((self.ban().status, len(self.ban().proof)), (VERIFIED, 1))

	async def test_a_decision_made_during_the_prompt_stands(self) :
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		answer = await self.press("verify", evidence=MagicMock(), during=lambda : self.bans.set_status(BAN_ID, REJECTED))
		self.assertIn("now rejected", answer)
		self.stored.assert_not_awaited()
		self.assertEqual(self.ban().status, REJECTED)

	async def test_verify_closes_the_report(self) :
		await self.report()
		await self.press("verify", evidence=MagicMock())
		self.assertEqual((self.ban().status, self.states()), (VERIFIED, [(HANDLED, "ban_shared")]))

	async def test_hide_rejects_the_ban_and_closes_the_report(self) :
		await self.report()
		self.channels[DENIED_CHANNEL].send.reset_mock()
		await self.press("hide")
		self.assertHidden()
		self.assertEqual((self.ban().status, self.states()), (REJECTED, [(HANDLED, "ban_hidden")]))
		self.channels[DENIED_CHANNEL].send.assert_awaited_once()

	async def test_an_old_post_changes_nothing(self) :
		for button in ("verify", "hide") :
			self.bans.set_status(BAN_ID, APPROVED)
			self.assertIn("no longer waits", await self.press(button))
			self.bans.set_status(BAN_ID, PENDING)
			self.assertIn("review queue", await self.press(button))
			self.assertEqual(self.ban().status, PENDING)

	async def test_only_staff_can_decide(self) :
		self.bans.set_status(BAN_ID, AWAITING_EVIDENCE)
		for button in ("verify", "hide") :
			self.assertIn("permission", await self.press(button, staff=False))
		self.assertEqual(self.ban().status, AWAITING_EVIDENCE)

	async def test_verify_needs_the_server(self) :
		self.bans.set_status(BAN_ID, DISPUTED)
		del self.guilds[GUILD]
		self.assertIn("no longer in this server", await self.press("verify"))
		self.assertEqual(self.ban().status, DISPUTED)


del _Flow, WaitCase
