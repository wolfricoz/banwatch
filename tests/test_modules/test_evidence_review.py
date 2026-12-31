"""Approval of evidence and the website's decisions: classes/evidencereview.py, classes/banreview.py, api/review.py.

The rules that matter: a decision made on an outdated view is refused, copies that other servers can read exist only
for public evidence of a shared ban, and the API trusts neither the staff id nor the server id it is given.
"""
import asyncio
import base64
import logging
import os
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from fastapi import HTTPException

from api import review
from classes import banreview, evidenceredaction, evidencereview, tasks
from classes.access import AccessControl
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanReportTransactions import BanReportTransactions, HANDLED, REVIEW, WAITING
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import (CONFIDENTIAL, HIDDEN, PENDING, PUBLIC, REMOVAL, ProofTransactions)
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from database.transactions.StaffTransactions import StaffTransactions
from resources.bans import ban_status
from view.buttons.evidencereview import EvidenceBanDecision, EvidenceDecision, MarkChoice, post_view, review_view

ORIGIN, OTHER = 395614061393477632, 395614061393477633
USER, MODERATOR, STAFF = 7, 11, 12
BAN_ID = USER + ORIGIN
QUEUE_CHANNEL, APPROVED_CHANNEL, DENIED_CHANNEL, EVIDENCE_CHANNEL = 21, 22, 23, 24
THREAD = 500


class ReviewTestCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(patch.dict(os.environ, {"EVIDENCE" : str(EVIDENCE_CHANNEL)}))
		for guild_id in (ORIGIN, OTHER) :
			ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		self.bans, self.proofs = BanTransactions(), ProofTransactions()
		self.bans.add(USER, ORIGIN, "Spammed invites", "staff", status=ban_status.APPROVED, approved_by="t")
		self.bans.update(BAN_ID, message=THREAD)
		StaffTransactions().add(STAFF, "rep")
		AccessControl().add_staff_to_dict()
		self.addCleanup(setattr, AccessControl(), "_staff", None)

		self.thread = MagicMock(spec=discord.Thread, id=THREAD)
		self.thread.send = AsyncMock(side_effect=lambda *a, **k : MagicMock(id=600 + self.thread.send.await_count))
		self.channels = {THREAD : self.thread}
		for channel_id in (QUEUE_CHANNEL, APPROVED_CHANNEL, DENIED_CHANNEL, EVIDENCE_CHANNEL) :
			channel = MagicMock(id=channel_id)
			channel.send = AsyncMock(return_value=MagicMock(id=channel_id * 100, channel=channel))
			channel.fetch_message = AsyncMock()
			channel.get_partial_message.return_value.delete = AsyncMock()
			self.channels[channel_id] = channel
		self.thread.get_partial_message.return_value.delete = AsyncMock()
		self.bot = MagicMock(BANCHANNEL=QUEUE_CHANNEL, APPROVALCHANNEL=APPROVED_CHANNEL, DENIALCHANNEL=DENIED_CHANNEL)
		self.bot.get_channel.side_effect = self.channels.get
		self.bot.fetch_user = AsyncMock(return_value=MagicMock(id=STAFF))

	def add(self, status=PENDING, **options) :
		options = {"submitted_by" : MODERATOR, "stored_message_id" : 900} | options
		evidence = self.proofs.add(BAN_ID, USER, "proof", ["http://example.com/a.png"], status=status, **options)
		return self.proofs.get_one(evidence.id)

	def deleted(self, channel_id) -> list :
		return [call.args[0] for call in self.channels[channel_id].get_partial_message.call_args_list]


