"""Tests for bans.cross_ban_id: a cross-ban remembers the ban it was made from.

The id is read from the reason BanWatch gives a cross-ban, and only kept when it is a ban of the same user in another
server BanWatch knows. It is filled on every path that records a ban, also where the reason itself is replaced.
"""
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from classes.ban.BanChecker import BanChecker
from classes.bans import Bans
from database.current import create_bot_database, drop_bot_database
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions
from listeners.on_member_ban import BanEvents
from resources.bans.ban_status import APPROVED, HIDDEN

SOURCE = 400000000000000001
TARGET = 400000000000000002
UNKNOWN = 400000000000000003
USER = 200000000000000002
SOURCE_BAN = USER + SOURCE
TARGET_BAN = USER + TARGET
REASON = f"Cross-ban from Origin with ban id: {SOURCE_BAN}"


class CrossBanCase(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		create_bot_database()
		self.addCleanup(drop_bot_database)
		ServerTransactions().add(SOURCE, "owner", "Origin", 100, "invite")
		ServerTransactions().add(TARGET, "owner", "Target", 100, "invite")

	def stored(self) :
		return BanTransactions().get(TARGET_BAN, override=True)


class ReadFromReason(CrossBanCase) :
	def read(self, reason) :
		return BanChecker.cross_ban_id(reason, USER, TARGET)

	def test_reasons_banwatch_writes(self) :
		for reason in (REASON, f"{REASON} with reason: raiding", f"[silent]{REASON}",
		               f"[Migrated from Third (5)] {REASON}") :
			with self.subTest(reason=reason) :
				self.assertEqual(self.read(reason), SOURCE_BAN)

	def test_a_number_in_a_server_name_or_reason_is_not_the_id(self) :
		self.assertEqual(self.read(f"Cross-ban from with ban id: 5 with ban id: {SOURCE_BAN} with reason: with ban id: 6"),
		                 SOURCE_BAN)

	def test_nothing_to_go_on(self) :
		for reason in (None, "", "Spammed invites", "Cross-ban from Origin: raiding",
		               f"Copied, with ban id: {SOURCE_BAN}",                     # not a cross-ban
		               f"Cross-ban from Origin with ban id: {TARGET_BAN}",       # this very ban
		               f"Cross-ban from Origin with ban id: {USER + UNKNOWN}",   # a server BanWatch doesn't know
		               f"Cross-ban from Origin with ban id: {SOURCE_BAN + 1}",   # another user's ban
		               "Cross-ban from Origin with ban id: 5",
		               "Cross-ban from Origin with ban id: 9999999999999999999",  # over the column's limit
		               f"Cross-ban from Origin with ban id: {SOURCE_BAN}00000") :
			with self.subTest(reason=reason) :
				self.assertIsNone(self.read(reason))


class Recorded(CrossBanCase) :
	async def test_buttons_record_the_original(self) :
		# ban_member() of discord_py_utilities, used by every Cross-ban button.
		await Bans().add_ban(USER, TARGET, REASON, "mod")
		self.assertEqual(self.stored().cross_ban_id, SOURCE_BAN)

	async def test_ordinary_ban_has_none(self) :
		await Bans().add_ban(USER, TARGET, "Spammed invites", "mod")
		self.assertIsNone(self.stored().cross_ban_id)

	async def test_live_event_keeps_it_though_the_reason_is_replaced(self) :
		await self.event()
		self.assertEqual(self.stored().reason, "Ban hidden: Cross ban")
		self.assertEqual((self.stored().status, self.stored().cross_ban_id), (HIDDEN, SOURCE_BAN))

	async def test_live_event_replaces_the_record_the_button_made(self) :
		await Bans().add_ban(USER, TARGET, REASON, "mod")
		await self.event()
		self.assertEqual(self.stored().cross_ban_id, SOURCE_BAN)

	async def test_hidden_server(self) :
		ServerTransactions().update(TARGET, hidden=True)
		await self.event()
		self.assertEqual(self.stored().cross_ban_id, SOURCE_BAN)

	async def test_premium_cross_ban_reason_is_recognised(self) :
		# The original has no record yet when this runs: only its server is known.
		target = MagicMock(id=TARGET, ban=AsyncMock())
		cog = BanEvents(MagicMock(get_guild=MagicMock(return_value=target)))
		source = MagicMock(id=SOURCE)
		source.name = "Origin"
		await cog.cross_ban(SimpleNamespace(id=TARGET, name="Target"), source, SimpleNamespace(id=USER))
		reason = target.ban.await_args.kwargs["reason"]
		self.assertEqual(BanChecker.cross_ban_id(reason, USER, TARGET), SOURCE_BAN)

	async def event(self) :
		user = MagicMock(id=USER, bot=False)
		guild = MagicMock(id=TARGET, text_channels=[])
		guild.owner.name = "owner"
		guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(user=user, reason=REASON))
		await BanEvents(MagicMock()).on_member_ban(guild, user)


class ReAdded(CrossBanCase) :
	def add(self, status, cross_ban_id=None) :
		BanTransactions().add(USER, TARGET, "reason", "mod", status=status, approved_by="t", cross_ban_id=cross_ban_id)
		return self.stored().cross_ban_id

	def test_filled_and_kept(self) :
		for status in (APPROVED, HIDDEN) :
			with self.subTest(status=status) :
				BanTransactions().delete_permanent(TARGET_BAN, reason="test")
				self.assertIsNone(self.add(status))
				self.assertEqual(self.add(status, SOURCE_BAN), SOURCE_BAN)
				self.assertEqual(self.add(status), SOURCE_BAN)

	def test_survives_deleting_the_original(self) :
		BanTransactions().add(USER, SOURCE, "reason", "mod")
		self.add(HIDDEN, SOURCE_BAN)
		BanTransactions().delete_permanent(SOURCE_BAN, reason="test")
		self.assertEqual(self.stored().cross_ban_id, SOURCE_BAN)


if __name__ == "__main__" :
	unittest.main()
