"""Who may add evidence to a ban, and what adding it does.

`/evidence add` takes a ban ID, so it could name any server's ban. Only the server that made the ban and BanWatch
staff may add evidence to it: new evidence on a hidden or pending ban sends it back to the review queue (intended),
and another server must not be able to trigger that. The typed user must be the ban's own user, the evidence is
filed under the ban's user, and a soft-deleted ban takes no evidence and is not sent back to review.

While a ban is back in the queue it is not shared: other servers do not see it in a lookup or its evidence, the
copies still in their mod channels are pulled, and it leaves the /user checkall cache, until staff approve it.
"""
import logging
import os
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

from classes.access import AccessControl
from classes.evidence import EvidenceController
from database.current import Proof, create_bot_database, drop_bot_database
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffTransactions import StaffTransactions
from resources.bans.ban_status import APPROVED, HIDDEN, PENDING

ORIGIN = 395614061393477632
OTHER = 395614061393477633
USER = 7
SOMEONE_ELSE = 8
MODERATOR = 11
STAFF = 12
BAN_ID = USER + ORIGIN


class EvidenceTestCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		for guild_id in (ORIGIN, OTHER) :
			ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		self.bans = BanTransactions()
		self.bans.add(USER, ORIGIN, "Spammed invites", "staff", status=APPROVED, approved_by="t")
		StaffTransactions().add(STAFF, "rep")
		# AccessControl is a singleton that caches the staff list: load it from this database, drop it afterwards.
		AccessControl().add_staff_to_dict()
		self.addCleanup(setattr, AccessControl(), "_staff", None)

	@staticmethod
	def proofs() -> list :
		with ProofTransactions().createsession() as session :
			return [(proof.ban_id, proof.uid) for proof in session.query(Proof).all()]


class AddCommand(EvidenceTestCase) :
	"""The /evidence add command: the refusals happen before anything is stored or posted."""

	def setUp(self) :
		super().setUp()
		from modules import Evidence as module
		self.module = module
		self.cog = module.Evidence(MagicMock())

	async def add(self, user_id: int, guild_id: int, typed_user: int = USER, **options) :
		"""Runs the command with text evidence; returns (standalone mock, send_response mock)."""
		interaction = MagicMock()
		interaction.user.id = user_id
		interaction.guild.id = guild_id
		interaction.guild.fetch_ban = AsyncMock()
		with patch.object(self.module, "send_response", new=AsyncMock()) as respond, \
				patch.object(self.module, "queue"), \
				patch.object(EvidenceController, "add_evidence_standalone", new=AsyncMock()) as standalone :
			await self.module.Evidence.add.callback(self.cog, interaction, MagicMock(id=typed_user), info="proof",
			                                         **options)
		return standalone, respond

	def assert_refused(self, standalone, respond, message) :
		standalone.assert_not_awaited()
		self.assertEqual(respond.await_args.args[1], message)
		self.assertTrue(respond.await_args.kwargs.get("ephemeral"))

	# ============================================================
	async def test_another_servers_moderator_is_refused(self) :
		standalone, respond = await self.add(MODERATOR, OTHER, ban_id=str(BAN_ID))
		self.assert_refused(standalone, respond, EvidenceController.NOT_ORIGIN)

	async def test_another_servers_moderator_is_refused_on_a_hidden_ban(self) :
		self.bans.set_status(BAN_ID, HIDDEN)
		standalone, respond = await self.add(MODERATOR, OTHER, ban_id=str(BAN_ID))
		self.assert_refused(standalone, respond, EvidenceController.NOT_ORIGIN)
		self.assertTrue(self.bans.get(BAN_ID, override=True).hidden)

	async def test_origin_server_can_add_by_ban_id(self) :
		standalone, _ = await self.add(MODERATOR, ORIGIN, ban_id=str(BAN_ID))
		standalone.assert_awaited_once()
		self.assertEqual(standalone.await_args.args[1], BAN_ID)

	async def test_origin_server_can_add_without_ban_id(self) :
		standalone, _ = await self.add(MODERATOR, ORIGIN)
		standalone.assert_awaited_once()
		self.assertEqual(standalone.await_args.args[1], BAN_ID)

	async def test_staff_can_add_from_another_server(self) :
		standalone, _ = await self.add(STAFF, OTHER, ban_id=str(BAN_ID))
		standalone.assert_awaited_once()

	async def test_typed_user_must_be_the_bans_user(self) :
		for asking, guild in ((MODERATOR, ORIGIN), (STAFF, OTHER)) :
			with self.subTest(asking=asking) :
				standalone, respond = await self.add(asking, guild, typed_user=SOMEONE_ELSE, ban_id=str(BAN_ID))
				self.assert_refused(standalone, respond, EvidenceController.WRONG_USER)

	async def test_soft_deleted_ban_is_refused(self) :
		self.bans.delete_soft(BAN_ID)
		for asking, guild in ((MODERATOR, ORIGIN), (STAFF, OTHER)) :
			with self.subTest(asking=asking) :
				standalone, respond = await self.add(asking, guild, ban_id=str(BAN_ID))
				self.assert_refused(standalone, respond, EvidenceController.REMOVED)
		self.assertIsNotNone(self.bans.get(BAN_ID, override=True).deleted_at)

	async def test_invalid_ban_id_is_refused(self) :
		standalone, respond = await self.add(MODERATOR, ORIGIN, ban_id="not-a-number")
		self.assert_refused(standalone, respond, "That is not a valid ban ID.")


