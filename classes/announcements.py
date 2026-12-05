"""Helpers for /dev announce: lets a stopped announcement run be restarted without sending it twice.

A server counts as done when its channel (or its owner's DMs, the fallback) already holds a message from BanWatch,
sent today (UTC), that starts with the announcement header and contains the same announcement text.
"""
import logging
from datetime import datetime, timezone

HEADER = "## BanWatch Announcement"
# How far back in today's messages to look. Mod channels are quiet; this keeps a busy one from slowing the run.
HISTORY_LIMIT = 200


# ============================================================
def start_of_day(now: datetime | None = None) -> datetime :
	now = now or datetime.now(tz=timezone.utc)
	return now.replace(hour=0, minute=0, second=0, microsecond=0)


# ============================================================
def is_same_announcement(message, author_id: int, body: str) -> bool :
	return (message.author.id == author_id and message.content.startswith(HEADER)
	        and body.strip() in message.content)


# ============================================================
async def already_sent(channel, author_id: int, body: str, since: datetime) -> bool :
	"""True when `channel` holds this announcement from `author_id` since `since`. If the history can't be read,
	returns False, so the announcement is sent rather than silently skipped."""
	if channel is None :
		return False
	try :
		async for message in channel.history(after=since, limit=HISTORY_LIMIT) :
			if is_same_announcement(message, author_id, body) :
				return True
	except Exception as e :
		logging.warning(f"Could not read the history of {getattr(channel, 'id', channel)}: {e}")
	return False
