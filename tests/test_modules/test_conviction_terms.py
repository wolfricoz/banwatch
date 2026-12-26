"""Tests for the conviction terms as "redact" flagged terms (compliance/04-dpia.md, action 6).

A redact term is a review hit when a ban comes in, so the ban is held for staff before it is shared, and the
daily task rewrites stored reasons that match. The patterns use word boundaries; the old ILIKE substrings also
matched words such as "torpedo" and "bridegroom".
"""
import importlib.util
import logging
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from classes.TermsChecker import TermsChecker
from classes.ban import redaction
from classes.ban.BanChecker import BanChecker, BanCheckerStatus
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.FlaggedTermsTransactions import FlaggedTermsTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.BanCheckVariables import CONVICTION_TERMS, REDACTED_REASON
from resources.bans.ban_status import APPROVED

TERMS = [SimpleNamespace(term=pattern, regex=True) for pattern in CONVICTION_TERMS]


def matches(text) -> bool :
	return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in CONVICTION_TERMS)


class Patterns(unittest.TestCase) :
	def test_conviction_language_matches(self) :
		for text in ("he is a pedo", "known Paedophile", "PEDOPHILES in the server", "groomed a member",
		             "grooming minors", "a groomer", "was convicted in 2021", "has a conviction") :
			with self.subTest(text=text) :
				self.assertTrue(matches(text))

	def test_the_old_false_positives_no_longer_match(self) :
		for text in ("torpedo spam in voice", "the bridegroom emote", "speedometer", "convinced others to raid") :
			with self.subTest(text=text) :
				self.assertFalse(matches(text))

	def test_known_limit_hyphenated_words_still_match(self) :
		# A hyphen is a word boundary, so "well-groomed" matches. Rare in ban reasons, and it only means a staff
		# review or a rewrite; recorded here so nobody mistakes it for a regression.
		self.assertTrue(matches("a well-groomed avatar"))

	def test_the_migration_seeds_the_same_patterns(self) :
		path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "d7e2b4c9a1f3_seed_conviction_redact_terms.py"
		spec = importlib.util.spec_from_file_location("seed_conviction_terms", path)
		migration = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(migration)
		self.assertEqual(migration.CONVICTION_TERMS, CONVICTION_TERMS)


class RoutedToReview(unittest.IsolatedAsyncioTestCase) :
	async def test_redact_term_is_a_review_hit(self) :
		self.assertEqual(TermsChecker("redact", "groomed a member", terms=TERMS).result, "review")
		self.assertEqual(TermsChecker("redact", "spammed the server", terms=TERMS).result, "")

	async def test_a_new_ban_with_conviction_language_is_held_for_review(self) :
		terms = {"redact" : TERMS}
		checker = BanChecker(None, SimpleNamespace(reason="Convicted of fraud, scammed members", user=None))
		await checker.check_flagged_terms(checker.ban.reason, terms=terms)
		self.assertEqual(checker.status, BanCheckerStatus.REVIEW)

	async def test_a_block_term_still_outranks_it(self) :
		terms = {"redact" : TERMS, "block" : [SimpleNamespace(term="doxxed", regex=False)]}
		checker = BanChecker(None, SimpleNamespace(reason="convicted, and doxxed a member", user=None))
		await checker.check_flagged_terms(checker.ban.reason, terms=terms)
		self.assertEqual(checker.status, BanCheckerStatus.HIDE)


class FindRedactable(unittest.IsolatedAsyncioTestCase) :
	async def test_only_matching_reasons_are_returned(self) :
		rows = [(1, "groomed a member"), (2, "raided the server"), (3, None), (4, REDACTED_REASON), (5, "torpedo")]
		self.assertEqual(await redaction.find_redactable(rows, TERMS), [1])

	async def test_no_terms_means_nothing_is_redacted(self) :
		self.assertEqual(await redaction.find_redactable([(1, "groomed a member")], []), [])


class RedactStoredReasons(unittest.IsolatedAsyncioTestCase) :
	guild_id = 395614061393477632

	def setUp(self) :
		create_bot_database()
		ServerTransactions().add(self.guild_id, "owner", "server_name", 100, "invite")
		self.bans = BanTransactions()
		self.bans.add(1, self.guild_id, "Groomed a member in DMs", "staff", status=APPROVED, approved_by="t")
		self.bans.add(2, self.guild_id, "Torpedo spam in every channel", "staff", status=APPROVED, approved_by="t")

	def tearDown(self) :
		drop_bot_database()

	def _reason(self, uid) :
		return self.bans.get(uid + self.guild_id, override=True).reason

	async def test_matching_reasons_are_rewritten_and_others_kept(self) :
		for pattern in CONVICTION_TERMS :
			FlaggedTermsTransactions().add(pattern, "redact", regex=True)
		self.assertEqual(await redaction.redact_stored_reasons(), 1)
		self.assertEqual(self._reason(1), REDACTED_REASON)
		self.assertEqual(self._reason(2), "Torpedo spam in every channel")
		self.assertEqual(self.bans.get(1 + self.guild_id, override=True).edited_by, "System")

	async def test_without_redact_terms_nothing_changes(self) :
		with self.assertLogs(level=logging.WARNING) :
			self.assertEqual(await redaction.redact_stored_reasons(), 0)
		self.assertEqual(self._reason(1), "Groomed a member in DMs")

	def test_get_reasons_returns_id_and_reason(self) :
		self.assertIn((1 + self.guild_id, "Groomed a member in DMs"), self.bans.get_reasons())


if __name__ == "__main__" :
	unittest.main()
