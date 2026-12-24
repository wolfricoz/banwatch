"""Tests for the task queue (classes/queue.py) and its watchdog (modules/QueueTask.py).

Both files are AgeVerifier's. These tests pin what Banwatch relies on: priority order, the queue is always handed
back (errors, cancellation, time-outs), a refused send on a server channel reaches the permission notice while a
failed DM does not, a task's arguments are only logged when it fails, and the watchdog frees a wedged queue and
restarts a stopped loop. The fastlane (01-8) starts urgent tasks beside the queue, at most three at once.
"""
import asyncio
import logging
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord_py_utilities.exceptions import NoChannelException

from classes import queue as queue_module
from classes.configdata import KeyNotFound
from classes.queue import FASTLANE_LIMIT, Queue, describe_task, queue
from modules.QueueTask import STUCK_AFTER, QueueTask


def run(coro) :
	return asyncio.run(coro)


class QueueTestCase(unittest.TestCase) :

	def setUp(self) :
		Queue().clear()

	def tearDown(self) :
		Queue().clear()


class TestOrder(QueueTestCase) :

	def test_high_then_normal_then_low(self) :
		done = []

		async def record(name) :
			done.append(name)

		for name, priority in (("low", 0), ("normal", 1), ("high", 2), ("unknown", 7)) :
			Queue().add(record(name), priority)
		Queue().add(record("default"))

		async def drain() :
			while not Queue().empty() :
				await Queue().start()

		with self.assertLogs(level=logging.INFO) :
			run(drain())
		self.assertEqual(done, ["high", "normal", "unknown", "default", "low"],
		                 "an unknown priority and no priority both count as normal")

	def test_old_lowercase_name_is_the_same_queue(self) :
		self.assertIs(queue, Queue)
		self.assertIs(queue(), Queue())

	def test_export_counts_tasks_by_name_and_priority(self) :
		async def send_message() :
			pass

		tasks = [send_message(), send_message(), send_message()]
		Queue().add(tasks[0], 2)
		Queue().add(tasks[1], 2)
		Queue().add(tasks[2], 0)
		self.assertEqual(Queue().export_queue(), {"send_message (high)" : 2, "send_message (low)" : 1})
		for task in tasks :
			task.close()


class TestHandBack(QueueTestCase) :

	def assert_released(self) :
		self.assertTrue(Queue().task_finished)
		self.assertIsNone(Queue().task_started_at)

	def test_error_is_logged_and_the_queue_released(self) :
		async def broken() :
			raise ValueError("boom")

		Queue().add(broken())
		with self.assertLogs(level=logging.ERROR) as logs :
			run(Queue().start())
		self.assertIn("boom", "\n".join(logs.output))
		self.assert_released()

	def test_cancellation_still_releases_the_queue(self) :
		# CancelledError is not an Exception; before AgeVerifier's fix it left task_finished False for good.
		async def cancelled() :
			raise asyncio.CancelledError()

		Queue().add(cancelled())
		with self.assertRaises(asyncio.CancelledError), self.assertLogs(level=logging.INFO) :
			run(Queue().start())
		self.assert_released()

	def test_slow_task_times_out(self) :
		async def slow() :
			await asyncio.sleep(5)

		Queue().add(slow())
		with patch.object(queue_module, "TASK_TIMEOUT", 0.05), self.assertLogs(level=logging.ERROR) as logs :
			run(Queue().start())
		self.assertIn("cancelled", "\n".join(logs.output))
		self.assert_released()

	def test_missing_config_key_is_a_warning(self) :
		async def needs_key() :
			raise KeyNotFound("modchannel")

		Queue().add(needs_key())
		with self.assertLogs(level=logging.WARNING) as logs :
			run(Queue().start())
		self.assertFalse([line for line in logs.output if line.startswith("ERROR")], logs.output)
		self.assert_released()

	def test_missing_channel_is_a_warning(self) :
		# BANWATCH-A5: a queued message whose channel is unset or deleted in that server's config.
		async def send_message(channel, text) :
			raise NoChannelException()

		Queue().add(send_message(None, "hi"))
		with self.assertLogs(level=logging.WARNING) as logs :
			run(Queue().start())
		self.assertFalse([line for line in logs.output if line.startswith("ERROR")], logs.output)
		self.assert_released()


class TestPermissionNotice(QueueTestCase) :

	def forbidden(self) :
		return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")

	def test_forbidden_send_reports_the_channel(self) :
		guild = SimpleNamespace(id=1, name="guild")
		channel = SimpleNamespace(guild=guild, id=2)
		error = self.forbidden()

		async def send_message(channel, text) :
			raise error

		Queue().add(send_message(channel, "hi"))
		with patch("classes.permissions_notice.PermissionNotice.notify", new=AsyncMock()) as notify, \
				self.assertLogs(level=logging.WARNING) :
			run(Queue().start())
		notify.assert_awaited_once_with(guild, channel=channel, purpose="post an automated message")
		self.assertTrue(Queue().task_finished)

	def test_failed_dm_sends_no_notice(self) :
		member = MagicMock(spec=discord.Member)
		error = self.forbidden()

		async def send_message(channel, text) :
			raise error

		Queue().add(send_message(member, "hi"))
		with patch("classes.permissions_notice.PermissionNotice.notify", new=AsyncMock()) as notify, \
				self.assertLogs(level=logging.WARNING) :
			run(Queue().start())
		notify.assert_not_awaited()
		self.assertTrue(Queue().task_finished)