class Decisions(ReviewTestCase) :
	"""What a decision does to the evidence and its copies in Discord."""

	async def test_a_decision_on_an_outdated_view_is_refused(self) :
		evidence = self.add()
		self.assertTrue(evidencereview.mark(evidence.id, HIDDEN, STAFF, PENDING))
		self.assertFalse(evidencereview.mark(evidence.id, PUBLIC, STAFF, PENDING))
		self.assertFalse(evidencereview.delete(evidence.id, STAFF, PENDING))
		stored = self.proofs.get_one(evidence.id)
		self.assertEqual((stored.status, stored.reviewed_by), (HIDDEN, STAFF))
		self.assertIsNotNone(stored.reviewed_at)

	async def test_staff_cannot_mark_evidence_pending(self) :
		with self.assertRaises(ValueError) :
			evidencereview.mark(self.add().id, PENDING, STAFF, PENDING)

	async def test_public_evidence_goes_to_the_thread_once(self) :
		evidence = self.add()
		evidencereview.mark(evidence.id, PUBLIC, STAFF, PENDING)
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.thread.send.assert_awaited_once()
		self.assertEqual(self.proofs.get_one(evidence.id).get_thread_messages(), [[THREAD, 601]])

	async def test_other_marks_stay_out_of_the_thread(self) :
		for status in (CONFIDENTIAL, HIDDEN) :
			evidence = self.add()
			evidencereview.mark(evidence.id, status, STAFF, PENDING)
			await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.thread.send.assert_not_awaited()

	async def test_public_evidence_waits_until_the_ban_is_shared(self) :
		for status, minor_status in ((ban_status.HIDDEN, None), (ban_status.PENDING, None), (ban_status.DISPUTED, None),
		                             (ban_status.APPROVED, "age")) :
			with self.subTest(status=status, minor_status=minor_status) :
				self.bans.set_status(BAN_ID, status)
				self.bans.update(BAN_ID, minor_status=minor_status)
				await evidencereview.after_mark(self.bot, self.add(PUBLIC).id, "staff")
		self.thread.send.assert_not_awaited()

	async def test_long_evidence_is_split_and_every_part_recorded(self) :
		evidence = self.proofs.add(BAN_ID, USER, "x" * 4000, [], submitted_by=MODERATOR, status=PUBLIC)
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.assertEqual(self.thread.send.await_count, 3)
		self.assertEqual(len(self.proofs.get_one(evidence.id).get_thread_messages()), 3)

	async def test_evidence_that_is_no_longer_public_leaves_the_thread(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601], [THREAD, 602]])
		evidencereview.mark(evidence.id, CONFIDENTIAL, STAFF, PUBLIC)
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.assertEqual(self.deleted(THREAD), [601, 602])
		self.assertEqual(self.proofs.get_one(evidence.id).get_thread_messages(), [])

	async def test_staff_are_told_about_an_old_copy_that_was_never_recorded(self) :
		evidence = self.add(PUBLIC, submitted_by=None)
		evidencereview.mark(evidence.id, HIDDEN, STAFF, PUBLIC)
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.assertIn(f"<#{THREAD}>", self.channels[QUEUE_CHANNEL].send.await_args.args[0])

	async def test_deleting_removes_the_row_the_copies_and_the_stored_files(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601]], review_message_id=700)
		evidence = self.proofs.get_one(evidence.id)
		self.assertTrue(evidencereview.delete(evidence.id, STAFF, PUBLIC))
		await evidencereview.after_delete(self.bot, evidence, "staff")
		self.assertIsNone(self.proofs.get_one(evidence.id))
		self.assertEqual((self.deleted(THREAD), self.deleted(EVIDENCE_CHANNEL), self.deleted(QUEUE_CHANNEL)), ([601], [900], [700]))

	async def test_a_closed_review_post_loses_its_buttons(self) :
		evidence = self.add()
		await evidencereview.post(self.bot, evidence)
		self.assertEqual(self.proofs.get_one(evidence.id).review_message_id, QUEUE_CHANNEL * 100)
		message = self.channels[QUEUE_CHANNEL].fetch_message.return_value = MagicMock(embeds=[discord.Embed()], edit=AsyncMock())
		evidencereview.mark(evidence.id, HIDDEN, STAFF, PENDING)
		await evidencereview.after_mark(self.bot, evidence.id, "staff")
		self.assertIsNone(message.edit.await_args.kwargs["view"])
		self.assertIsNone(self.proofs.get_one(evidence.id).review_message_id)

	async def test_removal_request_hides_the_evidence_and_asks_staff(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601]])
		self.assertTrue(evidencereview.request_removal(evidence.id, MODERATOR, PUBLIC))
		self.assertEqual(self.proofs.get(ban_id=BAN_ID, guild_id=OTHER), [])
		await evidencereview.after_removal_request(self.bot, evidence.id)
		self.assertEqual(self.deleted(THREAD), [601])
		self.assertIn("Removal requested", self.channels[QUEUE_CHANNEL].send.await_args.kwargs["embed"].title)

	async def test_who_may_request_removal(self) :
		self.assertIsNone(evidencereview.removal_refusal(self.add(PUBLIC), ORIGIN))
		self.assertIsNotNone(evidencereview.removal_refusal(self.add(PUBLIC), OTHER))
		self.assertIsNotNone(evidencereview.removal_refusal(self.add(HIDDEN), ORIGIN))
		self.assertIsNotNone(evidencereview.removal_refusal(self.add(REMOVAL), ORIGIN))
		self.assertIsNotNone(evidencereview.removal_refusal(None, ORIGIN))
		self.bans.update(BAN_ID, minor_status="age")
		self.assertIsNotNone(evidencereview.removal_refusal(self.add(PUBLIC), ORIGIN))


