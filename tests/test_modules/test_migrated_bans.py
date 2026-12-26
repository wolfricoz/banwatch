"""Bans copied by the premium /copy_bans command ("[Migrated from <server> (<id>)] <original reason>").

A copy used to be stored as "[Migrated from X]None" when the original ban had no reason. The prefix made the
reason non-empty, so the vetting rules judged the prefix instead of the original reason, and a ban the source
server's record kept private could end up shared from the server it was copied to. These tests pin down:
  - the vetting rules judge the original reason, without the prefix;
  - a copy is never more visible than the source server's record for the same user;
  - /copy_bans writes no unvetted record of its own and never puts "None" into the reason;
  - the one-off clean-up (classes/ban/migrated.py) finds the copies that should be hidden.
"""
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from classes.ban import migrated, recheck
from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from classes.bans import Bans
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED, HIDDEN, PENDING

HIDE = BanCheckerStatus.HIDE
PROMPT = BanCheckerStatus.PROMPT

SOURCE_ID = 395614061393477632
TARGET_ID = 495614061393477632
UID = 188647277181665280


def copy_of(reason, source_id=SOURCE_ID, name="Source") :
	return BanChecker.migrated_reason(SimpleNamespace(name=name, id=source_id), reason)


def checker(reason, uid=UID) :
	return BanChecker(MagicMock(), SimpleNamespace(reason=reason, user=SimpleNamespace(id=uid, bot=False)))


def source_row(status=APPROVED) :
	return SimpleNamespace(status=status)


class MigratedReason(unittest.TestCase) :
	def test_no_reason_is_not_written_as_none(self) :
		for reason in (None, "", "   ") :
			with self.subTest(reason=reason) :
				self.assertEqual(copy_of(reason), f"[Migrated from Source ({SOURCE_ID})]")

	# ============================================================
	def test_original_reason_follows_the_prefix(self) :
		self.assertEqual(copy_of("raiding the server"), f"[Migrated from Source ({SOURCE_ID})] raiding the server")

	# ============================================================
	def test_split_reason_peels_the_prefix(self) :
		cases = [
			(copy_of("Raiding the server"), ({"migrated"}, "raiding the server")),
			(copy_of(None), ({"migrated"}, "")),
			("[Migrated from Old Server]None", ({"migrated"}, "none")),
			("[migrated] old ban", ({"migrated"}, "old ban")),
			("[hidden][Migrated from X]raiding", ({"hidden", "migrated"}, "raiding")),
			(copy_of("[silent]raiding"), ({"migrated", "silent"}, "raiding")),
			# A server name with a bracket in it still ends at the "(<id>)]".
			(copy_of("raiding", name="[EU] Hub"), ({"migrated"}, "raiding")),
		]
		for reason, expected in cases :
			with self.subTest(reason=reason) :
				self.assertEqual(BanChecker.split_reason(reason), expected)

	# ============================================================
	def test_migrated_source(self) :
		self.assertEqual(BanChecker.migrated_source(copy_of("x")), (True, SOURCE_ID))
		self.assertEqual(BanChecker.migrated_source("[Migrated from Old]None"), (True, None))
		self.assertEqual(BanChecker.migrated_source("raiding"), (False, None))
		self.assertEqual(BanChecker.migrated_source(None), (False, None))

	# ============================================================
	def test_original_reason_keeps_the_raw_text(self) :
		self.assertEqual(BanChecker.original_reason(copy_of("Raiding, see 555-123-4567")), "Raiding, see 555-123-4567")
		self.assertEqual(BanChecker.original_reason("[Migrated from Old]None"), "None")
		self.assertEqual(BanChecker.original_reason("[silent][Migrated from Old] raiding"), "[silent]raiding")
		self.assertEqual(BanChecker.original_reason("raiding"), "raiding")
		self.assertEqual(BanChecker.original_reason(None), None)


