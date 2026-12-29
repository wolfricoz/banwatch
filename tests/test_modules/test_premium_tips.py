"""Tests for the premium messages: when each is sent, how often, and the switch that turns them off."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch


from classes import premium_tips
from classes.access import AccessControl
from classes.ban import server_group
from classes.configdata import ConfigData
from classes.dashboard import StorePurchases
from database.current import Servers
from database.transactions.ServerTransactions import ServerTransactions
from test_server_group import ALPHA, BETA, MAIN, USER, GroupCase, Server

NOW = datetime.now(tz=timezone.utc)


class TipCase(GroupCase) :
	def setUp(self) :
		super().setUp()
		for guild_id in (ALPHA, BETA) :
			ServerTransactions().add(guild_id, "owner", str(guild_id), 100, "invite")
		self.premium = set()
		self.bot.get_guild = lambda guild_id : next((g for g in self.bot.guilds if g.id == guild_id), None)
		for target, attribute, new in (
				(AccessControl, "is_premium", lambda _, guild_id : guild_id in self.premium),
				(AccessControl, "premium", property(lambda _ : list(self.premium))),
				(ConfigData, "get_channel", AsyncMock(return_value="mod channel")),
				(premium_tips, "send_message", AsyncMock())) :
			patcher = patch.object(target, attribute, new)
			mock = patcher.start()
			self.addCleanup(patcher.stop)
		self.sent = mock

	def text(self) :
		return self.sent.await_args.kwargs["embed"].description

	@staticmethod
	def joined(guild_id, days_ago) :
		with ServerTransactions().createsession() as session :
			session.get(Servers, guild_id).created_at = NOW - timedelta(days=days_ago)
			session.commit()


class AfterABan(TipCase) :
	async def test_an_owner_with_more_servers_is_told_once_a_month(self) :
		self.assertTrue(await premium_tips.cross_ban_tip(self.bot, self.main))
		self.assertIn("in 2 other servers", self.text())
		self.assertIn("premium_tips", self.text())
		# Once for all servers of the owner together.
		self.assertFalse(await premium_tips.cross_ban_tip(self.bot, self.main))
		self.assertFalse(await premium_tips.cross_ban_tip(self.bot, self.alpha))
		ConfigData().add_key(MAIN, premium_tips.TIP_AT, int((NOW - timedelta(days=31)).timestamp()), overwrite=True)
		self.assertTrue(await premium_tips.cross_ban_tip(self.bot, self.alpha))

	async def test_nothing_without_other_servers_with_premium_or_when_turned_off(self) :
		self.assertFalse(await premium_tips.cross_ban_tip(self.bot, self.other))
		self.premium = {MAIN}
		self.assertFalse(await premium_tips.cross_ban_tip(self.bot, self.main))
		ConfigData().add_key(ALPHA, premium_tips.TOGGLE, "DISABLED", overwrite=True)
		self.assertFalse(await premium_tips.cross_ban_tip(self.bot, self.alpha))
		self.sent.assert_not_awaited()

	async def test_unlimited_is_mentioned_from_the_fourth_server(self) :
		await premium_tips.cross_ban_tip(self.bot, self.main)
		self.assertNotIn("Unlimited", self.text())
		ConfigData().remove_key(MAIN, premium_tips.TIP_AT)
		self.bot.guilds.append(Server(5, "Fourth"))
		await premium_tips.cross_ban_tip(self.bot, self.main)
		self.assertIn("With 4 servers, look at **Premium Unlimited**", self.text())


class Daily(TipCase) :
	async def test_the_one_week_message_is_sent_once_and_only_to_new_servers(self) :
		self.joined(MAIN, 8)
		self.joined(ALPHA, 40)
		await premium_tips.send_due(self.bot)
		await premium_tips.send_due(self.bot)
		self.sent.assert_awaited_once()
		self.assertIn("**0** bans recorded", self.text())

	async def test_the_trial_message_counts_what_premium_did(self) :
		self.premium = {MAIN}
		premium_tips.store_trial(MAIN, (NOW + timedelta(days=2)).isoformat())
		await server_group.share_ban(self.bot, self.main, USER)
		premium_tips.count(MAIN, premium_tips.ACCOUNTS_REMOVED, 1)
		premium_tips.count(MAIN, premium_tips.ACCOUNTS_REMOVED, 31)
		await premium_tips.send_due(self.bot)
		await premium_tips.send_due(self.bot)
		self.sent.assert_awaited_once()
		self.assertIn("**2** bans made in your other servers", self.text())
		self.assertIn("**32** deleted accounts", self.text())

	async def test_no_trial_message_too_early_or_after_it_became_a_subscription(self) :
		self.premium = {MAIN}
		premium_tips.store_trial(MAIN, (NOW + timedelta(days=10)).isoformat())
		await premium_tips.send_due(self.bot)
		premium_tips.store_trial(MAIN, (NOW + timedelta(days=2)).isoformat())
		premium_tips.store_trial(MAIN, None)
		await premium_tips.send_due(self.bot)
		self.sent.assert_not_awaited()

	async def test_an_unused_trial_says_what_to_try(self) :
		self.premium = {MAIN}
		premium_tips.store_trial(MAIN, (NOW + timedelta(days=2)).isoformat())
		await premium_tips.send_due(self.bot)
		self.assertIn("/premium toggle_feature", self.text())


class Offer(TipCase) :
	async def test_the_reply_names_the_feature_the_trial_and_the_servers_own_page(self) :
		interaction = MagicMock()
		interaction.guild.id = MAIN
		interaction.command.qualified_name = "premium copy_bans"
		interaction.response.send_message = AsyncMock()
		with patch.dict("os.environ", {"DASHBOARD_URL" : "https://dashboard.test/"}) :
			await AccessControl().offer_premium(interaction)
		reply = interaction.response.send_message.await_args.kwargs
		self.assertIn("Copy bans", reply["embed"].description)
		self.assertIn("30-day free trial", reply["embed"].description)
		self.assertEqual(reply["view"].children[-1].url, f"https://dashboard.test/banwatch/{MAIN}/premium")

	def test_every_premium_command_has_a_text(self) :
		from modules.Premium import Premium
		from modules.Warnings import Warnings
		commands = [*Premium.__cog_app_commands__, *Warnings.__cog_app_commands__]
		names = {f"{'premium' if c in Premium.__cog_app_commands__ else 'warnings'} {c.name}" for c in commands
		         if any("check_premium" in check.__qualname__ for check in c.checks)}
		self.assertTrue(names)
		self.assertLessEqual(names, set(StorePurchases.FEATURES))
