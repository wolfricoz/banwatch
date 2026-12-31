"""Tests for what the API writes to the logs: no user IDs in uvicorn's access log, and no token, user ID or
bans in the lines of POST /bans/get/.

The access log tests go through uvicorn's own logging setup and formatter, so they also notice when an update
of uvicorn changes the shape of its log records.
"""
import asyncio
import io
import logging
import logging.config
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from uvicorn.config import LOGGING_CONFIG

from api.access_log import ACCESS_LOGGER, HideUserIds, hide_user_ids_in_access_log
from api.bans import BanRequest, bans_get

USER_ID = 188647277181665280


class AccessLog(unittest.TestCase) :
	"""The access line keeps everything except the user ID."""

	def setUp(self) :
		self.logger = logging.getLogger(ACCESS_LOGGER)
		names = ("uvicorn", "uvicorn.error", ACCESS_LOGGER)
		saved = [(logging.getLogger(name), dict(vars(logging.getLogger(name)))) for name in names]
		for logger, state in saved :
			logger.handlers, logger.filters = [], []
			self.addCleanup(vars(logger).update, state)

		# The same order as in production: uvicorn configures its loggers, then main.py attaches the filter.
		logging.config.dictConfig(LOGGING_CONFIG)
		hide_user_ids_in_access_log()
		self.output = io.StringIO()
		self.logger.handlers[0].setStream(self.output)

	def _log(self, path: str, method: str = "GET", status: int = 200) -> str :
		"""Logs a request the way uvicorn does and returns the written line."""
		self.logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", method, path, "1.1", status)
		return self.output.getvalue()

	def test_the_id_is_replaced_and_the_rest_of_the_line_stays(self) :
		line = self._log(f"/bans/count/{USER_ID}")
		self.assertNotIn(str(USER_ID), line)
		self.assertIn('127.0.0.1:5000 - "GET /bans/count/[user id] HTTP/1.1" 200', line)

	def test_the_query_string_stays(self) :
		self.assertIn('"GET /bans/count/[user id]?a=1 HTTP/1.1" 404', self._log(f"/bans/count/{USER_ID}?a=1", status=404))

	def test_other_spellings_of_the_address_hide_the_id_too(self) :
		for path in (f"/bans/count/{USER_ID}/", f"/bans/count//{USER_ID}", f"/bans/count/+{USER_ID}",
		             f"/bans/count/%20{USER_ID}") :
			with self.subTest(path=path) :
				self.assertNotIn(str(USER_ID), self._log(path))

	def test_other_addresses_are_unchanged(self) :
		for path in ("/bans/get/", "/config/refresh/123", "/status?x=1") :
			with self.subTest(path=path) :
				self.assertIn(f'"POST {path} HTTP/1.1" 200', self._log(path, method="POST"))

	def test_attaching_twice_adds_one_filter(self) :
		hide_user_ids_in_access_log()
		self.assertEqual(len(self.logger.filters), 1)

	def test_records_of_another_shape_pass_unchanged(self) :
		# gunicorn's own access log passes a dict; other records may have no arguments at all.
		for args in (None, (), ({"r" : "GET /status HTTP/1.1", "s" : "200"},), (1, None)) :
			with self.subTest(args=args) :
				record = logging.LogRecord("gunicorn.access", logging.INFO, "", 0, "line", args, None)
				before = record.args
				self.assertTrue(HideUserIds().filter(record))
				self.assertEqual(record.args, before)


class BansGetLog(unittest.TestCase) :
	"""POST /bans/get/ logs that it was called and how many bans it returned, nothing about the person."""

	TOKEN = "secret-token"
	REASON = "some ban reason"

	def _call(self, bans: list) :
		"""Runs the endpoint; returns its result (or the HTTPException) and the log records."""
		request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
		with patch("api.bans.Auth") as auth, patch("api.bans.BanTransactions") as transactions, \
				self.assertLogs(level="DEBUG") as logs :
			auth.return_value.verify = AsyncMock(return_value=True)
			transactions.return_value.get_all_user.return_value = bans
			try :
				result = asyncio.run(bans_get(BanRequest(id=USER_ID, token=self.TOKEN), request))
			except HTTPException as e :
				result = e
		return result, [record for record in logs.records if record.name == "root"]

	def _assert_nothing_personal(self, records: list) :
		self.assertEqual(len(records), 1)
		for text in (self.TOKEN, str(USER_ID), self.REASON) :
			self.assertNotIn(text, records[0].getMessage())
		# WARNING and up reaches Sentry (main.py's LoggingIntegration).
		self.assertLess(records[0].levelno, logging.WARNING)

	def test_no_bans_found(self) :
		result, records = self._call([])
		self.assertEqual(result.status_code, 404)
		self._assert_nothing_personal(records)

	def test_bans_returned(self) :
		result, records = self._call([SimpleNamespace(ban_id=987654321, message=self.REASON)])
		self.assertEqual(result, {987654321 : self.REASON})
		self._assert_nothing_personal(records)
		self.assertNotIn("987654321", records[0].getMessage())
		self.assertIn("returned 1", records[0].getMessage())


if __name__ == "__main__" :
	unittest.main()