class MigratedVetting(unittest.IsolatedAsyncioTestCase) :
	"""The rules judge the original reason, and the source server's record caps the copy's visibility."""

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		patcher = patch("classes.ban.BanChecker.BanTransactions")
		self.BanTransactions = patcher.start()
		self.addCleanup(patcher.stop)
		self.source = self.BanTransactions.return_value.get
		self.source.return_value = source_row()

	# ============================================================
	async def short_run(self, reason) :
		check = checker(reason)
		await check.short_run()
		return check

	# ============================================================
	async def test_legacy_none_copy_is_a_ban_without_a_reason(self) :
		# The production case: before the fix this was judged as "[migrated from x]none".
		self.assertEqual(await BanChecker.auto_hide_verdict("[Migrated from Old Server]None", uid=UID), "Low Value Ban")

	# ============================================================
	async def test_copy_without_a_reason_is_low_value(self) :
		check = await self.short_run(copy_of(None))
		self.assertEqual((check.status, check.reason), (HIDE, "Low Value Ban"))

	# ============================================================
	async def test_copy_of_a_cross_ban_is_a_cross_ban(self) :
		check = await self.short_run(copy_of("Cross-ban from Elsewhere with ban id: 5"))
		self.assertEqual((check.status, check.reason), (HIDE, "Cross ban"))

	# ============================================================
	async def test_copy_of_a_shared_ban_is_vetted_like_any_ban(self) :
		check = await self.short_run(copy_of("raiding the whole server repeatedly"))
		self.assertEqual(check.status, PROMPT)
		self.source.assert_called_once_with(UID + SOURCE_ID)

	# ============================================================
	async def test_copy_of_a_hidden_or_missing_source_is_hidden(self) :
		# get() without override returns None for a hidden, deleted or hidden-server ban, and for no ban.
		self.source.return_value = None
		check = await self.short_run(copy_of("raiding the whole server repeatedly"))
		self.assertEqual((check.status, check.reason), (HIDE, "Migrated ban"))

	# ============================================================
	async def test_copy_of_a_pending_source_is_hidden(self) :
		self.source.return_value = source_row(PENDING)
		check = await self.short_run(copy_of("raiding the whole server repeatedly"))
		self.assertEqual((check.status, check.reason), (HIDE, "Migrated ban"))

	# ============================================================
	async def test_legacy_copy_without_a_source_id_stays_hidden(self) :
		check = await self.short_run("[Migrated from Old Server] raiding the whole server repeatedly")
		self.assertEqual((check.status, check.reason), (HIDE, "Migrated ban"))
		self.source.assert_not_called()

	# ============================================================
	async def test_verdict_without_a_user_hides_a_copy(self) :
		# A caller that passes no uid cannot look the source up, so the copy is not let through.
		self.assertEqual(await BanChecker.auto_hide_verdict(copy_of("raiding the whole server repeatedly")),
		                 "Migrated ban")
		self.assertIsNone(await BanChecker.auto_hide_verdict(copy_of("raiding the whole server repeatedly"), uid=UID))

	# ============================================================
	async def test_source_rule_outranks_a_review_term(self) :
		# A review verdict would put the copy in the staff queue, where approving it shares it before the source.
		self.source.return_value = source_row(PENDING)
		check = checker(copy_of("raiding the whole server repeatedly"))
		with patch("classes.ban.BanChecker.TermsChecker") as terms, \
				patch("classes.ban.BanChecker.AccessControl") as access :
			terms.return_value.getReviewStatus.return_value = "review"
			terms.return_value.getResults.return_value = ("review", ["raiding"])
			access.return_value.access_all.return_value = False
			await check.run()
		self.assertEqual((check.status, check.reason), (HIDE, "Migrated ban"))

	# ============================================================
	async def test_content_rules_ignore_the_prefix(self) :
		# The server id in the prefix must not read as a phone number, nor a server name as a flagged term.
		with patch("classes.ban.BanChecker.TermsChecker") as terms :
			terms.return_value.getReviewStatus.return_value = ""
			self.assertIsNone(await BanChecker.content_verdict(copy_of("raiding the server", name="555-123-4567")))
			targets = {call.args[1] for call in terms.call_args_list}
		self.assertEqual(targets, {"raiding the server"})

	# ============================================================
	async def test_recheck_flags_the_legacy_none_copy_as_low_value(self) :
		row = MagicMock(ban_id=1, uid=UID, gid=TARGET_ID, reason="[Migrated from Old]None", status=APPROVED,
		                edited_by=None, approved_by=None)
		flagged = await recheck.find_flagged([row])
		self.assertEqual([(f.ban_id, f.rule) for f in flagged], [(1, "Low Value Ban")])


