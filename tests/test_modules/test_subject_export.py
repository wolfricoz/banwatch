"""Tests for /dev export_user (classes/support/subject_export.py): everything stored about one user, for a data
subject request (compliance/06 §4).

The export must include hidden and soft-deleted bans, find suppression rows and staff-channel posts whose ban row is
already gone, keep Discord ids exact, and leave other users' records out.
"""
import csv
import io
import json
import logging
import unittest
import zipfile
from unittest.mock import AsyncMock, patch

from classes.support import subject_export
from database.current import Warnings, create_bot_database, drop_bot_database
from database.transactions.AppealMsgTransactions import AppealMsgTransactions
from database.transactions.AppealsTransactions import AppealsDbTransactions
from database.transactions.BanMessageTransactions import BanMessageTransactions
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions

GUILD = 395614061393477632
OTHER_GUILD = 512000000000000000
ERASED_GUILD = 733000000000000000
USER = 1081004946872352958
SOMEONE_ELSE = 917000000000000000


class Export(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		for guild, name in ((GUILD, "Origin"), (OTHER_GUILD, "Recipient"), (ERASED_GUILD, "Erased origin")) :
			ServerTransactions().add(guild, "owner", name, 100, "invite")
		bans = BanTransactions()
		bans.add(USER, GUILD, "Harassed members", "mod (1)", approved=True, approved_by="staffer (5)", verified=True)
		bans.add(USER, OTHER_GUILD, "Ban evasion", "mod (2)", hidden=True)
		bans.add(SOMEONE_ELSE, GUILD, "Someone else's ban", "mod (1)", approved=True)
		bans.delete_soft(USER + OTHER_GUILD)
		BanMessageTransactions().add_ban_message(USER + GUILD, OTHER_GUILD, 555)
		ProofTransactions().add(USER + GUILD, USER, "Screenshots of the messages", ["https://cdn.example/a.png"])
		appeal = AppealsDbTransactions().add(USER + GUILD, "I did not do this")
		AppealMsgTransactions().add("Please look again", USER, GUILD, appeal.id)
		# An erased ban: its row is gone, but its suppression and a staff-channel post remain.
		SuppressionTransactions().add(USER + ERASED_GUILD, ERASED_GUILD, "erasure")
		StaffChannelMessageTransactions().add(USER + ERASED_GUILD, 42, 777)
		StaffChannelMessageTransactions().add(SOMEONE_ELSE + GUILD, 42, 778)
		with BanTransactions().createsession() as session :
			session.add(Warnings(user_id=USER, guild_id=GUILD, reason="Spamming"))
			session.commit()

	def tearDown(self) :
		drop_bot_database()

	async def _build(self, blacklisted=True, legacy=None) :
		with patch.object(subject_export.Configer, "is_user_blacklisted", new=AsyncMock(return_value=blacklisted)), \
				patch.object(subject_export.Configer, "get_user_appeals", new=AsyncMock(return_value=legacy)) :
			return await subject_export.build(USER)

	async def test_every_section_finds_the_users_records_only(self) :
		sections = (await self._build(legacy={str(GUILD) : {"reason" : "old", "status" : "denied"}}))["sections"]
		self.assertEqual(list(sections), list(subject_export.SECTIONS))
		bans = {row["ban_id"] : row for row in sections["bans"]}
		self.assertEqual(set(bans), {str(USER + GUILD), str(USER + OTHER_GUILD)})
		self.assertEqual(bans[str(USER + GUILD)]["server_name"], "Origin")
		self.assertEqual(bans[str(USER + GUILD)]["retention_category"], "verified")
		self.assertIsNotNone(bans[str(USER + OTHER_GUILD)]["deleted_at"])
		self.assertTrue(bans[str(USER + OTHER_GUILD)]["hidden"])
		self.assertEqual([c["server_name"] for c in sections["delivered_copies"]], ["Recipient"])
		self.assertEqual(len(sections["evidence"]), 1)
		self.assertEqual(sections["appeals"][0]["message"], "I did not do this")
		self.assertEqual(sections["appeal_messages"][0]["message"], "Please look again")
		self.assertEqual(sections["warnings"][0]["reason"], "Spamming")
		self.assertEqual(sections["legacy_appeals"], [{"server_id" : str(GUILD), "reason" : "old", "status" : "denied"}])
		self.assertEqual(sections["blacklist"], [{"blacklisted" : True}])

	async def test_records_of_an_erased_ban_are_still_found(self) :
		sections = (await self._build())["sections"]
		self.assertEqual([s["ban_id"] for s in sections["suppressions"]], [str(USER + ERASED_GUILD)])
		self.assertEqual(sections["suppressions"][0]["server_name"], "Erased origin")
		self.assertEqual([p["message_id"] for p in sections["staff_channel_posts"]], [777])

	async def test_the_zip_keeps_ids_exact_and_warns_about_third_parties(self) :
		export = await self._build(blacklisted=False)
		archive = zipfile.ZipFile(io.BytesIO(subject_export.to_zip(export)))
		names = set(archive.namelist())
		self.assertIn("README.txt", names)
		self.assertIn("bans.csv", names)
		self.assertNotIn("servers_owned.csv", names)  # empty sections get no CSV
		self.assertIn("INTERNAL WORKING COPY", archive.read("README.txt").decode())
		data = json.loads(archive.read("export.json"))
		self.assertEqual(data["user_id"], str(USER))
		rows = list(csv.DictReader(io.StringIO(archive.read("bans.csv").decode())))
		self.assertEqual({row["uid"] for row in rows}, {str(USER)})

	def test_filename(self) :
		self.assertTrue(subject_export.filename(USER).startswith(f"banwatch-export-{USER}-"))


if __name__ == "__main__" :
	unittest.main()
