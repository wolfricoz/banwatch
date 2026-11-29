"""Tests for classes/sentry_privacy.py: ban reasons, usernames and IPs must not reach Sentry (DPIA risk 5.8).

The unit tests cover the scrubbers on hand-built payloads. The end-to-end tests run the real sentry-sdk 3.x
client with the same options as main.py and a transport that keeps envelopes in memory, so they also catch
an SDK upgrade that renames or ignores an option.
"""
import json
import logging
import unittest
from collections import namedtuple

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport

from classes.sentry_privacy import (DATA_COLLECTION, FILTERED, redact_arguments, scrub_breadcrumb, scrub_event,
                                    scrub_text)

# Built at runtime so the phrase never appears in this file: sentry-sdk sends source context lines, and a
# literal here would show up in the payload and fail the end-to-end assertions for the wrong reason.
SECRET = "-".join(["x7q", "allegation", "k2"])
REASON = f"{SECRET} in voice chat"
# discord.BanEntry is a namedtuple, so its repr in a frame variable carries the reason.
BanEntry = namedtuple("BanEntry", ["reason", "user"])


class ScrubText(unittest.TestCase) :
	def test_everything_after_a_reason_marker_is_filtered(self) :
		for text in (f"Adding ban 1 in 2 with reason {REASON} by owner",
		             f"Evaluating ban with reason: {REASON}, current status: prompt",
		             f"BanEntry(reason='{REASON}', user=<User id=1>)",
		             f"broadcast with ban reason: \n{REASON}") :
			with self.subTest(text=text) :
				scrubbed = scrub_text(text)
				self.assertNotIn(SECRET, scrubbed)
				self.assertIn(FILTERED, scrubbed)

	def test_text_without_a_reason_is_untouched(self) :
		self.assertEqual(scrub_text("Could not reach guild 123: Forbidden"), "Could not reach guild 123: Forbidden")
		# "reasonable" is not the word "reason"
		self.assertEqual(scrub_text("a reasonable timeout"), "a reasonable timeout")

	def test_non_strings_pass_through(self) :
		self.assertEqual(scrub_text(42), 42)
		self.assertIsNone(scrub_text(None))


class ScrubEvent(unittest.TestCase) :
	def test_messages_exceptions_frames_breadcrumbs_and_contexts_are_scrubbed(self) :
		event = {
			"message"    : f"failed with reason: {REASON}",
			"logentry"   : {"message": f"ban reason: {REASON}", "formatted": f"ban reason: {REASON}",
			                "params": [f"reason={REASON}"]},
			"exception"  : {"values": [{
				"value"     : f"Invalid ban, reason: {REASON}",
				"stacktrace": {"frames": [{"vars": {"entry": repr(BanEntry(REASON, "<User id=1>")),
				                                    "nested": {"items": [f"reason: {REASON}"]}}}]},
			}]},
			"threads"    : {"values": [{"stacktrace": {"frames": [{"vars": {"x": f"reason={REASON}"}}]}}]},
			"breadcrumbs": {"values": [{"message": f"Adding ban 1 in 2 with reason {REASON} by owner"}]},
			"contexts"   : {"command": {"arguments": f"user: 1, reason: {REASON}"}},
			"extra"      : {"note": f"reason: {REASON}"},
		}
		self.assertNotIn(SECRET, json.dumps(scrub_event(event, {})))

	def test_an_event_without_those_parts_is_returned_as_is(self) :
		event = {"level": "error", "platform": "python"}
		self.assertEqual(scrub_event(dict(event), {}), event)

	def test_breadcrumb_data_is_scrubbed(self) :
		crumb = scrub_breadcrumb({"message": "ok", "data": {"arguments": f"reason: {REASON}"}}, {})
		self.assertNotIn(SECRET, json.dumps(crumb))


class RedactArguments(unittest.TestCase) :
	def test_free_text_options_are_filtered_and_ids_kept(self) :
		options = [{"name": "user", "value": "123"}, {"name": "reason", "value": REASON},
		           {"name": "text", "value": "evidence text"}]
		self.assertEqual(redact_arguments(options), f"user: 123, reason: {FILTERED}, text: {FILTERED}")

	def test_missing_options(self) :
		self.assertEqual(redact_arguments(None), "No data")
		self.assertEqual(redact_arguments([]), "")


class MemoryTransport(Transport) :
	def __init__(self, options=None) :
		super().__init__(options)
		self.envelopes = []

	def capture_envelope(self, envelope) :
		self.envelopes.append(envelope.serialize().decode("utf-8", errors="replace"))

	def flush(self, timeout=None, callback=None) :
		return None


class EndToEnd(unittest.TestCase) :
	"""Same options as main.py, through the real client."""

	def setUp(self) :
		self.transport = MemoryTransport()
		sentry_sdk.init(
			dsn="https://public@o0.ingest.de.sentry.io/0",
			transport=self.transport,
			data_collection=DATA_COLLECTION,
			before_send=scrub_event,
			before_breadcrumb=scrub_breadcrumb,
			default_integrations=False,
			integrations=[LoggingIntegration(breadcrumb_level=logging.WARNING, level=None, event_level=logging.ERROR)],
		)
		self.logger = logging.getLogger("sentry_privacy_test")

	def tearDown(self) :
		sentry_sdk.get_client().close()
		sentry_sdk.init()

	def _payload(self) -> str :
		sentry_sdk.flush()
		return "\n".join(self.transport.envelopes)

	def _raise_with_reason_in_locals(self) :
		ban_id = 987654321
		ban_reason = REASON
		entry = BanEntry(REASON, "<User id=1>")   # serialised as a list, so only the allowlist catches it
		raise ValueError(f"could not broadcast {entry!r}")

	def test_no_reason_in_an_error_event(self) :
		self.logger.info(f"Adding ban 1 in 2 with reason {REASON} by owner")   # INFO: no breadcrumb at all
		self.logger.warning(f"Retrying ban 1, reason: {REASON}")              # WARNING: scrubbed breadcrumb
		try :
			self._raise_with_reason_in_locals()
		except ValueError as error :
			with sentry_sdk.new_scope() as scope :
				scope.set_user({"id": 1})
				sentry_sdk.capture_exception(error)

		payload = self._payload()
		self.assertIn("ValueError", payload, "the event itself must still arrive")
		self.assertNotIn(SECRET, payload)
		# Matched as a breadcrumb "message" field: the plain text also appears in this file's source context.
		self.assertNotIn('"message":"Adding ban 1 in 2', payload, "INFO lines must not become breadcrumbs")
		self.assertIn('"message":"Retrying ban 1', payload, "WARNING lines still become breadcrumbs")
		self.assertIn("987654321", payload, "allowlisted variables such as ban_id keep their value")

	def test_error_log_record_is_scrubbed(self) :
		self.logger.error(f"Failed to broadcast ban 1 with reason: {REASON}")
		payload = self._payload()
		self.assertIn("Failed to broadcast ban 1", payload)
		self.assertNotIn(SECRET, payload)

	def test_options_main_py_uses_are_accepted(self) :
		# sentry-sdk 3 raises TypeError on removed options such as send_default_pii; this is the guard
		# against main.py drifting back to 2.x options.
		with self.assertRaises(TypeError) :
			sentry_sdk.init(send_default_pii=True)
		sentry_sdk.init(data_collection=DATA_COLLECTION, before_send=scrub_event, before_breadcrumb=scrub_breadcrumb,
		                profile_session_sample_rate=0.0, profile_lifecycle="trace")


if __name__ == "__main__" :
	unittest.main()
