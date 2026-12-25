"""Keeps Discord user IDs out of the web server's access log.

uvicorn logs the full address of every request to stdout, and `GET /bans/count/{user_id}` has the ID of the person
being looked up in it. stdout is kept by whatever runs the bot (supervisor), so the 7 days that logs/log.txt is
kept for don't apply there. The filter below takes the ID out before the line is written.
"""
import logging
import re

ACCESS_LOGGER = "uvicorn.access"

# Everything after /bans/count/ up to the query string goes, not only digits: the route also accepts forms such
# as "+123" or " 123", and a mistyped address can still hold an ID.
_BAN_COUNT_PATH = re.compile(r"(/bans/count/)[^?\s]+")


class HideUserIds(logging.Filter) :
	"""Replaces the user ID in /bans/count/<id> with a placeholder. Never drops a line."""

	# ============================================================
	def filter(self, record: logging.LogRecord) -> bool :
		"""Changes only the strings in a tuple of arguments, and keeps their number and order: uvicorn's
		AccessFormatter unpacks (client, method, path, http version, status). Any other record passes as it is."""
		if isinstance(record.args, tuple) :
			record.args = tuple(
				_BAN_COUNT_PATH.sub(r"\1[user id]", arg) if isinstance(arg, str) else arg for arg in record.args)
		return True


_hide_user_ids = HideUserIds()


# ============================================================
def hide_user_ids_in_access_log() -> None :
	"""Attaches the filter to uvicorn's access logger. Safe to call more than once.

	It sits on the logger, not on a handler, so it works for whichever handler writes the line: uvicorn's own, or
	gunicorn's when the app runs under a uvicorn worker. Without uvicorn the logger is simply never used.
	"""
	logging.getLogger(ACCESS_LOGGER).addFilter(_hide_user_ids)
