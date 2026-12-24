"""Unit tests for classes/ban/recheck.py, the weekly re-check of shared bans against the ban rules.

The re-check is report-only: it must find approved, visible bans whose reason fails the current
auto-hide rules, tell staff in the stats channel, and never change a ban itself. Hiding them is
/staff hide_flagged's job, through select() and hide().
"""
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.ban import recheck
from view.buttons import recheckbuttons
from view.buttons.recheckbuttons import RecheckActions


def ban_row(ban_id, reason, guild="Guild", verified=False, edited_by=None, approved_by=None) :
	row = MagicMock(ban_id=ban_id, gid=ban_id * 10, reason=reason, status="verified" if verified else "approved", edited_by=edited_by,
	                approved_by=approved_by)
	row.guild.name = guild
	return row


class FindFlagged(unittest.IsolatedAsyncioTestCase) :
	async def test_only_rule_failures_are_flagged(self) :
		rows = [
			ban_row(1, "[silent]Cross-ban from X with ban id: 5 with reason: raiding"),
			ban_row(2, "Raiding the server and spamming slurs"),
			ban_row(3, "N/A."),
			ban_row(4, "raiding"),   # short, but short bans are a review verdict, not an auto-hide
			ban_row(5, "[migrated] legacy", verified=True),
		]
		flagged = await recheck.find_flagged(rows)
		self.assertEqual([(f.ban_id, f.rule) for f in flagged],
		                 [(1, "Cross ban"), (3, "Low Value Ban"), (5, "Migrated ban")])
		self.assertTrue(flagged[2].verified)

	# ============================================================
	async def test_missing_guild_falls_back_to_the_id(self) :
		row = ban_row(7, "test")
		row.guild = None
		flagged = await recheck.find_flagged([row])
		self.assertEqual(flagged[0].guild, "70")


class BuildReport(unittest.TestCase) :
	def _flagged(self, count) :
		return [recheck.FlaggedBan(i, "Guild", "Cross ban" if i % 2 else "Low Value Ban", f"Cross-ban from X `{i}`",
		                           verified=i == 1, edited_by="staffer" if i == 2 else None)
		        for i in range(1, count + 1)]

	# ============================================================
	def test_message_fits_and_says_nothing_was_hidden(self) :
		message, content = recheck.build_report(self._flagged(40), scanned=1000)
		self.assertLessEqual(len(message), 2000)
		self.assertIn("40 of 1000", message)
		self.assertIn("Nothing has been changed", message)
		self.assertIn("Cross ban: 20", message)
		self.assertIn("Low Value Ban: 20", message)
		self.assertIn("30 more", message)
		self.assertIn("/staff hide_flagged", message)
		self.assertIn("2 of them were verified or edited", message)
		# Backticks in a reason would close the code block early.
		self.assertNotIn("`1`", message)

	# ============================================================
	def test_file_lists_every_ban_with_notes(self) :
		_, content = recheck.build_report(self._flagged(40), scanned=1000)
		rows = {line.split(" | ")[0] : line for line in content.splitlines() if line[:1].isdigit()}
		self.assertEqual(len(rows), 40)   # one per ban, under the section headings
		self.assertIn("(verified)", rows["1"])
		self.assertIn("(edited by staffer)", rows["2"])


