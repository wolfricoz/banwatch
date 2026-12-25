"""Tests for classes/settings.py: an optional setting that is empty or wrong must not stop the bot from starting."""
import os
import unittest
from unittest.mock import patch

import sentry_sdk

from classes.settings import number, sentry_dsn

DSN = "https://key@example.com/1"


class TestNumber(unittest.TestCase) :

	def read(self, value: str | None, default: int | float) :
		with patch.dict(os.environ, {} if value is None else {"SOME_NUMBER" : value}) :
			return number("SOME_NUMBER", default)

	def test_reads_the_kind_of_number_the_default_is(self) :
		self.assertEqual(self.read("123456789012345678", 0), 123456789012345678)
		self.assertEqual(self.read(" 0.25 ", 0.0), 0.25)
		self.assertIsInstance(self.read("1", 0.0), float)

	def test_missing_or_empty_is_the_default(self) :
		with self.assertNoLogs() :
			for value in (None, "", "  ") :
				self.assertEqual(self.read(value, 5), 5)

	def test_wrong_is_the_default_with_a_warning(self) :
		with self.assertLogs(level="WARNING") as logs :
			self.assertEqual(self.read("typed-wrong", 5), 5)
		self.assertIn("SOME_NUMBER", logs.output[0])
		self.assertNotIn("typed-wrong", logs.output[0])


class TestSentryDsn(unittest.TestCase) :

	def test_a_good_one_is_used(self) :
		with patch.dict(os.environ, {"SENTRY_DSN" : DSN}) :
			self.assertEqual(sentry_dsn(), DSN)

	def test_empty_or_wrong_turns_sentry_off(self) :
		for value in ("", "typed-wrong", "https://<key>@<organisation>.ingest.sentry.io/<project>") :
			with self.subTest(value), patch.dict(os.environ, {"SENTRY_DSN" : value}) :
				self.assertEqual(sentry_dsn(), "")
				# init reads SENTRY_DSN itself when it gets None, so check the real thing.
				client = sentry_sdk.Client(dsn=sentry_dsn())
				self.assertFalse(client.dsn)
				client.close()

	def test_a_wrong_one_is_not_logged(self) :
		with patch.dict(os.environ, {"SENTRY_DSN" : "typed-wrong"}), self.assertLogs(level="WARNING") as logs :
			sentry_dsn()
		self.assertNotIn("typed-wrong", "".join(logs.output))


if __name__ == "__main__" :
	unittest.main()
