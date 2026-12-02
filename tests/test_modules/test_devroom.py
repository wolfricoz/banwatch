"""DEV channel notices must not crash the event that sends them, and notices with personal
data go to the staff-only AUDIT channel, never the public DEV (#status) channel."""
import unittest
from unittest import mock

import discord

from classes.devroom import get_audit_channel, get_dev_channel, notify_audit, notify_dev


def make_bot(cached=None, fetched=None, fetch_error=None, audit=456) :
	bot = mock.MagicMock(DEV=123, AUDIT=audit)
	bot.get_channel.return_value = cached
	bot.fetch_channel = mock.AsyncMock(return_value=fetched, side_effect=fetch_error)
	return bot


def channel() :
	return mock.MagicMock(send=mock.AsyncMock())


class TestDevRoom(unittest.IsolatedAsyncioTestCase) :

	async def test_cached_channel_is_used(self) :
		cached = channel()
		bot = make_bot(cached=cached)
		self.assertIs(await get_dev_channel(bot), cached)
		bot.fetch_channel.assert_not_awaited()

	async def test_uncached_channel_is_fetched(self) :
		fetched = channel()
		bot = make_bot(fetched=fetched)
		await notify_dev(bot, "Left `x(1)`")
		bot.fetch_channel.assert_awaited_once_with(123)
		fetched.send.assert_awaited_once_with("Left `x(1)`")

	async def test_unreachable_channel_does_not_raise(self) :
		bot = make_bot(fetch_error=discord.NotFound(mock.MagicMock(status=404), "Unknown Channel"))
		with mock.patch("classes.devroom.logging") :
			self.assertIsNone(await get_dev_channel(bot))
			self.assertIsNone(await notify_dev(bot, "Left `x(1)`"))

	async def test_failed_send_does_not_raise(self) :
		cached = channel()
		cached.send.side_effect = discord.Forbidden(mock.MagicMock(status=403), "Missing Access")
		with mock.patch("classes.devroom.logging") :
			self.assertIsNone(await notify_dev(make_bot(cached=cached), "Left `x(1)`"))


class TestAuditRoom(unittest.IsolatedAsyncioTestCase) :

	async def test_audit_notice_goes_to_the_audit_channel(self) :
		cached = channel()
		bot = make_bot(cached=cached)
		await notify_audit(bot, "123's dob added in Server by mod")
		bot.get_channel.assert_called_once_with(456)
		cached.send.assert_awaited_once_with("123's dob added in Server by mod")

	async def test_unset_audit_channel_never_falls_back_to_dev(self) :
		cached = channel()
		bot = make_bot(cached=cached, audit=0)
		with mock.patch("classes.devroom.logging") :
			self.assertIsNone(await get_audit_channel(bot))
			await notify_audit(bot, "123 has been ID verified")
		bot.get_channel.assert_not_called()
		bot.fetch_channel.assert_not_awaited()
		cached.send.assert_not_awaited()

	async def test_audit_notice_can_carry_a_file(self) :
		cached = channel()
		attachment = mock.MagicMock()
		await notify_audit(make_bot(cached=cached), "error header", file=attachment)
		cached.send.assert_awaited_once_with("error header", file=attachment)


class TestBlacklistNotice(unittest.IsolatedAsyncioTestCase) :

	async def test_blacklist_leave_is_posted_to_audit(self) :
		from classes import blacklist
		guild = mock.MagicMock(id=1, leave=mock.AsyncMock())
		bot = mock.MagicMock()
		with mock.patch.object(blacklist.Configer, "is_blacklisted", mock.AsyncMock(return_value=True)), 				mock.patch.object(blacklist, "queue") as queue, 				mock.patch.object(blacklist, "notify_audit", mock.MagicMock(return_value="sent")) as audit :
			self.assertTrue(await blacklist.blacklist_check(guild, bot))
		audit.assert_called_once()
		self.assertIs(audit.call_args.args[0], bot)
		queue.return_value.add.assert_called_once_with("sent")
		guild.leave.assert_awaited_once()
