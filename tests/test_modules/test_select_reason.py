"""Tests for the reason catalogue (view/multiselect/selectreason.py).

A server's own reasons (the ⚙️ entries, from ban_reasons) are listed only in that server and only while active.
The catalogue used to load every server's reasons, inactive ones included, for everyone.
"""
import unittest

from database.current import create_bot_database, drop_bot_database
from database.transactions.BanReasonTransactions import BanReasonsTransactions
from database.transactions.ServerTransactions import ServerTransactions
from view.multiselect.selectreason import SelectReason

SERVER_A = 395614061393477632
SERVER_B = 395614061393477633


class ServerScopedReasons(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		create_bot_database()
		for server in (SERVER_A, SERVER_B) :
			ServerTransactions().add(server, "owner", f"server {server}", 100, "invite")
		BanReasonsTransactions().add(SERVER_A, "A active", "a", "Server A's own reason")
		BanReasonsTransactions().add(SERVER_A, "A retired", "a", "Server A's retired reason", active=False)
		BanReasonsTransactions().add(SERVER_B, "B active", "b", "Server B's own reason")

	def tearDown(self) :
		drop_bot_database()

	@staticmethod
	def _server_reasons(view) :
		return sorted(reason["reason"] for reason in view.custom_reasons)

	async def test_only_the_servers_own_active_reasons_are_listed(self) :
		self.assertEqual(self._server_reasons(SelectReason(guild_id=SERVER_A)), ["A active"])
		self.assertEqual(self._server_reasons(SelectReason(guild_id=SERVER_B)), ["B active"])

	async def test_without_a_server_only_built_in_reasons_are_listed(self) :
		view = SelectReason()
		self.assertEqual(view.custom_reasons, [])
		self.assertTrue(view.all_reasons, "the built-in catalogue is still there")


if __name__ == "__main__" :
	unittest.main()