class Send(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.bot = MagicMock()
		self.channel = MagicMock()
		self.channel.send = AsyncMock()
		self.bot.get_channel.return_value = self.channel

	# ============================================================
	async def _send(self, rows, terms=None) :
		with patch("classes.ban.recheck.BanTransactions") as transactions, \
				patch.object(recheck.BanChecker, "load_terms", return_value=terms or {}) as load_terms :
			transactions.return_value.get_all.return_value = rows
			flagged = await recheck.send(self.bot)
		self.assertEqual(load_terms.call_count, 1, "terms are read once per scan, not per ban")
		return transactions, flagged

	# ============================================================
	async def test_reports_failures_without_changing_bans(self) :
		transactions, flagged = await self._send([ban_row(1, "cross-ban from X"), ban_row(2, "Raiding the server repeatedly")])
		self.assertEqual([f.ban_id for f in flagged], [1])
		self.channel.send.assert_awaited_once()
		self.assertIsNotNone(self.channel.send.await_args.kwargs.get("file"))
		self.assertIsInstance(self.channel.send.await_args.kwargs.get("view"), RecheckActions)
		transactions.return_value.update.assert_not_called()

	# ============================================================
	async def test_silent_when_only_staff_approved_review_hits_fail(self) :
		terms = {"block" : [], "review" : [term("scammer")], "countreview" : [], "countblock" : []}
		_, flagged = await self._send([ban_row(1, "Known scammer, took money", approved_by="mod (1)")], terms)
		self.assertEqual(len(flagged), 1)
		self.channel.send.assert_not_awaited()

	# ============================================================
	async def test_silent_when_everything_passes(self) :
		_, flagged = await self._send([ban_row(2, "Raiding the server repeatedly")])
		self.assertEqual(flagged, [])
		self.channel.send.assert_not_awaited()

	# ============================================================
	async def test_posts_to_the_stats_channel(self) :
		await self._send([ban_row(1, "test")])
		self.bot.get_channel.assert_called_once_with(self.bot.STATSCHANNEL)

	# ============================================================
	async def test_fetches_the_stats_channel_when_not_cached(self) :
		self.bot.get_channel.return_value = None
		self.bot.fetch_channel = AsyncMock(return_value=self.channel)
		await self._send([ban_row(1, "test")])
		self.bot.fetch_channel.assert_awaited_once_with(self.bot.STATSCHANNEL)
		self.channel.send.assert_awaited_once()

	# ============================================================
	async def test_missing_stats_channel_does_not_raise(self) :
		self.bot.get_channel.return_value = None
		self.bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Channel"))
		_, flagged = await self._send([ban_row(1, "test")])
		self.assertEqual(len(flagged), 1)
		self.channel.send.assert_not_awaited()


def term(text, regex=False) :
	return SimpleNamespace(term=text, regex=regex)


class ContentRules(unittest.IsolatedAsyncioTestCase) :
	"""Flagged terms and PII, added to the re-check by DPIA action 5."""
	TERMS = {"block" : [term("doxxed")], "review" : [term("scammer")], "countreview" : [], "countblock" : []}

	async def _flag(self, *reasons) :
		return await recheck.find_flagged([ban_row(i, reason) for i, reason in enumerate(reasons, 1)], self.TERMS)

	async def test_a_blocked_term_is_a_hide_failure(self) :
		[flagged] = await self._flag("He doxxed a member of our server")
		self.assertEqual((flagged.action, flagged.rule, flagged.detail), (recheck.HIDE, "Blocked term", "doxxed"))

	async def test_a_review_term_is_a_review_failure(self) :
		[flagged] = await self._flag("Known scammer, took money from members")
		self.assertEqual((flagged.action, flagged.rule, flagged.detail), (recheck.REVIEW, "Review term", "scammer"))

	async def test_possible_pii_is_a_review_failure(self) :
		[flagged] = await self._flag("Posted someone's email jane.doe@example.com in chat")
		self.assertEqual((flagged.action, flagged.rule), (recheck.REVIEW, "Possible PII"))

	async def test_auto_hide_rules_still_come_first(self) :
		[flagged] = await self._flag("cross-ban from X: scammer")
		self.assertEqual((flagged.action, flagged.rule), (recheck.HIDE, "Cross ban"))

	async def test_hide_failures_are_listed_first_and_clean_bans_pass(self) :
		flagged = await self._flag("Known scammer, took money", "Raiding the server repeatedly", "He doxxed someone")
		self.assertEqual([(f.ban_id, f.action) for f in flagged], [(3, recheck.HIDE), (1, recheck.REVIEW)])

	async def test_review_failures_are_never_selected_for_hiding(self) :
		flagged = await self._flag("Known scammer, took money", "He doxxed someone")
		targets, skipped = recheck.select(flagged, include_reviewed=True)
		self.assertEqual([b.ban_id for b in targets], [2])
		self.assertEqual([b.ban_id for b in recheck.needs_review(flagged)], [1])

	async def test_report_keeps_the_two_kinds_apart(self) :
		flagged = await self._flag("Known scammer, took money", "He doxxed someone")
		message, content = recheck.build_report(flagged, scanned=10)
		self.assertIn("1 would be hidden or refused today", message)
		self.assertIn("1 would go to staff review today", message)
		self.assertIn("never hides them", message)
		self.assertLess(content.index("# Would be hidden"), content.index("# Would go to staff review"))
		self.assertIn("Review term (scammer)", content)


class StaffApproved(unittest.IsolatedAsyncioTestCase) :
	"""A review hit on a ban a person already approved by hand is not listed for review again."""
	TERMS = {"block" : [], "review" : [term("scammer")], "countreview" : [], "countblock" : []}

	async def _flag(self, *approvers) :
		rows = [ban_row(i, "Known scammer, took money", approved_by=approver) for i, approver in enumerate(approvers, 1)]
		return await recheck.find_flagged(rows, self.TERMS)

	async def test_only_bans_no_person_approved_need_review(self) :
		flagged = await self._flag("mod (1)", "system: ban sweep", None, "unknown", "mod (2) via /staff approve_pending")
		self.assertEqual([b.ban_id for b in recheck.needs_review(flagged)], [2, 3, 4])
		self.assertEqual([b.ban_id for b in recheck.already_reviewed(flagged)], [1, 5])

	async def test_report_counts_them_apart(self) :
		flagged = await self._flag("mod (1)", None)
		message, content = recheck.build_report(flagged, scanned=10)
		self.assertIn("**Ban re-check:** 1 of 10", message)
		self.assertIn("1 would go to staff review today", message)
		self.assertIn("1 more review-term or PII hits are on bans staff already", message)
		self.assertIn("approved by mod (1)", content.split("# Review hits staff already")[1])

	async def test_auto_hide_failures_ignore_who_approved(self) :
		row = ban_row(1, "cross-ban from X", approved_by="mod (1)")
		flagged = await recheck.find_flagged([row])
		self.assertEqual([b.ban_id for b in recheck.select(flagged)[0]], [1])


class Queue(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		self.flagged = [
			recheck.FlaggedBan(1, "G", "Cross ban", "r", verified=False, edited_by=None, uid=10),
			recheck.FlaggedBan(2, "G", "Cross ban", "r", verified=True, edited_by=None, uid=20),
			recheck.FlaggedBan(3, "G", "Review term", "r", verified=False, edited_by=None, uid=30, action=recheck.REVIEW),
			recheck.FlaggedBan(4, "G", "Review term", "r", verified=True, edited_by=None, uid=40, action=recheck.REVIEW),
			recheck.FlaggedBan(5, "G", "Possible PII", "r", verified=False, edited_by=None, uid=50, action=recheck.REVIEW,
			                   approved_by="mod (1)"),
		]

	def test_queueable_leaves_out_verified_edited_and_staff_approved(self) :
		self.assertEqual([b.ban_id for b in recheck.queueable(self.flagged)], [3])
		self.assertEqual([b.ban_id for b in recheck.queueable(self.flagged, include_hide=True)], [1, 3])

	async def test_return_to_queue_queues_each_ban(self) :
		bot = MagicMock()
		with patch("classes.queue.queue") as queue, patch("classes.bans.Bans") as bans :
			self.assertEqual(await recheck.return_to_queue(bot, self.flagged[:2]), 2)
		self.assertEqual(queue.return_value.add.call_count, 2)
		self.assertEqual([c.args for c in bans.return_value.return_to_queue.call_args_list], [(bot, 1), (bot, 2)])

	def test_button_plans(self) :
		self.assertEqual([b.ban_id for b in recheckbuttons.plan(self.flagged, "hide")[0]], [1])
		self.assertEqual([b.ban_id for b in recheckbuttons.plan(self.flagged, "queue_review")[0]], [3])
		self.assertEqual([b.ban_id for b in recheckbuttons.plan(self.flagged, "queue_all")[0]], [1, 3])


class Buttons(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		self.flagged = [recheck.FlaggedBan(1, "G", "Review term", "r", verified=False, edited_by=None, uid=10,
		                                   action=recheck.REVIEW)]
		self.interaction = MagicMock()
		self.interaction.response.defer = AsyncMock()
		self.interaction.followup.send = AsyncMock()
		self.interaction.channel.send = AsyncMock()

	async def _press(self, confirmed) :
		confirm = MagicMock(value=confirmed, wait=AsyncMock())
		with patch.object(recheck, "scan", AsyncMock(return_value=(self.flagged, 100))), \
				patch.object(recheckbuttons, "Confirm", return_value=confirm), \
				patch.object(recheck, "return_to_queue", AsyncMock(return_value=1)) as queued :
			await RecheckActions()._run(self.interaction, "queue_review")
		return queued

	async def test_nothing_changes_without_confirmation(self) :
		queued = await self._press(False)
		queued.assert_not_awaited()
		self.interaction.channel.send.assert_not_awaited()

	async def test_confirmed_press_queues_and_tells_the_channel(self) :
		queued = await self._press(True)
		queued.assert_awaited_once_with(self.interaction.client, self.flagged)
		self.assertIn("sent back to the review queue", self.interaction.channel.send.await_args.args[0])

	async def test_only_developers_can_press(self) :
		self.interaction.response.send_message = AsyncMock()
		with patch.object(recheckbuttons, "AccessControl") as access :
			access.return_value.access_dev.return_value = False
			access.return_value.access_all.return_value = True   # a rep: staff, but not a developer
			self.assertFalse(await RecheckActions().interaction_check(self.interaction))
			self.interaction.response.send_message.assert_awaited_once()
			access.return_value.access_dev.return_value = True
			self.assertTrue(await RecheckActions().interaction_check(self.interaction))

	async def test_persistent(self) :
		# async: discord.ui.View needs a running event loop to be built.
		view = RecheckActions()
		self.assertIsNone(view.timeout)
		self.assertTrue(all(item.custom_id for item in view.children))
		self.assertLessEqual(len(RecheckActions.__doc__), 100)


class SelectAndHide(unittest.TestCase) :
	def setUp(self) :
		self.flagged = [recheck.FlaggedBan(1, "Guild", "Cross ban", "r", verified=False, edited_by=None, uid=10),
		                recheck.FlaggedBan(2, "Guild", "Low Value Ban", "r", verified=True, edited_by=None, uid=20),
		                recheck.FlaggedBan(3, "Guild", "Low Value Ban", "r", verified=False, edited_by="staffer", uid=30)]

	# ============================================================
	def test_reviewed_bans_are_left_alone_by_default(self) :
		targets, skipped = recheck.select(self.flagged)
		self.assertEqual([b.ban_id for b in targets], [1])
		self.assertEqual([b.ban_id for b in skipped], [2, 3])

	# ============================================================
	def test_include_reviewed_selects_everything(self) :
		targets, skipped = recheck.select(self.flagged, include_reviewed=True)
		self.assertEqual([b.ban_id for b in targets], [1, 2, 3])
		self.assertEqual(skipped, [])

	# ============================================================
	def test_hide_writes_and_drops_from_cache(self) :
		with patch("classes.ban.recheck.BanTransactions") as transactions :
			transactions.return_value.hide_bulk.return_value = 3
			self.assertEqual(recheck.hide(self.flagged, "mod (1)"), 3)
		transactions.return_value.hide_bulk.assert_called_once_with([1, 2, 3], changed_by="mod (1)")
		self.assertEqual(transactions.return_value.drop_from_cache.call_count, 3)


if __name__ == "__main__" :
	unittest.main()