class Redaction(ReviewTestCase) :
	"""Replacing a picture, and removing every copy of the original."""

	def setUp(self) :
		super().setUp()
		self.bot.user.id = 1
		self.files = [self.file(501), self.file(502)]
		self.message = MagicMock(id=900, attachments=self.files)
		self.message.author.id = 1
		self.message.edit = AsyncMock(return_value=MagicMock(attachments=[self.file(777), self.files[1]]))
		self.channels[EVIDENCE_CHANNEL].fetch_message.return_value = self.message

	@staticmethod
	def file(file_id) :
		file = MagicMock(id=file_id, url=f"https://cdn.discordapp.com/attachments/24/{file_id}/chat.png?ex=1")
		file.filename = "chat.jpg"
		return file

	def add(self, status=PENDING, **options) :
		evidence = super().add(status, **options)
		self.proofs.replace_attachment(evidence.id, "a.png", self.files[0].url)
		return self.proofs.get_one(evidence.id)

	def replace(self, evidence_id, file_id=501) :
		return evidenceredaction.replace_file(self.bot, evidence_id, file_id, b"png", STAFF)

	def review_posts(self, footers: dict) -> None :
		"""Tracked posts in the review channel: message id -> footer."""
		posts = {}
		for message_id, footer in footers.items() :
			StaffChannelMessageTransactions().add(BAN_ID, QUEUE_CHANNEL, message_id)
			posts[message_id] = MagicMock(id=message_id, embeds=[MagicMock()] if footer else [])
			if footer :
				posts[message_id].embeds[0].footer.text = footer
		self.channels[QUEUE_CHANNEL].fetch_message.side_effect = posts.get

	async def test_only_the_chosen_file_is_replaced(self) :
		evidence = self.add(PUBLIC)
		self.assertIsNone(await self.replace(evidence.id))
		new, kept = self.message.edit.await_args.kwargs["attachments"]
		self.assertEqual((new.filename, kept), ("chat-redacted.png", self.files[1]))
		stored = self.proofs.get_one(evidence.id)
		self.assertEqual((stored.get_attachments(), stored.status), ([self.file(777).url], PUBLIC))

	async def test_nothing_changes_when_it_can_not_be_replaced(self) :
		evidence = self.add()
		self.assertEqual(await self.replace(evidence.id + 1), evidencereview.GONE)
		self.assertEqual(await self.replace(evidence.id, file_id=502), evidencereview.CHANGED)
		self.message.attachments = self.files[1:]
		self.assertEqual(await self.replace(evidence.id), evidenceredaction.NOT_FOUND)
		self.message.attachments = self.files
		self.message.author.id = 2
		self.assertEqual(await self.replace(evidence.id), evidenceredaction.NOT_FOUND)
		self.message.edit.assert_not_awaited()
		self.message.author.id = 1
		self.message.edit.side_effect = discord.HTTPException(MagicMock(status=413), "too large")
		self.assertEqual(await self.replace(evidence.id), evidenceredaction.FAILED)
		self.assertEqual(self.proofs.get_one(evidence.id).get_attachments(), [self.files[0].url])

	async def test_copies_of_the_original_are_deleted(self) :
		evidence = self.add(PUBLIC)
		self.proofs.set_messages(evidence.id, thread_messages=[[THREAD, 601]])
		self.review_posts({701 : f"Evidence {evidence.id} | Marked public by staff", 702 : f"Evidence {evidence.id}0 | Public",
		                   703 : None})
		await evidenceredaction.after_replace(self.bot, evidence.id, "staff")
		self.assertEqual(self.deleted(QUEUE_CHANNEL), [701])
		self.assertEqual(self.deleted(THREAD), [601])
		self.thread.send.assert_awaited_once()
		# Only the note: this evidence is not waiting for a decision.
		self.channels[QUEUE_CHANNEL].send.assert_awaited_once()
		self.assertNotIn("by hand", self.channels[QUEUE_CHANNEL].send.await_args.args[0])

	async def test_waiting_evidence_gets_a_new_review_post(self) :
		evidence = self.add()
		self.review_posts({701 : f"Evidence {evidence.id} | Waiting for approval"})
		await evidenceredaction.after_replace(self.bot, evidence.id, "staff")
		self.assertEqual(self.deleted(QUEUE_CHANNEL), [701])
		self.assertEqual(self.channels[QUEUE_CHANNEL].send.await_count, 2)
		self.assertEqual(self.proofs.get_one(evidence.id).review_message_id, QUEUE_CHANNEL * 100)
		self.thread.send.assert_not_awaited()

	async def test_staff_are_told_what_is_left(self) :
		evidence = self.add(PUBLIC, submitted_by=None)
		self.review_posts({701 : f"Evidence {evidence.id} | Public"})
		self.channels[QUEUE_CHANNEL].get_partial_message.return_value.delete.side_effect = discord.Forbidden(MagicMock(), "no")
		await evidenceredaction.after_replace(self.bot, evidence.id, "staff")
		note = self.channels[QUEUE_CHANNEL].send.await_args.args[0]
		self.assertIn("`701`", note)
		self.assertIn(f"<#{THREAD}>", note)