class CopyBans(unittest.IsolatedAsyncioTestCase) :
	"""/copy_bans bans on Discord only: the record is written by on_member_ban, after vetting."""

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)

	# ============================================================
	def _guilds(self) :
		target = MagicMock(id=TARGET_ID, owner_id=1)
		target.ban = AsyncMock()
		source = SimpleNamespace(id=SOURCE_ID, name="Source", owner_id=1)
		return target, source

	# ============================================================
	async def test_copies_without_writing_a_record(self) :
		from modules.Premium import copy_ban
		target, source = self._guilds()
		user = SimpleNamespace(id=UID)
		with patch.object(Bans, "add_ban") as add_ban, patch.object(BanTransactions, "add") as add :
			self.assertTrue(await copy_ban(target, source, user, None, skip_ids={1, 2}))
		target.ban.assert_awaited_once_with(user, reason=f"[Migrated from Source ({SOURCE_ID})]", delete_message_days=0)
		add_ban.assert_not_called()
		add.assert_not_called()

	# ============================================================
	async def test_skips_the_owner_the_moderator_and_the_bot(self) :
		from modules.Premium import copy_ban
		target, source = self._guilds()
		self.assertFalse(await copy_ban(target, source, SimpleNamespace(id=2), "raiding", skip_ids={1, 2}))
		target.ban.assert_not_awaited()

	# ============================================================
	async def test_missing_permission_is_reported_not_raised(self) :
		from modules.Premium import copy_ban
		target, source = self._guilds()
		target.ban.side_effect = discord.Forbidden(MagicMock(status=403), "missing permissions")
		self.assertFalse(await copy_ban(target, source, SimpleNamespace(id=UID), "raiding", skip_ids=set()))


class AddBan(unittest.IsolatedAsyncioTestCase) :
	"""A copy whose original had no reason is stored hidden, like any ban without a reason."""

	def setUp(self) :
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ServerTransactions().add(TARGET_ID, "owner", "Target", 100, "invite")

	# ============================================================
	async def test_legacy_none_copy_is_stored_hidden(self) :
		ban = await Bans().add_ban(UID, TARGET_ID, "[Migrated from Old]None", "staff")
		self.assertTrue(ban.hidden)

	# ============================================================
	async def test_copy_without_a_reason_is_stored_hidden(self) :
		ban = await Bans().add_ban(UID, TARGET_ID, copy_of(None), "staff")
		self.assertTrue(ban.hidden)

	# ============================================================
	async def test_copy_with_a_reason_is_not_hidden_here(self) :
		ban = await Bans().add_ban(UID, TARGET_ID, copy_of("raiding the whole server"), "staff")
		self.assertFalse(ban.hidden)


