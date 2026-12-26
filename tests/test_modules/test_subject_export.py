"""Tests for /dev export_user (classes/support/subject_export.py): everything stored about one user, for a data
subject request (compliance/06 §4).

The export must include hidden and soft-deleted bans, find suppression rows and staff-channel posts whose ban row is
already gone, keep Discord ids exact, and leave other users' records out. It reads the settings files without
creating or changing them, and downloads evidence attachments from Discord's hosts only, one folder per ban.
"""
import csv
import io
import json
import logging
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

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
from resources.bans.ban_status import APPROVED, HIDDEN, VERIFIED

GUILD = 395614061393477632
OTHER_GUILD = 512000000000000000
ERASED_GUILD = 733000000000000000
USER = 1081004946872352958
SOMEONE_ELSE = 917000000000000000


def settings_folder(test, current=None, old=None, legacy=None) :
	"""A temporary settings folder with the given files, and the export pointed at it."""
	folder = tempfile.TemporaryDirectory()
	test.addCleanup(folder.cleanup)
	config = os.path.join(folder.name, "Config.json")
	old_config = os.path.join(folder.name, "old", "config.json")  # a separate folder: Windows ignores case
	appeals = os.path.join(folder.name, "appeals.json")
	if current is not None :
		with open(config, "w") as f :
			json.dump({"user_blacklist" : current, "blacklist" : [], "checklist" : []}, f)
	if old is not None :
		os.makedirs(os.path.dirname(old_config))
		with open(old_config, "w") as f :
			json.dump({"user_blacklist" : old}, f)
	if legacy is not None :
		with open(appeals, "w") as f :
			json.dump({str(USER) : legacy}, f)
	for name, path in (("CONFIG_PATH", config), ("OLD_CONFIG_PATH", old_config), ("APPEALS_PATH", appeals)) :
		patcher = patch.object(subject_export, name, path)
		patcher.start()
		test.addCleanup(patcher.stop)
	return folder.name, appeals


async def build_with_settings(test, **files) :
	settings_folder(test, **files)
	return await subject_export.build(USER)


