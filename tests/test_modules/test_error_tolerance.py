"""Regression tests for errors reported to Sentry where a harmless Discord condition raised.

- BANWATCH-JE: the onboarding setup buttons clicked in the owner's DM (no guild).
- BANWATCH-47: a presence update sent while the gateway socket was closing.
- BANWATCH-29: evidence that was already deleted before the bot cleaned it up.
"""
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

from classes.evidence import EvidenceController
from modules.QueueTask import QueueTask
from view.v2.OnboardingLayout import OnboardingLayout


class OnboardingSetupGuard(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		patcher = patch("view.v2.OnboardingLayout.send_response", new=AsyncMock())
		self.send_response = patcher.start()
		self.addCleanup(patcher.stop)

	# ============================================================
	async def test_dm_click_is_refused_without_touching_guild_permissions(self) :
		interaction = MagicMock()
		interaction.guild = None
		interaction.user = MagicMock(spec=["id", "name"])  # a discord.User has no guild_permissions
		self.assertFalse(await OnboardingLayout.can_run_setup(interaction))
		self.assertIn("/config setup", self.send_response.call_args.args[1])

	# ============================================================
	async def test_member_without_manage_guild_is_refused(self) :
		interaction = MagicMock()
		interaction.user.guild_permissions.manage_guild = False
		self.assertFalse(await OnboardingLayout.can_run_setup(interaction))
		self.assertIn("Manage Server", self.send_response.call_args.args[1])

	# ============================================================
	async def test_member_with_manage_guild_may_run_setup(self) :
		interaction = MagicMock()
		interaction.user.guild_permissions.manage_guild = True
		self.assertTrue(await OnboardingLayout.can_run_setup(interaction))
		self.send_response.assert_not_called()


class PresenceDuringReconnect(unittest.IsolatedAsyncioTestCase) :
	def setUp(self) :
		logging.disable(logging.CRITICAL)
		self.addCleanup(logging.disable, logging.NOTSET)
		patcher = patch("modules.QueueTask.Queue")
		patcher.start().return_value.empty.return_value = True
		self.addCleanup(patcher.stop)
		self.cog = QueueTask.__new__(QueueTask)
		# The queue just drained, so the presence still shows its status and has to be reset.
		self.cog.status_changed = True
		self.cog.bot = MagicMock()
		self.cog.bot.wait_until_ready = AsyncMock()

	# ============================================================
	async def test_closing_transport_is_skipped_and_retried(self) :
		self.cog.bot.change_presence = AsyncMock(side_effect=aiohttp.ClientConnectionResetError("Cannot write to closing transport"))
		await self.cog.display_status.coro(self.cog)
		self.assertTrue(self.cog.status_changed)  # still set, so the next tick tries again

		self.cog.bot.change_presence = AsyncMock()
		await self.cog.display_status.coro(self.cog)
		self.cog.bot.change_presence.assert_awaited_once()
		self.assertEqual(self.cog.bot.change_presence.call_args.kwargs["activity"].name, "Keeping the community safe!")
		self.assertFalse(self.cog.status_changed)


class EvidenceCleanup(unittest.IsolatedAsyncioTestCase) :
	async def test_already_deleted_evidence_still_returns_the_proof(self) :
		evidence = MagicMock()
		evidence.attachments = []
		evidence.message_snapshots = []
		evidence.content = "screenshot"
		evidence.delete = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Message"))
		stored = MagicMock()
		stored.attachments = []
		with patch("classes.evidence.send_message", new=AsyncMock(return_value=stored)), \
				patch("classes.evidence.ProofTransactions") as proofs, \
				patch("classes.evidence.os") :
			attachments, result = await EvidenceController.create_evidence_entry(1, evidence, MagicMock(), 2)
		self.assertIs(result, proofs.return_value.add.return_value)
		evidence.delete.assert_awaited_once()


if __name__ == "__main__" :
	unittest.main()