class CleanUp(unittest.IsolatedAsyncioTestCase) :
	"""classes/ban/migrated.py: the dry run lists the copies that would be hidden; hide() hides them."""

	OWNER_ID = 42

	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		servers = ServerTransactions()
		servers.add(SOURCE_ID, "owner", "Source", 100, "invite", owner_id=self.OWNER_ID)
		servers.add(TARGET_ID, "owner", "Target", 100, "invite", owner_id=self.OWNER_ID)
		# Same name, different owner: /copy_bans only copies between servers of one owner.
		servers.add(SOURCE_ID + 1, "other", "Source", 100, "invite", owner_id=7)

	# ============================================================
	def _ban(self, uid, gid, reason, status=APPROVED) :
		return BanTransactions().add(uid, gid, reason, "staff", status=status)

	# ============================================================
	async def test_plan(self) :
		hidden_source, pending_source, shared_source, no_source, no_reason, foreign = (UID + n for n in range(6))
		self._ban(hidden_source, SOURCE_ID, "No reason given", status=HIDDEN)
		self._ban(hidden_source, TARGET_ID, "[Migrated from Source]None")
		self._ban(pending_source, SOURCE_ID, "raiding the whole server", status=PENDING)
		self._ban(pending_source, TARGET_ID, "[Migrated from Source]raiding the whole server")
		self._ban(shared_source, SOURCE_ID, "raiding the whole server")
		self._ban(shared_source, TARGET_ID, "[Migrated from Source]raiding the whole server")
		self._ban(no_source, TARGET_ID, f"[Migrated from Source ({SOURCE_ID})] raiding the whole server")
		self._ban(no_reason, SOURCE_ID, "raiding the whole server")
		self._ban(no_reason, TARGET_ID, f"[Migrated from Source ({SOURCE_ID})]", status=PENDING)
		# The only same-named source with a ban for this user belongs to another owner.
		self._ban(foreign, SOURCE_ID + 1, "raiding the whole server")
		self._ban(foreign, TARGET_ID, "[Migrated from Source]raiding the whole server")
		# Not copies, or already hidden: left out.
		self._ban(UID + 10, TARGET_ID, "raiding the whole server")
		self._ban(UID + 11, TARGET_ID, "[Migrated from Source]None", status=HIDDEN)

		plan = await migrated.find_copies()
		by_uid = {row.uid : row for row in plan}
		self.assertEqual(set(by_uid), {hidden_source, pending_source, shared_source, no_source, no_reason, foreign})
		self.assertEqual(by_uid[hidden_source].source, "hidden")
		self.assertEqual(by_uid[hidden_source].source_gid, SOURCE_ID)
		self.assertEqual(by_uid[hidden_source].verdict, "Low Value Ban")
		self.assertEqual(by_uid[pending_source].source, "pending")
		self.assertEqual(by_uid[pending_source].verdict, "Source not shared")
		self.assertEqual(by_uid[shared_source].source, "shared")
		self.assertIsNone(by_uid[shared_source].verdict)
		self.assertEqual(by_uid[no_source].source, "not found")
		self.assertEqual(by_uid[no_source].verdict, "Source not shared")
		self.assertEqual(by_uid[no_reason].verdict, "Low Value Ban")
		self.assertEqual(by_uid[foreign].source, "not found")

		targets = migrated.to_hide(plan)
		self.assertEqual({row.uid for row in targets}, {hidden_source, pending_source, no_source, no_reason, foreign})
		# The dry run changed nothing.
		self.assertFalse(BanTransactions().get(hidden_source + TARGET_ID, override=True).hidden)

		self.assertEqual(await migrated.hide(targets), 5)
		self.assertTrue(BanTransactions().get(hidden_source + TARGET_ID, override=True).hidden)
		self.assertFalse(BanTransactions().get(shared_source + TARGET_ID, override=True).hidden)
		self.assertEqual(migrated.to_hide(await migrated.find_copies()), [])

	# ============================================================
	async def test_report_lists_ids_not_reasons(self) :
		self._ban(UID, TARGET_ID, "[Migrated from Source]None")
		content = migrated.report(await migrated.find_copies())
		self.assertIn(str(UID + TARGET_ID), content)
		self.assertIn("Low Value Ban", content)
		# The reason itself stays out of the file: the ban id is enough to look it up.
		self.assertNotIn("[Migrated", content)


if __name__ == "__main__" :
	unittest.main()