class Export(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		for guild, name in ((GUILD, "Origin"), (OTHER_GUILD, "Recipient"), (ERASED_GUILD, "Erased origin")) :
			ServerTransactions().add(guild, "owner", name, 100, "invite")
		bans = BanTransactions()
		bans.add(USER, GUILD, "Harassed members", "mod (1)", status=VERIFIED, approved_by="staffer (5)")
		bans.add(USER, OTHER_GUILD, "Ban evasion", "mod (2)", status=HIDDEN)
		bans.add(SOMEONE_ELSE, GUILD, "Someone else's ban", "mod (1)", status=APPROVED)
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
		return await build_with_settings(self, current=[USER] if blacklisted else [], legacy=legacy)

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
		self.assertEqual([row["listed"] for row in sections["blacklist"]], [True])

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


class FakeUpload :
	"""Stands in for aiohttp.ClientSession: records the request and answers like the download service."""

	def __init__(self, status=200, body=None) :
		self.status, self.ok, self.body, self.calls = status, status == 200, body, []

	def __call__(self, *args, **kwargs) :
		return self

	async def __aenter__(self) :
		return self

	async def __aexit__(self, *exc) :
		return False

	def post(self, url, headers=None, data=None, timeout=None) :
		self.calls.append((url, headers, data))
		return self

	async def json(self) :
		return self.body


class Upload(unittest.IsolatedAsyncioTestCase) :
	ENV = {"DOWNLOAD_URL_BACKEND" : "https://api.example", "DOWNLOAD_URL_FRONTEND" : "https://dl.example",
	       "DOWNLOAD_API" : "key"}

	async def _upload(self, fake, env=None) :
		with patch.dict(os.environ, env if env is not None else self.ENV), \
				patch.object(subject_export.aiohttp, "ClientSession", new=fake) :
			return await subject_export.upload(b"zip", 42)

	async def test_a_one_time_password_link_without_the_user_id(self) :
		fake = FakeUpload(body={"guid" : "abc"})
		result = await self._upload(fake)
		self.assertEqual(result["link"], "https://dl.example/download/42/abc")
		self.assertEqual(len(result["password"]), 8)
		url, headers, form = fake.calls[0]
		self.assertEqual((url, headers), ("https://api.example/register/42", {"Authorization" : "Bearer key"}))
		fields = {field[0]["name"] : field[2] for field in form._fields}
		self.assertEqual(fields["max_downloads"], "1")
		self.assertNotIn(str(USER), " ".join(str(value) for value in fields.values()))

	async def test_no_service_or_a_failure_gives_none(self) :
		with patch.dict(os.environ, {}, clear=False) :
			for name in self.ENV :
				os.environ.pop(name, None)
			self.assertIsNone(await subject_export.upload(b"zip", 42))
		self.assertIsNone(await self._upload(FakeUpload(status=500)))
		self.assertIsNone(await self._upload(FakeUpload(body={})))


class Settings(unittest.TestCase) :
	def test_the_obsolete_blacklist_file_is_reported(self) :
		settings_folder(self, current=[], old=[USER])
		rows = subject_export.blacklist_rows(USER)
		self.assertEqual([(row["status"].split(":")[0], row["listed"]) for row in rows],
		                 [("in use", False), ("obsolete", True)])

	def test_ids_stored_as_text_still_match(self) :
		settings_folder(self, current=[str(USER)])
		self.assertTrue(subject_export.blacklist_rows(USER)[0]["listed"])

	def test_missing_files_are_not_created(self) :
		folder, appeals = settings_folder(self)
		self.assertEqual(subject_export.legacy_appeal_rows(USER), [])
		self.assertEqual([row["listed"] for row in subject_export.blacklist_rows(USER)], [False])
		self.assertEqual(os.listdir(folder), [])


def evidence_export(*attachments) :
	return {"sections" : {"evidence" : [{"ban_id" : str(USER + GUILD), "id" : n, "attachments" : raw}
	                                    for n, raw in enumerate(attachments, start=1)]}}


class FakeResponse :
	"""Serves its body in small chunks, the way aiohttp delivers a download over the network."""

	def __init__(self, body: bytes, status=200, length=None) :
		self.status = status
		self.headers = {"Content-Length" : str(len(body) if length is None else length)}
		self.content = self
		self._body = body

	async def iter_chunked(self, size) :
		for start in range(0, len(self._body), 16 * 1024) :
			yield self._body[start :start + 16 * 1024]


class Evidence(unittest.IsolatedAsyncioTestCase) :
	def test_links_from_json_lists_and_old_free_text(self) :
		self.assertEqual(subject_export.attachment_links('["https://cdn.discordapp.com/a/1/x.png"]'),
		                 ["https://cdn.discordapp.com/a/1/x.png"])
		self.assertEqual(subject_export.attachment_links("see https://cdn.discordapp.com/a/2/y.png and more"),
		                 ["https://cdn.discordapp.com/a/2/y.png"])
		self.assertEqual(subject_export.attachment_links("[]"), [])
		self.assertEqual(subject_export.attachment_links(None), [])

	def test_one_folder_per_ban(self) :
		files = subject_export.evidence_files(evidence_export(
			'["https://cdn.discordapp.com/attachments/1/2/shot one.png?ex=1&is=2&hm=3", '
			'"https://cdn.discordapp.com/attachments/1/3/b.jpg"]'))
		self.assertEqual([f.path for f in files],
		                 [f"evidence/{USER + GUILD}/1-1-shot_one.png", f"evidence/{USER + GUILD}/1-2-b.jpg"])

	async def test_refreshes_then_downloads_discord_links_only(self) :
		files = subject_export.evidence_files(evidence_export(
			'["https://cdn.discordapp.com/a/old.png", "https://evil.example/x.png", '
			'"https://media.discordapp.net/a/gone.png"]'))
		fetched = []

		async def refresh(links) :
			self.assertNotIn("https://evil.example/x.png", links)
			return {"https://cdn.discordapp.com/a/old.png" : "https://cdn.discordapp.com/a/new.png"}

		async def download(link, limit) :
			fetched.append(link)
			if "gone" in link :
				raise subject_export.DownloadError("HTTP 404")
			return b"image"

		contents = await subject_export.fetch_evidence(files, refresh, download)
		self.assertEqual(fetched, ["https://cdn.discordapp.com/a/new.png", "https://media.discordapp.net/a/gone.png"])
		self.assertEqual(list(contents.values()), [b"image"])
		self.assertEqual([f.status.split(":")[0] for f in files], ["downloaded", "not downloaded", "not downloaded"])
		self.assertIn("HTTP 404", files[2].status)

	async def test_a_failed_refresh_falls_back_to_the_stored_links(self) :
		files = subject_export.evidence_files(evidence_export('["https://cdn.discordapp.com/a/x.png"]'))

		async def refresh(links) :
			raise RuntimeError("discord down")

		async def download(link, limit) :
			return b"data"

		await subject_export.fetch_evidence(files, refresh, download)
		self.assertEqual(files[0].status, "downloaded")

	async def test_the_whole_body_is_read_not_just_the_first_chunk(self) :
		body = os.urandom(300 * 1024)
		self.assertEqual(await subject_export.read_body(FakeResponse(body), len(body)), body)

	async def test_oversized_cut_short_and_failed_downloads_are_refused(self) :
		body = os.urandom(200 * 1024)
		with self.assertRaisesRegex(subject_export.DownloadError, "larger than") :
			await subject_export.read_body(FakeResponse(body), len(body) - 1)
		with self.assertRaisesRegex(subject_export.DownloadError, "incomplete") :
			await subject_export.read_body(FakeResponse(body[:1000], length=len(body)), len(body))
		with self.assertRaisesRegex(subject_export.DownloadError, "HTTP 404") :
			await subject_export.read_body(FakeResponse(b"", status=404), 10)

	def test_one_zip_holds_the_data_and_the_evidence_folders(self) :
		export = {"user_id" : str(USER), "generated_at" : "now",
		          "sections" : {name : [] for name in subject_export.SECTIONS}}
		files = [subject_export.EvidenceFile("7", "2", "https://x", "evidence/7/2-1-a.png", "downloaded")]
		archive = zipfile.ZipFile(io.BytesIO(subject_export.to_zip(export, files, {"evidence/7/2-1-a.png" : b"png"})))
		self.assertEqual(archive.read("evidence/7/2-1-a.png"), b"png")
		self.assertIn("export.json", archive.namelist())
		self.assertIn("evidence/manifest.csv", archive.namelist())

	def test_the_manifest_is_in_the_data_zip(self) :
		export = {"user_id" : str(USER), "generated_at" : "now",
		          "sections" : {name : [] for name in subject_export.SECTIONS}}
		files = [subject_export.EvidenceFile("1", "2", "https://x", "evidence/1/2-1-x", "not downloaded: test")]
		archive = zipfile.ZipFile(io.BytesIO(subject_export.to_zip(export, files)))
		manifest = list(csv.reader(io.StringIO(archive.read("evidence/manifest.csv").decode())))
		self.assertEqual(manifest[1][:4], ["1", "2", "evidence/1/2-1-x", "not downloaded: test"])
		self.assertIn("0 of 1 downloaded", archive.read("README.txt").decode())


if __name__ == "__main__" :
	unittest.main()
