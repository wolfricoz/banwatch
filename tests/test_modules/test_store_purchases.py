"""Premium bought in the bot's Discord store (classes/dashboard/StorePurchases.py and listeners/StorePurchases.py).

Discord and the dashboard are both faked, so these tests need no database.
"""
import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import tasks

from api import premium as premium_api
from classes.access import AccessControl
from classes.dashboard import StorePurchases
from listeners.StorePurchases import StorePurchaseListener

ENV = {"DASHBOARD_URL" : "https://dash.example/", "DASHBOARD_KEY" : "key"}


def sku(sku_id=1, kind=discord.SKUType.subscription, guild=True, available=True) :
	return SimpleNamespace(id=sku_id, type=kind, flags=SimpleNamespace(guild_subscription=guild, available=available))


def entitlement(number, guild_id=10, user_id=20, ends_at=None, deleted=False) :
	return SimpleNamespace(id=number, guild_id=guild_id, user_id=user_id, ends_at=ends_at, deleted=deleted,
	                       is_expired=lambda : ends_at is not None and ends_at <= datetime.now(tz=UTC))


def http_error(kind=discord.HTTPException, status=500) :
	return kind(MagicMock(status=status, reason="x"), "x")


class StoreTest(unittest.IsolatedAsyncioTestCase) :

	def setUp(self) :
		StorePurchases._for_sale = None
		self.addCleanup(setattr, StorePurchases, "_for_sale", None)
		self.purchases = []
		self.bot = MagicMock(application_id=99)
		self.bot.fetch_skus = AsyncMock(return_value=[sku()])
		self.bot.fetch_user = AsyncMock()
		self.bot.entitlements = MagicMock(side_effect=self._entitlements)
		self.send = AsyncMock(return_value={"paid_twice" : []})
		patcher = patch.object(StorePurchases, "_send", self.send)
		patcher.start()
		self.addCleanup(patcher.stop)

	async def _entitlements(self, **_) :
		for purchase in self.purchases :
			if isinstance(purchase, Exception) :
				raise purchase
			yield purchase

	def sent(self) -> list[dict] :
		return self.send.await_args.args[0]["purchases"]


class TestReport(StoreTest) :

	async def test_every_running_server_purchase_is_sent(self) :
		ends = datetime.now(tz=UTC) + timedelta(days=3)
		self.purchases = [entitlement(1), entitlement(2, guild_id=11, user_id=None, ends_at=ends)]
		self.assertTrue(await StorePurchases.report(self.bot))
		self.send.assert_awaited_once_with({
			"bot" : "banwatch", "application_id" : "99", "purchases" : [
				{"id" : "1", "guild_id" : "10", "user_id" : "20", "ends_at" : None},
				{"id" : "2", "guild_id" : "11", "user_id" : None, "ends_at" : ends.isoformat()},
			]})

	async def test_purchases_that_give_no_server_premium_are_left_out(self) :
		self.purchases = [entitlement(1, guild_id=None), entitlement(2, deleted=True),
		                  entitlement(3, ends_at=datetime.now(tz=UTC) - timedelta(minutes=1))]
		self.assertTrue(await StorePurchases.report(self.bot))
		self.assertEqual(self.sent(), [])

	async def test_reading_starts_at_the_oldest_purchase(self) :
		await StorePurchases.report(self.bot)
		asked = self.bot.entitlements.call_args.kwargs
		self.assertEqual((asked["after"].id, asked["limit"], asked["exclude_ended"]), (0, None, True))

	async def test_nothing_is_sent_when_discord_can_not_be_read(self) :
		"""An empty or half list would end the premium of everyone who paid."""
		self.purchases = [entitlement(1), http_error()]
		self.assertFalse(await StorePurchases.report(self.bot))
		self.bot.fetch_skus.side_effect = http_error()
		self.assertFalse(await StorePurchases.report(self.bot))
		self.send.assert_not_awaited()

	async def test_nothing_is_sent_without_a_subscription_for_servers(self) :
		self.bot.fetch_skus.return_value = [sku(guild=False), sku(2, kind=discord.SKUType.subscription_group)]
		self.assertFalse(await StorePurchases.report(self.bot))
		self.send.assert_not_awaited()

	async def test_a_refusing_dashboard_is_reported_as_failed(self) :
		self.send.return_value = None
		self.assertFalse(await StorePurchases.report(self.bot))

	async def test_someone_who_paid_twice_is_told_in_an_embed(self) :
		self.send.return_value = {"paid_twice" : [{"id" : "1", "server_id" : "10", "server_name" : "Rose Garden", "user_id" : "20"}]}
		await StorePurchases.report(self.bot)
		self.bot.fetch_user.assert_awaited_once_with(20)
		embed = self.bot.fetch_user.return_value.send.await_args.kwargs["embed"]
		self.assertIn("Rose Garden", embed.description)

	async def test_closed_dms_do_not_fail_the_report(self) :
		self.send.return_value = {"paid_twice" : [{"id" : "1", "user_id" : "20"}, {"id" : "2", "user_id" : None}]}
		self.bot.fetch_user.return_value.send.side_effect = http_error(discord.Forbidden, 403)
		self.assertTrue(await StorePurchases.report(self.bot))