class TestFastlane(QueueTestCase) :

	def test_runs_while_a_long_queued_task_is_running(self) :
		order = []

		async def scenario() :
			release = asyncio.Event()

			async def long_task() :
				order.append("long started")
				await release.wait()
				order.append("long finished")

			async def urgent() :
				order.append("urgent")

			Queue().add(long_task())
			queue_run = asyncio.create_task(Queue().start())
			await asyncio.sleep(0)
			self.assertFalse(Queue().task_finished, "the long task holds the queue")
			await asyncio.wait_for(Queue().fastlane(urgent()), timeout=1)
			release.set()
			await queue_run

		run(scenario())
		self.assertEqual(order, ["long started", "urgent", "long finished"])

	def test_never_more_than_the_limit_at_once(self) :
		peak = []

		async def scenario() :
			release = asyncio.Event()

			async def urgent() :
				peak.append(Queue().fastlane_active)
				await release.wait()

			started = [Queue().fastlane(urgent()) for _ in range(FASTLANE_LIMIT + 2)]
			for _ in range(5) :
				await asyncio.sleep(0)
			self.assertEqual(Queue().fastlane_active, FASTLANE_LIMIT)
			release.set()
			await asyncio.wait_for(asyncio.gather(*started), timeout=1)

		run(scenario())
		self.assertEqual(FASTLANE_LIMIT, 3)
		self.assertEqual(len(peak), FASTLANE_LIMIT + 2, "the waiting tasks still ran")
		self.assertLessEqual(max(peak), FASTLANE_LIMIT)
		self.assertEqual(Queue().fastlane_active, 0)
		self.assertEqual(Queue().fastlane_running, set())

	def test_errors_are_handled_like_queued_tasks(self) :
		async def broken() :
			raise ValueError("boom")

		async def scenario() :
			await Queue().fastlane(broken())

		with self.assertLogs(level=logging.ERROR) as logs :
			run(scenario())
		self.assertIn("boom", "\n".join(logs.output))
		self.assertEqual(Queue().fastlane_active, 0)

	def test_queue_is_untouched(self) :
		async def urgent() :
			pass

		async def scenario() :
			await Queue().fastlane(urgent())

		run(scenario())
		self.assertTrue(Queue().empty())
		self.assertTrue(Queue().task_finished)


class TestDescribeTask(unittest.TestCase) :

	def test_arguments_only_when_asked(self) :
		async def send_message(channel, text) :
			pass

		task = send_message("#general", "secret text")
		self.assertNotIn("secret text", describe_task(task))
		self.assertIn("text='secret text'", describe_task(task, include_args=True))
		task.close()


class TestWatchdog(QueueTestCase) :

	def make_cog(self) :
		cog = QueueTask.__new__(QueueTask)
		cog.queue = MagicMock(is_running=MagicMock(return_value=True))
		cog.display_status = MagicMock(is_running=MagicMock(return_value=True))
		return cog

	def test_frees_a_wedged_queue(self) :
		cog = self.make_cog()
		Queue().task_finished = False
		Queue().task_started_at = time.monotonic() - STUCK_AFTER - 1
		with self.assertLogs(level=logging.ERROR) :
			run(cog.watchdog.coro(cog))
		self.assertTrue(Queue().task_finished)
		self.assertIsNone(Queue().task_started_at)

	def test_restarts_a_stopped_loop(self) :
		cog = self.make_cog()
		cog.queue.is_running.return_value = False
		cog.display_status.is_running.return_value = False
		with self.assertLogs(level=logging.WARNING) :
			run(cog.watchdog.coro(cog))
		cog.queue.start.assert_called_once()
		cog.display_status.start.assert_called_once()

	def test_leaves_a_healthy_queue_alone(self) :
		cog = self.make_cog()
		Queue().task_finished = False
		Queue().task_started_at = time.monotonic()
		run(cog.watchdog.coro(cog))
		self.assertFalse(Queue().task_finished)
		cog.queue.start.assert_not_called()

	def test_restart_command_starts_a_dead_loop(self) :
		cog = self.make_cog()
		cog.queue.is_running.return_value = False
		Queue().task_finished = False
		with patch("modules.QueueTask.send_response", new=AsyncMock()) :
			run(cog.restart_queue.callback(cog, MagicMock(), empty=False))
		cog.queue.start.assert_called_once()
		cog.queue.restart.assert_not_called()
		self.assertTrue(Queue().task_finished)


if __name__ == "__main__" :
	unittest.main()
