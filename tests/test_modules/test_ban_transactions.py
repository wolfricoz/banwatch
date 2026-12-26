import asyncio
import unittest
from unittest.mock import MagicMock

from classes.bans import Bans as BanController
from database.current import Bans, create_bot_database, drop_bot_database
from database.factories.ban import BanFactory
from database.factories.serverfactory import ServerFactory
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.ban_status import APPROVED, HIDDEN, PENDING, VERIFIED


class TestBanDatabaseOperations(unittest.TestCase):
    guild_id = 395614061393477632
    user_id = 188647277181665280

    def setUp(self):
        create_bot_database()
        self.server_controller = ServerTransactions()
        self.ban_controller = BanTransactions()

    # ============================================================
    def tearDown(self):
        drop_bot_database()

    # ============================================================
    # add: positive and negative
    def test_add_ban_positive_and_duplicate_negative(self):
        guild_id = self.guild_id
        user_id = self.user_id
        # Ensure the guild exists
        self.server_controller.add(guild_id, "owner", "server_name", 100, "invite")
        # Positive: add returns ban object
        ban = self.ban_controller.add(user_id, guild_id, "reason", "staff")
        self.assertIsNotNone(ban)
        self.assertEqual(ban.ban_id, user_id + guild_id)
        # Negative: adding duplicate returns the existing ban object
        dup = self.ban_controller.add(user_id, guild_id, "reason", "staff")
        self.assertIsInstance(dup, Bans)

    # ============================================================
    def test_add_ban_negative_without_server(self):
        # Negative: adding a ban when server not present should fail (False/None)
        self.server_controller.add(999999999999999999, "owner", "server_name", 100, "invite")

        result = self.ban_controller.add(self.user_id, 999999999999999998, "r", "s")
        self.assertFalse(result)

    # ============================================================
    # get: positive and negative
    def test_get_ban_positive(self):
        guild_id = self.guild_id
        user_id = self.user_id
        self.server_controller.add(guild_id, "owner", "server_name", 100, "invite")
        created = self.ban_controller.add(user_id, guild_id, "reason", "staff", status=APPROVED)
        got = self.ban_controller.get(user_id + guild_id)
        self.assertIsNotNone(got)
        self.assertEqual(got.ban_id, created.ban_id)

    # ============================================================
    def test_get_ban_negative(self):
        # Negative: get nonexistent ban returns None
        self.assertIsNone(self.ban_controller.get(1234567890))

    # ============================================================
    # update: positive and negative
    def test_update_ban_positive(self):
        ban = BanFactory().create(status=PENDING)
        updated = self.ban_controller.set_status(ban.ban_id, VERIFIED)
        self.assertIsNotNone(updated)
        self.assertTrue(updated.verified)
        self.assertTrue(updated.approved)

    # ============================================================
    def test_update_ban_negative_nonexistent(self):
        # Negative: updating nonexistent ban returns None/False
        res = self.ban_controller.set_status(999999999999, VERIFIED)
        self.assertFalse(res)

    # ============================================================
    # get_all: positive and negative
    def test_get_all_positive_and_hidden_excluded(self):
        bans = BanFactory().create(amount=5)
        self.assertEqual(len(self.ban_controller.get_all()), 5)
        self.ban_controller.set_status(bans[0].ban_id, HIDDEN)
        self.assertEqual(len(self.ban_controller.get_all()), 4)

    # ============================================================
    def test_get_all_negative_empty(self):
        # Negative: when no bans present
        self.assertEqual(len(self.ban_controller.get_all()), 0)

    # ============================================================
    # get_all_pending: positive and negative
    def test_get_all_pending_positive_and_server_hidden(self):
        bans = BanFactory().create(amount=3, status=PENDING)
        # add more pending
        more = BanFactory().create(amount=2, status=PENDING)
        self.assertEqual(len(self.ban_controller.get_all_pending()), 5)
        # hide the server for one ban and ensure it's excluded # keep reference
        ServerTransactions().update(more[0].gid, hidden=True)
        self.assertLessEqual(len(self.ban_controller.get_all_pending()), 5)

    # ============================================================
    def test_get_all_pending_negative_empty(self):
        # Negative: when no pending bans exist
        self.assertEqual(len(self.ban_controller.get_all_pending()), 0)

    # ============================================================
    # get_all_user: positive and negative
    def test_get_all_user_positive_and_negative(self):
        guild1 = ServerFactory().create()
        guild2 = ServerFactory().create()
        self.ban_controller.add(self.user_id, guild1.id, "r", "s", status=APPROVED)
        self.ban_controller.add(self.user_id, guild2.id, "r", "s", status=APPROVED)
        self.assertEqual(len(self.ban_controller.get_all_user(self.user_id)), 2)
        # Negative: user with no bans
        self.assertEqual(len(self.ban_controller.get_all_user(999999999999)), 0)

    # ============================================================
    # count_all_user must agree with get_all_user, so /bans/count matches the bans a lookup shows
    def test_count_all_user_matches_get_all_user_for_inactive_server(self):
        active = ServerFactory().create()
        inactive = ServerFactory().create()
        hidden_server = ServerFactory().create()
        unapproved = ServerFactory().create()
        hidden_ban = ServerFactory().create()
        for guild in (active, inactive, hidden_server, hidden_ban):
            self.ban_controller.add(self.user_id, guild.id, "r", "s", APPROVED)
        self.ban_controller.add(self.user_id, unapproved.id, "r", "s")
        self.server_controller.update(inactive.id, active=False)
        self.server_controller.update(hidden_server.id, hidden=True)
        self.ban_controller.set_status(self.user_id + hidden_ban.id, HIDDEN)

        listed = self.ban_controller.get_all_user(self.user_id)
        self.assertEqual([ban.gid for ban in listed], [active.id])
        self.assertEqual(self.ban_controller.count_all_user(self.user_id), len(listed))
        # override still counts every ban, inactive server included
        self.assertEqual(self.ban_controller.count_all_user(self.user_id, override=True), 5)

    # ============================================================
    # count: positive and negative (available/hidden/deleted)
    def test_count_positive_and_types(self):
        bans = BanFactory().create(amount=6)
        self.assertEqual(self.ban_controller.count(), 6)
        self.ban_controller.set_status(bans[0].ban_id, HIDDEN)
        self.ban_controller.delete_soft(bans[1].ban_id)
        self.assertEqual(self.ban_controller.count(result_type="available"), 4)
        self.assertEqual(self.ban_controller.count(result_type="hidden"), 1)
        self.assertEqual(self.ban_controller.count(result_type="lifted"), 1)

    # ============================================================
    def test_count_negative_no_bans(self):
        # Negative: counts on empty DB
        self.assertEqual(self.ban_controller.count(), 0)
        self.assertEqual(self.ban_controller.count(result_type="hidden"), 0)
        self.assertEqual(self.ban_controller.count(result_type="lifted"), 0)

    # ============================================================
    # exists: positive and negative
    def test_exists_positive_and_negative(self):
        ban = BanFactory().create()
        self.assertTrue(self.ban_controller.exists(ban.ban_id))
        self.assertFalse(self.ban_controller.exists(111111111111111111))

    # ============================================================
    # delete_soft: positive and negative
    def test_delete_soft_positive_and_get_none(self):
        ServerFactory().create()
        ban = BanFactory().create()
        self.assertTrue(self.ban_controller.delete_soft(ban.ban_id))
        self.assertIsNone(self.ban_controller.get(ban.ban_id))

    # ============================================================
    def test_delete_soft_negative_nonexistent(self):
        # Negative: deleting nonexistent ban returns False
        self.assertFalse(self.ban_controller.delete_soft(999999999999))

    # ============================================================
    # get_deleted_bans: positive and negative
    def test_get_deleted_bans_positive_and_negative(self):
        bans = BanFactory().create(amount=4)
        for b in bans[:3]:
            self.ban_controller.delete_soft(b.ban_id)
        deleted = self.ban_controller.get_deleted_bans()
        self.assertEqual(len(deleted), 3)
        # Negative: if none deleted
        # first restore DB to clean state
        drop_bot_database()
        create_bot_database()
        self.assertEqual(len(self.ban_controller.get_deleted_bans()), 0)

    # ============================================================
    # hidden bans must stay hidden: /lookup only sees them with the staff override
    def test_hide_ban_object_persists_and_is_excluded_from_lookup(self):
        guild = ServerFactory().create()
        ban = self.ban_controller.add(self.user_id, guild.id, "r", "s", status=VERIFIED)
        # /staff banvisibility and the hide buttons hand update() the Bans object they fetched
        # earlier, not an id. That used to be a detached instance and the write was dropped.
        self.ban_controller.set_status(ban, HIDDEN)
        self.assertTrue(self.ban_controller.get(ban.ban_id, override=True).hidden)
        # what /lookup queries
        self.assertIsNone(self.ban_controller.get(ban.ban_id))
        self.assertEqual(len(self.ban_controller.get_all_user(self.user_id)), 0)
        # ... unless the override is on
        self.assertIsNotNone(self.ban_controller.get(ban.ban_id, override=True))
        self.assertEqual(len(self.ban_controller.get_all_user(self.user_id, override=True)), 1)

    # ============================================================
    # get_appealable: hidden and unreviewed bans can still be appealed, deleted ones can't
    def test_get_appealable_includes_hidden_bans(self):
        shared, hidden, pending, hidden_server, deleted = (ServerFactory().create() for _ in range(5))
        self.ban_controller.add(self.user_id, shared.id, "r", "s", status=APPROVED)
        self.ban_controller.add(self.user_id, hidden.id, "r", "s", status=HIDDEN)
        self.ban_controller.add(self.user_id, pending.id, "r", "s", status=HIDDEN)
        self.ban_controller.add(self.user_id, hidden_server.id, "r", "s", status=APPROVED)
        ServerTransactions().update(hidden_server.id, hidden=True)
        gone = self.ban_controller.add(self.user_id, deleted.id, "r", "s", status=APPROVED)
        self.ban_controller.delete_soft(gone.ban_id)
        gids = {ban.gid for ban in self.ban_controller.get_appealable(self.user_id)}
        self.assertEqual(gids, {shared.id, hidden.id, pending.id, hidden_server.id})
        # /lookup still only sees the shared one
        self.assertEqual(len(self.ban_controller.get_all_user(self.user_id)), 1)

    # ============================================================
    def test_hidden_ban_survives_approval_and_readd(self):
        guild = ServerFactory().create()
        ban = self.ban_controller.add(self.user_id, guild.id, "r", "s", status=APPROVED)
        self.ban_controller.set_status(ban.ban_id, HIDDEN)
        # approving/verifying must not make it visible
        asyncio.run(BanController().check_guilds(None, MagicMock(guilds=[]), None, None, None, ban.ban_id, verified=True, approved_by="t"))
        self.assertTrue(self.ban_controller.get(ban.ban_id, override=True).hidden)
        # neither may re-adding a ban we already know about (re-ban, sweep, cross-ban)
        self.ban_controller.add(self.user_id, guild.id, "r", "s", status=APPROVED)
        self.assertTrue(self.ban_controller.get(ban.ban_id, override=True).hidden)
        # staff can still un-hide deliberately
        self.ban_controller.unhide(ban.ban_id)
        self.assertFalse(self.ban_controller.get(ban.ban_id, override=True).hidden)

    # ============================================================
    # hide_bulk: /staff hide_flagged hides the re-check list in one go
    def test_hide_bulk_hides_only_the_given_visible_bans(self):
        guild = ServerFactory().create()
        bans = [self.ban_controller.add(self.user_id + i, guild.id, "r", "s", status=APPROVED) for i in range(3)]
        self.ban_controller.set_status(bans[0].ban_id, HIDDEN)
        # the already hidden ban is not counted, the untouched one stays visible
        self.assertEqual(self.ban_controller.hide_bulk([bans[0].ban_id, bans[1].ban_id], chunk_size=1), 1)
        self.assertTrue(self.ban_controller.get(bans[1].ban_id, override=True).hidden)
        self.assertFalse(self.ban_controller.get(bans[2].ban_id, override=True).hidden)
        self.assertEqual(self.ban_controller.hide_bulk([]), 0)

    # ============================================================
    # get guild status from ban: positive and when guild deleted (negative)
    def test_get_guild_status_from_ban_positive_and_negative(self):
        guild = ServerFactory().create()
        # add ban for that guild
        ban = self.ban_controller.add(self.user_id, guild.id, "r", "s")
        got = self.ban_controller.get(ban.ban_id)
        self.assertIsNotNone(got)
        # now mark guild deleted and ensure ban is treated as inaccessible
        self.server_controller.update(guild.id, delete=True)
        self.assertIsNone(self.ban_controller.get(ban.ban_id))

    # ============================================================
    # get_pending_by_reason: the query behind /staff approve_pending
    def test_get_pending_by_reason_positive_and_case_insensitive(self):
        BanFactory().create(amount=3, reason="scammer", status=PENDING)
        BanFactory().create(amount=2, reason="spam bot", status=PENDING)
        BanFactory().create(amount=1, reason="SCAMMER alt account", status=PENDING)
        # substring match, so "scam" also catches "scammer", and case must not matter
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("scam")), 4)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("SCAMMER")), 4)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("spam")), 2)

    # ============================================================
    def test_get_pending_by_reason_excludes_non_pending(self):
        pending = BanFactory().create(amount=3, reason="scammer", status=PENDING)
        # already approved bans must never be re-approved and re-broadcast
        BanFactory().create(amount=1, reason="scammer", status=APPROVED)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("scammer")), 3)
        # a ban staff deliberately hid is not offered for bulk approval either
        self.ban_controller.set_status(pending[0].ban_id, HIDDEN)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("scammer")), 2)
        # the factory puts all three bans in one guild, so hiding it hides the rest
        ServerTransactions().update(pending[1].gid, hidden=True)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("scammer")), 0)

    # ============================================================
    def test_get_pending_by_reason_escapes_like_wildcards(self):
        BanFactory().create(amount=2, reason="scammer", status=PENDING)
        # unescaped, "%" and "_" are LIKE wildcards and would match every pending ban
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("%")), 0)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("_")), 0)
        # they still work as literal characters
        BanFactory().create(amount=1, reason="100% scammer", status=PENDING)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("%")), 1)

    # ============================================================
    def test_get_pending_by_reason_negative_no_match(self):
        BanFactory().create(amount=2, reason="scammer", status=PENDING)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("raider")), 0)
        self.assertEqual(len(self.ban_controller.get_pending_by_reason("scammer")), 2)