class Buttons(ReviewTestCase) :
	"""The buttons on a review post, which must survive a restart."""

	async def test_custom_ids_match_the_template(self) :
		view = review_view(self.add())
		self.assertEqual([item.action for item in view.children], [PUBLIC, CONFIDENTIAL, HIDDEN, "delete"])
		for item in view.children :
			self.assertIsNotNone(EvidenceDecision.__discord_ui_compiled_template__.fullmatch(item.item.custom_id))

	async def test_only_staff_can_press_them(self) :
		evidence = self.add()
		interaction = MagicMock(response=AsyncMock(), followup=AsyncMock())
		interaction.user.id = MODERATOR
		await EvidenceDecision(PUBLIC, evidence.id, PENDING).callback(interaction)
		self.assertEqual(self.proofs.get_one(evidence.id).status, PENDING)
		interaction.user.id = STAFF
		with patch("view.buttons.evidencereview.queue"), patch("view.buttons.evidencereview.evidencereview.after_mark", new=MagicMock()) :
			await EvidenceDecision(PUBLIC, evidence.id, PENDING).callback(interaction)
		self.assertEqual(self.proofs.get_one(evidence.id).status, PUBLIC)


class DailyPost(ReviewTestCase) :
	"""Evidence that waits for a decision comes back with the daily pending bans."""

	def setUp(self) :
		super().setUp()
		self.queue_channel = self.channels[QUEUE_CHANNEL]
		self.queue_channel.send.side_effect = lambda *a, **k : MagicMock(
			id=2000 + self.queue_channel.send.await_count, channel=self.queue_channel)

	async def daily(self, limit=100) :
		"""Runs the daily post. Returns (evidence embeds, plain messages)."""
		self.queue_channel.send.reset_mock()
		queued = []
		with patch("classes.tasks.queue") as queue, patch("classes.tasks.send_message", new=AsyncMock()) as send, \
				patch.dict(os.environ, {"STAFF_ROLE" : "99"}) :
			queue.return_value.add.side_effect = lambda task, *a, **k : queued.append(task)
			await tasks.pending_bans(self.bot, limit=limit)
			for task in queued :
				await task
		return [c.kwargs["embed"] for c in self.queue_channel.send.await_args_list], [c.args[1] for c in send.await_args_list]

	async def test_only_undecided_evidence_is_posted(self) :
		first, removal = self.add(), self.add(REMOVAL)
		for status in (PUBLIC, CONFIDENTIAL, HIDDEN) :
			self.add(status)
		embeds, messages = await self.daily()
		self.assertEqual([embed.footer.text.split(" |")[0] for embed in embeds],
		                 [f"Evidence {first.id}", f"Evidence {removal.id}"])
		self.assertIn("2 of 2", messages[-1])
		self.assertIn("<@&99>", messages[-1])  # no pending bans pinged staff

	async def test_nothing_waiting_posts_nothing(self) :
		self.add(PUBLIC)
		embeds, messages = await self.daily()
		self.assertEqual((embeds, len(messages)), ([], 1))

	async def test_evidence_of_a_lifted_ban_is_left_out(self) :
		self.add()
		self.bans.delete_soft(BAN_ID)
		self.assertEqual(self.proofs.get_waiting(), [])

	async def test_the_oldest_come_first_and_the_ban_ping_is_enough(self) :
		first, _ = self.add(), self.add()
		self.bans.set_status(BAN_ID, ban_status.PENDING)
		embeds, messages = await self.daily(limit=1)
		self.assertIn(f"Evidence {first.id} ", embeds[-1].footer.text)
		self.assertIn("1 of 2", messages[-1])
		self.assertEqual(sum("<@&99>" in message for message in messages), 1)

	async def test_a_new_post_replaces_the_old_one(self) :
		evidence = self.add()
		self.proofs.set_messages(evidence.id, review_message_id=700)
		await self.daily()
		self.assertEqual(self.deleted(QUEUE_CHANNEL), [700])
		self.assertEqual(self.proofs.get_one(evidence.id).review_message_id, 2001)

	async def test_a_failed_post_keeps_the_old_one(self) :
		evidence = self.add(stored_message_id=None)
		self.proofs.set_messages(evidence.id, review_message_id=700)
		self.queue_channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "down")
		with self.assertRaises(discord.HTTPException) :
			await evidencereview.repost(self.bot, evidence.id)
		self.assertEqual(self.deleted(QUEUE_CHANNEL), [])
		self.assertEqual(self.proofs.get_one(evidence.id).review_message_id, 700)

	async def test_the_stored_files_come_along(self) :
		file = MagicMock()
		self.channels[EVIDENCE_CHANNEL].fetch_message.return_value = MagicMock(
			attachments=[MagicMock(to_file=AsyncMock(return_value=file))])
		await evidencereview.repost(self.bot, self.add().id)
		self.assertEqual(self.queue_channel.send.await_args.kwargs["files"], [file])
		# Too large, or gone: the evidence is posted without them.
		self.queue_channel.send.side_effect = [discord.HTTPException(MagicMock(status=413), "large"),
		                                       MagicMock(id=5, channel=self.queue_channel)]
		await evidencereview.repost(self.bot, self.add().id)
		self.assertEqual(self.queue_channel.send.await_args.kwargs["files"], [])

	async def test_a_picture_is_not_redacted_while_it_is_posted(self) :
		def send(*_, **__) :
			self.assertTrue(evidenceredaction.file_lock.locked())
			return MagicMock(id=2001, channel=self.queue_channel)
		self.queue_channel.send.side_effect = send
		await evidencereview.repost(self.bot, self.add().id)
		self.queue_channel.send.assert_awaited_once()
		self.assertFalse(evidenceredaction.file_lock.locked())

	async def test_a_decision_while_it_is_posted_removes_the_new_post(self) :
		evidence = self.add()
		def send(*_, **__) :
			self.proofs.mark(evidence.id, HIDDEN, STAFF, PENDING)
			return MagicMock(id=2001, channel=self.queue_channel)
		self.queue_channel.send.side_effect = send
		await evidencereview.repost(self.bot, evidence.id)
		self.assertEqual(self.deleted(QUEUE_CHANNEL), [2001])
		self.queue_channel.send.reset_mock()
		await evidencereview.repost(self.bot, evidence.id)  # decided by now
		self.queue_channel.send.assert_not_awaited()


