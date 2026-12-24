"""Tests for GET /bans/count/{user_id}: which user IDs it accepts, and that it returns count_all_user's number.

Auth and the database are patched out; the count's own filters are covered in test_ban_transactions.py.
"""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from api.bans import bans_count


class BansCountIdCheck(unittest.TestCase) :
	"""Real Discord IDs (17 to 20 digits) get a count; anything else is a 404."""

	def _call(self, user_id: int) :
		with patch("api.bans.Auth") as auth, patch("api.bans.BanTransactions") as bans :
			auth.return_value.verify = AsyncMock(return_value=True)
			bans.return_value.count_all_user.return_value = 3
			return asyncio.run(bans_count(user_id, request=None)), bans.return_value.count_all_user

	def test_discord_ids_of_17_to_20_digits_get_a_count(self) :
		for user_id in (10000000000000000, 188647277181665280, 1000000000000000000, 18446744073709551615) :
			with self.subTest(digits=len(str(user_id))) :
				result, count = self._call(user_id)
				self.assertEqual(result, {"bans" : 3})
				count.assert_called_once_with(user_id)

	def test_too_short_too_long_or_negative_ids_are_404(self) :
		for user_id in (1, 1234567890123456, 123456789012345678901, -188647277181665280, -1234567890123456) :
			with self.subTest(user_id=user_id) :
				with self.assertRaises(HTTPException) as raised :
					self._call(user_id)
				self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__" :
	unittest.main()
