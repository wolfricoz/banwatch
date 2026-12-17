import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp

from classes import topgg


class FakeResponse :
	def __init__(self, status) :
		self.status = status

	async def __aenter__(self) :
		return self

	async def __aexit__(self, *args) :
		return False

	async def text(self) :
		return "problem"


def _bot(guilds=3, shards=5) :
	return SimpleNamespace(guilds=[object()] * guilds, shard_count=shards, application_id=42)


class TestTopgg(unittest.IsolatedAsyncioTestCase) :

	async def test_without_token_nothing_is_sent(self) :
		with patch.dict(os.environ) as env, patch("aiohttp.ClientSession.patch") as request :
			env.pop("TOPGG_TOKEN", None)
			self.assertFalse(await topgg.post_stats(_bot()))
			self.assertIsNone(topgg.vote_url(_bot()))
		request.assert_not_called()

	async def test_posts_only_the_counts(self) :
		with patch.dict(os.environ, {"TOPGG_TOKEN" : "abc"}), \
				patch("aiohttp.ClientSession.patch", return_value=FakeResponse(204)) as request :
			self.assertTrue(await topgg.post_stats(_bot()))
		self.assertEqual(request.call_args.args[0], "https://top.gg/api/v1/projects/@me/metrics")
		self.assertEqual(request.call_args.kwargs["json"], {"server_count" : 3, "shard_count" : 5})
		self.assertEqual(request.call_args.kwargs["headers"], {"Authorization" : "Bearer abc"})

	async def test_failures_do_not_raise(self) :
		with patch.dict(os.environ, {"TOPGG_TOKEN" : "abc"}) :
			with patch("aiohttp.ClientSession.patch", return_value=FakeResponse(401)) :
				self.assertFalse(await topgg.post_stats(_bot()))
			for error in (aiohttp.ClientConnectionError("down"), TimeoutError()) :
				with patch("aiohttp.ClientSession.patch", side_effect=error) :
					self.assertFalse(await topgg.post_stats(_bot()))

	def test_vote_url(self) :
		with patch.dict(os.environ, {"TOPGG_TOKEN" : "abc"}) :
			self.assertEqual(topgg.vote_url(_bot()), "https://top.gg/bot/42/vote")


if __name__ == "__main__" :
	unittest.main()