class BanButtons(ReviewTestCase) :
	"""Verify ban and Hide ban on an evidence post."""

	def setUp(self) :
		super().setUp()
		self.stack.enter_context(patch("view.buttons.evidencereview.queue"))
		self.stack.enter_context(patch("view.buttons.evidencereview.evidencereview.after_mark", new=MagicMock()))
		self.revoke = self.stack.enter_context(patch("classes.bans.Bans.revoke_bans", new=AsyncMock(return_value=2)))
		self.share = self.stack.enter_context(patch("classes.bans.Bans.approve_ban", new=AsyncMock(
			side_effect=lambda bot, ban, approver, verified, individual : bool(
				self.bans.set_status(ban.ban_id, ban_status.VERIFIED, approver, ban_status.DECIDED)))))

	async def press(self, action, evidence, mark=PUBLIC, confirm=True, user=STAFF, during=None) -> str :
		"""Presses a button and answers its question. Returns the last thing the staff member read."""
		interaction = MagicMock(client=self.bot, response=AsyncMock(), followup=AsyncMock())
		interaction.user.id, interaction.user.name = user, "staffer"

		async def choose(view) :
			if during :
				during()
			view.mark = mark

		with patch.object(MarkChoice, "wait", autospec=True, side_effect=choose), \
				patch("view.buttons.evidencereview.Confirm") as question :
			question.return_value.send_confirm = AsyncMock(return_value=confirm)
			await EvidenceBanDecision(action, evidence.id, evidence.status).callback(interaction)
		reply = interaction.followup.send.await_args or interaction.response.send_message.await_args
		return reply.args[0] if reply else ""

	def state(self, evidence) :
		return self.bans.get(BAN_ID, override=True).status, self.proofs.get_one(evidence.id).status

	async def test_the_post_has_them_and_their_ids_match(self) :
		items = [item for item in post_view(self.add()).children if isinstance(item, EvidenceBanDecision)]
		self.assertEqual([item.action for item in items], ["verify", "hide"])
		for item in items :
			self.assertIsNotNone(EvidenceBanDecision.__discord_ui_compiled_template__.fullmatch(item.item.custom_id))
			self.assertIsNone(EvidenceDecision.__discord_ui_compiled_template__.fullmatch(item.item.custom_id))
		self.bans.set_status(BAN_ID, ban_status.VERIFIED)
		self.assertEqual([i.action for i in post_view(self.add()).children if isinstance(i, EvidenceBanDecision)], ["hide"])

	async def test_verify_marks_the_evidence_and_a_shared_ban(self) :
		evidence = self.add()
		self.assertIn("is verified", await self.press("verify", evidence, CONFIDENTIAL))
		self.assertEqual(self.state(evidence), (ban_status.VERIFIED, CONFIDENTIAL))
		self.assertIn("staffer (12) via evidence post", self.bans.get_history(BAN_ID)[-1].changed_by)
		self.share.assert_not_awaited()  # it was shared already

	async def test_verify_shares_a_ban_in_review(self) :
		self.bans.set_status(BAN_ID, ban_status.PENDING)
		evidence = self.add()
		await self.press("verify", evidence)
		self.assertEqual(self.state(evidence), (ban_status.VERIFIED, PUBLIC))
		self.assertTrue(self.share.await_args.kwargs["verified"])

	async def test_no_choice_changes_nothing(self) :
		evidence = self.add()
		await self.press("verify", evidence, mark=None)
		await self.press("hide", evidence, confirm=False)
		self.assertEqual(self.state(evidence), (ban_status.APPROVED, PENDING))

	async def test_a_faster_colleague_wins(self) :
		evidence = self.add()
		answer = await self.press("verify", evidence, during=lambda : self.proofs.mark(evidence.id, HIDDEN, 13, PENDING))
		self.assertEqual(answer, evidencereview.CHANGED)
		self.assertEqual(self.state(evidence), (ban_status.APPROVED, HIDDEN))
		evidence = self.add()
		await self.press("verify", evidence, during=lambda : self.bans.set_status(BAN_ID, ban_status.HIDDEN))
		self.assertEqual(self.state(evidence), (ban_status.HIDDEN, PENDING))

	async def test_hide_withdraws_a_shared_ban_and_leaves_the_evidence(self) :
		evidence = self.add()
		await self.press("hide", evidence)
		self.assertEqual(self.state(evidence), (ban_status.HIDDEN, PENDING))
		self.revoke.assert_awaited_once()

	async def test_hide_rejects_a_ban_in_review(self) :
		self.bans.set_status(BAN_ID, ban_status.PENDING)
		evidence = self.add()
		await self.press("hide", evidence)
		self.assertEqual(self.state(evidence), (ban_status.REJECTED, PENDING))
		self.channels[DENIED_CHANNEL].send.assert_awaited_once()

	async def test_a_hidden_or_lifted_ban_is_refused(self) :
		evidence = self.add()
		self.bans.set_status(BAN_ID, ban_status.HIDDEN)
		for action in ("verify", "hide") :
			self.assertIn("banvisibility", await self.press(action, evidence))
		self.bans.delete_soft(BAN_ID)
		self.assertIn("no longer exists", await self.press("verify", evidence))
		self.assertEqual(self.state(evidence), (ban_status.LIFTED, PENDING))

	async def test_only_staff_can_press_them(self) :
		evidence = self.add()
		for action in ("verify", "hide") :
			self.assertIn("Only BanWatch staff", await self.press(action, evidence, user=MODERATOR))
		self.assertEqual(self.state(evidence), (ban_status.APPROVED, PENDING))