class AddEvidenceController(EvidenceTestCase) :
	"""EvidenceController.add_evidence(_standalone) with Discord mocked out and the test database behind it."""

	def setUp(self) :
		super().setUp()
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(patch.dict(os.environ, {"BANS" : "1", "EVIDENCE" : "2"}))
		stored = MagicMock(attachments=[], id=900)
		self.send_message = self.stack.enter_context(
			patch("classes.evidence.send_message", new=AsyncMock(return_value=stored)))
		self.queue = self.stack.enter_context(patch("classes.evidence.queue"))
		self.send_tracked = self.stack.enter_context(patch("classes.evidence.staffcopies.send_tracked"))
		self.post = self.stack.enter_context(patch("classes.evidence.evidencereview.post", new=MagicMock()))
		self.stack.enter_context(patch("view.buttons.banapproval.BanApproval"))
		# revoke_bans: the copies' deletion is queued; only the rows and the queued deletions are checked here.
		self.stack.enter_context(patch("classes.bans.ConfigData")).return_value.get_channel = AsyncMock(
			return_value=MagicMock())
		self.revoke_queue = self.stack.enter_context(patch("classes.bans.queue"))
		self.stack.enter_context(patch("classes.bans.Bans.delete_message", new=MagicMock()))

		self.interaction = MagicMock()
		self.interaction.guild.id = ORIGIN
		self.interaction.user.id = MODERATOR
		self.interaction.client.fetch_user = AsyncMock(return_value=MagicMock(id=USER))

	async def add_by_message(self, user_id: int = USER) :
		evidence = MagicMock(content="proof", attachments=[], message_snapshots=[])
		evidence.delete = AsyncMock()
		await EvidenceController.add_evidence(self.interaction, evidence, BAN_ID, MagicMock(id=user_id))

	async def add_standalone(self, user_id: int = USER) :
		await EvidenceController.add_evidence_standalone(self.interaction, BAN_ID, MagicMock(id=user_id), "proof", [])

	# ============================================================
	async def test_evidence_is_filed_under_the_bans_user(self) :
		await self.add_by_message(user_id=SOMEONE_ELSE)
		await self.add_standalone(user_id=SOMEONE_ELSE)
		self.assertEqual(self.proofs(), [(BAN_ID, USER), (BAN_ID, USER)])

	async def test_evidence_of_a_shared_ban_waits_for_staff(self) :
		"""It used to go straight to the ban's thread, where moderators of other servers can read it."""
		await self.add_standalone()
		self.post.assert_called_once()
		evidence = self.post.call_args.args[1]
		self.assertEqual((evidence.status, evidence.submitted_by, evidence.stored_message_id), ("pending", MODERATOR, 900))
		self.assertEqual(ProofTransactions().get(ban_id=BAN_ID, guild_id=OTHER), [])
		ban = self.bans.get(BAN_ID, override=True)
		self.assertTrue(ban.approved)
		self.send_tracked.assert_not_called()

	async def test_soft_deleted_ban_is_not_revived(self) :
		self.bans.set_status(BAN_ID, HIDDEN)
		self.bans.delete_soft(BAN_ID)
		for add in (self.add_by_message, self.add_standalone) :
			with self.subTest(add=add.__name__) :
				await add()
				ban = self.bans.get(BAN_ID, override=True)
				self.assertIsNotNone(ban.deleted_at)
				self.assertTrue(ban.hidden)
				self.assertTrue(ban.approved)
		self.assertEqual(self.proofs(), [])
		self.send_tracked.assert_not_called()

	async def test_hidden_ban_returns_to_review_and_is_not_shared_meanwhile(self) :
		# Shared once (a copy in another server's mod channel and in the checkall cache), then hidden.
		BanMessageTransactions().add_ban_message(BAN_ID, OTHER, 501)
		await self.bans.populate_cache()
		self.assertIn(str(BAN_ID), self.bans.local_cache.get(str(USER), {}))
		self.bans.set_status(BAN_ID, HIDDEN)
		self.interaction.client.get_guild.side_effect = lambda gid : MagicMock(id=gid)

		await self.add_by_message()

		# Intended: new evidence sends a hidden ban back to the review queue.
		ban = self.bans.get(BAN_ID, override=True)
		self.assertEqual((ban.hidden, ban.approved, ban.verified), (False, False, False))
		self.send_tracked.assert_called_once()
		# Not shared while pending: no lookup, no evidence and no copies for other servers, not in the cache.
		self.assertEqual(self.bans.get_all_user(USER), [])
		self.assertEqual(ProofTransactions().get(ban_id=BAN_ID, guild_id=OTHER), [])
		self.assertEqual(len(ProofTransactions().get(ban_id=BAN_ID, guild_id=ORIGIN)), 1)
		self.assertEqual(BanMessageTransactions().get_by_ban_id(BAN_ID), [])
		self.revoke_queue.return_value.add.assert_called_once()
		self.assertNotIn(str(USER), self.bans.local_cache)

	async def test_standalone_evidence_returns_a_hidden_ban_to_review_too(self) :
		# Evidence requests point servers to /evidence add, so its text and file options must count as well.
		self.bans.set_status(BAN_ID, HIDDEN)
		await self.add_standalone()
		ban = self.bans.get(BAN_ID, override=True)
		self.assertEqual((ban.hidden, ban.approved, ban.verified), (False, False, False))
		self.send_tracked.assert_called_once()


