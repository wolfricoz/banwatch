"""Tests for the evidence audit behind /staff audit_evidence (compliance/04-dpia.md, action 10).

A text check (flagged terms and PII heuristics over evidence text) and a random sample for a person to review,
preferring entries with screenshots. Read-only; the report goes to the staff member only.
"""
import json
import random
import unittest
from types import SimpleNamespace

from classes import evidenceaudit
from classes.evidenceaudit import Entry, Finding
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions
from database.transactions.ServerTransactions import ServerTransactions

TERMS = {"block" : [SimpleNamespace(term="doxx", regex=False)], "review" : [], "countreview" : [], "redact" : [],
         "countblock" : []}


class TextCheck(unittest.IsolatedAsyncioTestCase) :
	async def test_pii_and_flagged_terms_are_found(self) :
		entries = [Entry(1, 10, "He posted her phone number 555-123-4567 in general"),
		           Entry(2, 11, "Screenshot of the raid in #general"),
		           Entry(3, 12, "He tried to doxx a member"),
		           Entry(4, 13, "")]
		findings = await evidenceaudit.check_texts(entries, TERMS)
		self.assertEqual([(f.entry.proof_id, f.rule) for f in findings], [(1, "Possible PII"), (3, "Blocked term")])


class Sample(unittest.TestCase) :
	def test_prefers_entries_with_screenshots(self) :
		entries = [Entry(i, i, "t", ["https://cdn/x.png"] if i % 2 else []) for i in range(1, 41)]
		picked = evidenceaudit.pick_sample(entries, 5, random.Random(1))
		self.assertEqual(len(picked), 5)
		self.assertTrue(all(entry.attachments for entry in picked))

	def test_falls_back_to_all_entries_and_never_exceeds_what_exists(self) :
		entries = [Entry(1, 1, "a"), Entry(2, 2, "b", ["f"])]
		self.assertEqual(len(evidenceaudit.pick_sample(entries, 20, random.Random(1))), 2)


class Report(unittest.TestCase) :
	def test_report_lists_hits_and_sample_with_thread_links(self) :
		hit = Finding(Entry(1, 10, "phone 555-123-4567"), "Possible PII")
		sampled = Entry(2, 11, "raid screenshot", ["https://cdn/a.png"], approved_message=555)
		message, content = evidenceaudit.build_report([hit], [sampled], total=40, guild_id=42)
		self.assertLessEqual(len(message), 2000)
		self.assertIn("40 evidence entries checked", message)
		self.assertIn("Possible PII: 1", message)
		self.assertIn("nothing was changed", message)
		self.assertIn("1 | 10 | Possible PII | phone 555-123-4567", content)
		self.assertIn("https://discord.com/channels/42/555", content)
		self.assertIn("file: https://cdn/a.png", content)

	def test_bad_attachment_json_does_not_break_the_audit(self) :
		entries = evidenceaudit.to_entries([(1, 10, "t", "not json", None), (2, 11, None, json.dumps(["a"]), 9)])
		self.assertEqual([e.attachments for e in entries], [[], ["a"]])
		self.assertEqual(entries[1].text, "")


class AuditQuery(unittest.TestCase) :
	guild_id = 395614061393477632

	def setUp(self) :
		create_bot_database()
		ServerTransactions().add(self.guild_id, "owner", "server_name", 100, "invite")
		BanTransactions().add(1, self.guild_id, "reason", "staff")
		BanTransactions().update(1 + self.guild_id, message=555)
		ProofTransactions().add(1 + self.guild_id, 2, "screenshot of the raid", ["https://cdn/a.png"])

	def tearDown(self) :
		drop_bot_database()

	def test_get_for_audit_returns_the_columns_the_audit_needs(self) :
		[(proof_id, ban_id, text, attachments, approved_message)] = ProofTransactions().get_for_audit()
		self.assertEqual((ban_id, text, approved_message), (1 + self.guild_id, "screenshot of the raid", 555))
		self.assertEqual(json.loads(attachments), ["https://cdn/a.png"])


if __name__ == "__main__" :
	unittest.main()