class BanDecisions(ReviewTestCase) :
	"""Decisions on a ban in the review queue from the website."""

	def setUp(self) :
		super().setUp()
		self.bans.set_status(BAN_ID, ban_status.PENDING)
		self.stack.enter_context(patch("classes.bans.queue"))
		self.stack.enter_context(patch("classes.bans.Bans.notify_origin_server", new=MagicMock()))
		self.tell = self.stack.enter_context(patch("classes.banreports.tell_outcome", new=AsyncMock(return_value=True)))
		self.share = self.stack.enter_context(patch("classes.bans.Bans.check_guilds", new=AsyncMock(
			side_effect=lambda *a, verified, approved_by, decided : self.bans.set_status(
				BAN_ID, ban_status.VERIFIED if verified else ban_status.APPROVED, approved_by, ban_status.DECIDED))))

	def ban(self) :
		return self.bans.get(BAN_ID, override=True)

	async def test_verify_needs_approved_evidence(self) :
		evidence = self.add()
		self.assertFalse(await banreview.decide(self.bot, BAN_ID, "verify", STAFF))
		self.share.assert_not_awaited()
		self.proofs.mark(evidence.id, HIDDEN, STAFF, PENDING)
		self.assertTrue(await banreview.decide(self.bot, BAN_ID, "verify", STAFF))
		self.assertEqual(self.ban().status, ban_status.VERIFIED)
		self.assertIn("website", self.ban().approved_by)

	async def test_a_ban_is_shared_once(self) :
		self.assertTrue(await banreview.decide(self.bot, BAN_ID, "approve", STAFF))
		self.assertFalse(await banreview.decide(self.bot, BAN_ID, "approve", STAFF))
		self.share.assert_awaited_once()

	async def test_hide_records_the_decision_without_sharing(self) :
		self.assertTrue(await banreview.decide(self.bot, BAN_ID, "hide", STAFF, "no context"))
		self.assertEqual(self.ban().status, ban_status.REJECTED)
		self.share.assert_not_awaited()
		self.channels[DENIED_CHANNEL].send.assert_awaited_once()

	def dispute(self, report_status) :
		report = BanReportTransactions().add(BAN_ID, USER, ORIGIN, "not me")
		BanReportTransactions().set_status([report.id], report_status)
		self.bans.set_status(BAN_ID, ban_status.DISPUTED)
		return report.id

	async def test_a_disputed_ban_waits_for_its_server_first(self) :
		self.dispute(WAITING)
		for action in banreview.ACTIONS :
			with self.subTest(action=action) :
				self.assertFalse(await banreview.decide(self.bot, BAN_ID, action, STAFF))
		self.assertEqual(self.ban().status, ban_status.DISPUTED)

	async def test_a_decision_on_a_disputed_ban_closes_its_report(self) :
		for action, status, outcome in (("approve", ban_status.APPROVED, "ban_shared"), ("hide", ban_status.REJECTED, "ban_hidden")) :
			with self.subTest(action=action) :
				self.tell.reset_mock()
				report_id = self.dispute(REVIEW)
				self.assertTrue(await banreview.decide(self.bot, BAN_ID, action, STAFF))
				self.assertEqual(self.ban().status, status)
				report = BanReportTransactions().get(report_id)
				self.assertEqual((report.status, report.outcome, report.handled_by), (HANDLED, outcome, STAFF))
				self.tell.assert_awaited_once()
		# check_guilds only shares a disputed ban when it is told that staff decided on it.
		self.assertTrue(self.share.await_args.kwargs["decided"])

	async def test_only_the_bans_own_review_posts_are_closed(self) :
		def message(custom_id) :
			button = discord.ui.Button(custom_id=custom_id)
			row = MagicMock(children=[MagicMock(spec=discord.Button, disabled=False, custom_id=button.custom_id)])
			return MagicMock(components=[row], embeds=[discord.Embed()], edit=AsyncMock())
		posts = {1 : message("verify_ban"), 2 : message("evidence:public:1:pending")}
		for message_id in posts :
			StaffChannelMessageTransactions().add(BAN_ID, QUEUE_CHANNEL, message_id)
		self.channels[QUEUE_CHANNEL].fetch_message.side_effect = posts.get
		await banreview.close_posts(self.bot, BAN_ID, "done")
		self.assertIsNone(posts[1].edit.await_args.kwargs["view"])
		posts[2].edit.assert_not_awaited()