class PendingBanLookup(EvidenceTestCase) :
	"""/user lookup by ban ID: a ban back in the review queue is shown to its own server only."""

	def setUp(self) :
		super().setUp()
		self.bans.set_status(BAN_ID, PENDING)
		from modules import MemberLookup as module
		self.module = module
		bot = MagicMock()
		bot.fetch_user = AsyncMock(side_effect=lambda uid : MagicMock(id=uid))
		self.cog = module.MemberLookup(bot)

	async def lookup(self, user_id: int, guild_id: int, **options) :
		interaction = MagicMock()
		interaction.user.id = user_id
		interaction.guild.id = guild_id
		with patch.object(self.module, "LookUp") as view, \
				patch.object(self.module, "send_response", new=AsyncMock()) as respond :
			view.return_value.send_message = AsyncMock()
			await self.module.MemberLookup.lookup.callback(self.cog, interaction, ban_id=str(BAN_ID), **options)
		shown = view.return_value.send_message.await_args.args[2] if view.return_value.send_message.await_args else []
		return [ban.ban_id for ban in shown], respond

	async def test_other_server_does_not_find_a_pending_ban(self) :
		for asking in (MODERATOR, STAFF) :
			with self.subTest(asking=asking) :
				shown, respond = await self.lookup(asking, OTHER)
				self.assertEqual(shown, [])
				self.assertEqual(respond.await_args.args[1], "Ban not found.")

	async def test_origin_server_finds_its_pending_ban(self) :
		shown, _ = await self.lookup(MODERATOR, ORIGIN)
		self.assertEqual(shown, [BAN_ID])

	async def test_staff_override_finds_a_pending_ban(self) :
		shown, _ = await self.lookup(STAFF, OTHER, override=True)
		self.assertEqual(shown, [BAN_ID])


if __name__ == "__main__" :
	unittest.main()