class TestSend(unittest.IsolatedAsyncioTestCase) :

	async def post(self, **response) :
		reply = MagicMock(**response)
		reply.json = AsyncMock(return_value={"paid_twice" : []})
		session = MagicMock()
		session.post.return_value.__aenter__ = AsyncMock(return_value=reply)
		session.post.return_value.__aexit__ = AsyncMock(return_value=False)
		client = MagicMock()
		client.__aenter__ = AsyncMock(return_value=session)
		client.__aexit__ = AsyncMock(return_value=False)
		with patch.object(StorePurchases.aiohttp, "ClientSession", return_value=client), patch.dict("os.environ", ENV) :
			return session, await StorePurchases._send({"purchases" : []})

	async def test_the_list_goes_to_the_dashboard_with_the_bots_key(self) :
		session, answer = await self.post(status=200)
		self.assertEqual(answer, {"paid_twice" : []})
		self.assertEqual(session.post.call_args.args[0], "https://dash.example/api/premium/discord")
		self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"], "Bearer key")

	async def test_a_refusal_gives_nothing(self) :
		self.assertIsNone((await self.post(status=403))[1])

	async def test_an_unreachable_dashboard_gives_nothing(self) :
		with patch.object(StorePurchases.aiohttp, "ClientSession", side_effect=asyncio.TimeoutError), patch.dict("os.environ", ENV) :
			self.assertIsNone(await StorePurchases._send({}))

	async def test_nothing_is_sent_without_a_dashboard(self) :
		with patch.object(StorePurchases.aiohttp, "ClientSession") as client, patch.dict("os.environ", {"DASHBOARD_URL" : ""}) :
			self.assertIsNone(await StorePurchases._send({}))
		client.assert_not_called()


class TestButtons(StoreTest) :

	async def test_the_buy_button_is_only_there_when_something_is_for_sale(self) :
		with patch.dict("os.environ", ENV) :
			await StorePurchases.report(self.bot)
			styles = [button.style for button in StorePurchases.premium_buttons().children]
			self.assertEqual(styles, [discord.ButtonStyle.premium, discord.ButtonStyle.link])
			self.bot.fetch_skus.return_value = [sku(available=False)]
			await StorePurchases.report(self.bot)
			styles = [button.style for button in StorePurchases.premium_buttons().children]
			self.assertEqual(styles, [discord.ButtonStyle.link])

	async def test_a_premium_command_shows_how_to_get_premium(self) :
		interaction = MagicMock()
		interaction.response.send_message = AsyncMock()

		@discord.app_commands.command(name="x", description="x")
		@AccessControl().check_premium()
		async def command(interaction: discord.Interaction) :
			"""Never run."""

		with patch.dict("os.environ", ENV), patch.object(AccessControl, "is_premium", return_value=False) :
			self.assertFalse(await command.checks[0](interaction))
		reply = interaction.response.send_message.await_args.kwargs
		self.assertEqual(reply["embed"].title, "Premium only")
		self.assertTrue(reply["ephemeral"])
		self.assertEqual(len(reply["view"].children), 1)


class TestListener(unittest.IsolatedAsyncioTestCase) :

	async def test_every_purchase_event_sends_the_list(self) :
		events = {name for name, method in StorePurchaseListener.__cog_listeners__}
		self.assertEqual(events, {"on_entitlement_create", "on_entitlement_update", "on_entitlement_delete"})
		with patch.object(StorePurchases, "report", AsyncMock()) as report, \
				patch.object(tasks.Loop, "start") :
			cog = StorePurchaseListener(MagicMock())
			await cog.on_entitlement(MagicMock())
		report.assert_awaited_once_with(cog.bot)


class TestPush(unittest.TestCase) :

	def test_pushed_premium_counts_at_once(self) :
		"""It used to wait for the next reload of the premium list."""
		data = [premium_api.ServerUpdate(serverId=1, premium=datetime.now(tz=UTC))]
		calls = MagicMock()
		with patch.object(premium_api.Auth, "verify", AsyncMock(return_value=True)), \
				patch.object(premium_api.ServerTransactions, "update", calls.update), \
				patch.object(premium_api, "AccessControl") as access :
			access.return_value.reload_premium = calls.reload
			asyncio.run(premium_api.update_premium(MagicMock(), data))
		self.assertEqual([call[0] for call in calls.mock_calls], ["update", "reload"])


if __name__ == "__main__" :
	unittest.main()
