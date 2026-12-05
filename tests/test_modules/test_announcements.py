"""/dev announce skips servers that already got the same announcement today, so a stopped run can be restarted."""
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from classes import announcements

BOT = 1
BODY = "We updated the privacy policy."


def message(content, author=BOT) :
	return SimpleNamespace(content=content, author=SimpleNamespace(id=author))


class Channel :
	def __init__(self, messages=(), fail=False) :
		self.messages = list(messages)
		self.fail = fail
		self.after = None

	def history(self, after=None, limit=None) :
		self.after = after
		return self._iterate()

	async def _iterate(self) :
		if self.fail :
			raise PermissionError("missing Read Message History")
		for entry in self.messages :
			yield entry


class AlreadySent(unittest.IsolatedAsyncioTestCase) :
	since = datetime(2026, 12, 5, tzinfo=timezone.utc)

	async def test_todays_copy_counts_as_sent(self) :
		channel = Channel([message(f"{announcements.HEADER}\n{BODY}\n-# join us")])
		self.assertTrue(await announcements.already_sent(channel, BOT, BODY, self.since))
		self.assertEqual(channel.after, self.since)

	async def test_a_different_announcement_does_not(self) :
		channel = Channel([message(f"{announcements.HEADER}\nSomething else")])
		self.assertFalse(await announcements.already_sent(channel, BOT, BODY, self.since))

	async def test_someone_else_quoting_it_does_not(self) :
		channel = Channel([message(f"{announcements.HEADER}\n{BODY}", author=99)])
		self.assertFalse(await announcements.already_sent(channel, BOT, BODY, self.since))

	async def test_unreadable_or_missing_channels_are_sent_to(self) :
		self.assertFalse(await announcements.already_sent(Channel(fail=True), BOT, BODY, self.since))
		self.assertFalse(await announcements.already_sent(None, BOT, BODY, self.since))

	def test_the_day_starts_at_midnight_utc(self) :
		self.assertEqual(announcements.start_of_day(datetime(2026, 12, 5, 17, 41, tzinfo=timezone.utc)), self.since)


if __name__ == "__main__" :
	unittest.main()