class Api(ReviewTestCase) :
	"""The endpoints the website calls."""

	def setUp(self) :
		super().setUp()
		self.auth = self.stack.enter_context(patch("api.review.Auth"))
		self.auth.return_value.verify = AsyncMock(return_value=True)
		self.queue = self.stack.enter_context(patch("api.review.queue"))
		for name in ("after_mark", "after_delete", "after_removal_request") :
			self.stack.enter_context(patch.object(evidencereview, name, new=MagicMock()))
		self.stack.enter_context(patch.object(banreview, "decide", new=MagicMock()))
		self.request = MagicMock()
		self.request.app.state.bot = self.bot

	async def assert_refused(self, status, call) :
		with self.assertRaises(HTTPException) as error :
			await call
		self.assertEqual(error.exception.status_code, status)
		self.queue.return_value.add.assert_not_called()

	def decide(self, evidence, action=PUBLIC, staff_id=STAFF, expected=PENDING) :
		return review.review_evidence(evidence.id, review.EvidenceDecision(staff_id=staff_id, action=action, expected=expected), self.request)

	async def test_a_wrong_token_changes_nothing(self) :
		self.auth.return_value.verify = AsyncMock(side_effect=HTTPException(403))
		evidence = self.add()
		await self.assert_refused(403, self.decide(evidence))
		await self.assert_refused(403, review.request_removal(evidence.id, review.RemovalRequest(user_id=1, guild_id=ORIGIN), self.request))
		await self.assert_refused(403, review.review_ban(BAN_ID, review.BanDecision(staff_id=STAFF, action="hide"), self.request))
		self.assertEqual(self.proofs.get_one(evidence.id).status, PENDING)

	async def test_only_staff_decide(self) :
		evidence = self.add()
		await self.assert_refused(403, self.decide(evidence, staff_id=MODERATOR))
		await self.assert_refused(403, review.review_ban(BAN_ID, review.BanDecision(staff_id=MODERATOR, action="hide"), self.request))

	async def test_marking_and_a_late_second_decision(self) :
		evidence = self.add()
		await self.decide(evidence)
		self.queue.return_value.add.assert_called_once()
		self.queue.return_value.add.reset_mock()
		await self.assert_refused(409, self.decide(evidence, action="delete"))
		self.assertEqual(self.proofs.get_one(evidence.id).status, PUBLIC)

	async def test_delete(self) :
		evidence = self.add()
		await self.decide(evidence, action="delete")
		self.assertIsNone(self.proofs.get_one(evidence.id))

	async def test_a_server_can_only_remove_its_own_evidence(self) :
		evidence = self.add(PUBLIC)
		def ask(guild_id) :
			return review.request_removal(evidence.id, review.RemovalRequest(user_id=MODERATOR, guild_id=guild_id), self.request)
		await self.assert_refused(404, ask(OTHER))
		await ask(ORIGIN)
		self.assertEqual(self.proofs.get_one(evidence.id).status, REMOVAL)
		self.queue.return_value.add.reset_mock()
		await self.assert_refused(409, ask(ORIGIN))
		# Another server gets the same answer as for evidence that does not exist.
		await self.assert_refused(404, ask(OTHER))

	def redact(self, staff_id=STAFF, image=b"\x89PNG\r\n\x1a\n...") :
		return review.redact_evidence(5, review.Redaction(staff_id=staff_id, file_id=501, image=base64.b64encode(image)),
		                              self.request)

	async def test_redacting(self) :
		self.bot.loop = asyncio.get_running_loop()
		replace = self.stack.enter_context(patch.object(evidenceredaction, "replace_file", new=AsyncMock(return_value=None)))
		self.stack.enter_context(patch.object(evidenceredaction, "after_replace", new=MagicMock()))
		await self.assert_refused(403, self.redact(staff_id=MODERATOR))
		await self.assert_refused(422, self.redact(image=b"GIF89a"))
		replace.assert_not_awaited()
		for refusal, status in ((evidencereview.GONE, 404), (evidenceredaction.NOT_FOUND, 409)) :
			replace.return_value = refusal
			await self.assert_refused(status, self.redact())
		replace.return_value = None
		await self.redact()
		replace.assert_awaited_with(self.bot, 5, 501, b"\x89PNG\r\n\x1a\n...", STAFF)
		self.queue.return_value.add.assert_called_once()

	async def test_redacting_needs_the_token(self) :
		self.auth.return_value.verify = AsyncMock(side_effect=HTTPException(403))
		await self.assert_refused(403, self.redact())

	async def test_a_handled_ban_is_refused(self) :
		await self.assert_refused(409, review.review_ban(BAN_ID, review.BanDecision(staff_id=STAFF, action="approve"), self.request))


if __name__ == "__main__" :
	unittest.main()
