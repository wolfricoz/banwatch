"""Rewrites stored ban reasons that contain conviction-type language (compliance/04-dpia.md, actions 6 and 7).

The terms are flagged_terms rows with action "redact" (seeded by migration d7e2b4c9a1f3, managed with
/checklist). BanChecker treats them as review hits, so a new ban that uses them is held for staff before it is
shared; this is the backstop for reasons already stored, run daily by modules.tasks.clean_convict_bans.

A redacted reason is also put into the copies already delivered to servers and the approval channel
(Bans.update_delivered_reason), so the allegation leaves the network and not only the database. Bans redacted
before that existed are caught up once; BACKFILL_MARKER records that the catch-up has run.
"""
import asyncio
import logging
import os
from datetime import datetime, timezone

from classes.TermsChecker import TermsChecker
from database.transactions.BanTransactions import BanTransactions
from database.transactions.FlaggedTermsTransactions import FlaggedTermsTransactions
from resources.bans.BanCheckVariables import REDACTED_REASON

REDACT_ACTION = "redact"
# settings/ holds the bot's state on the server and is not in git, so the marker survives deploys.
BACKFILL_MARKER = os.path.join("settings", "redaction-backfill.done")


# ============================================================
async def find_redactable(rows, terms) -> list[int] :
	"""Ban ids from (ban_id, reason) rows whose reason matches a redact term. Yields to the event loop as it goes,
	since it runs over every stored reason."""
	if not terms :
		return []
	matches = []
	for count, (ban_id, reason) in enumerate(rows, 1) :
		if count % 500 == 0 :
			await asyncio.sleep(0)
		if not reason or reason == REDACTED_REASON :
			continue
		if TermsChecker(REDACT_ACTION, reason, terms=terms).result :
			matches.append(ban_id)
	return matches


# ============================================================
async def redact_stored_reasons(bot=None) -> int :
	"""Replaces every stored reason that matches an active redact term with REDACTED_REASON. With `bot`, the
	delivered copies of those bans are updated too, plus the one-time catch-up. Returns how many were redacted."""
	terms = await asyncio.to_thread(FlaggedTermsTransactions().get_active, REDACT_ACTION)
	if not terms :
		logging.warning("No active redact terms; stored ban reasons were not checked for conviction language.")
		return 0
	rows = await asyncio.to_thread(BanTransactions().get_reasons)
	ban_ids = await find_redactable(rows, terms)
	for count, ban_id in enumerate(ban_ids, 1) :
		if count % 10 == 0 :
			await asyncio.sleep(0)
		BanTransactions().update(ban_id, reason=REDACTED_REASON, edited_by="System")
	logging.info(f"Redacted {len(ban_ids)}/{len(rows)} stored ban reasons with conviction language.")
	if bot is not None :
		await update_delivered(bot, ban_ids)
		await backfill_delivered(bot, rows)
	return len(ban_ids)


# ============================================================
async def update_delivered(bot, ban_ids) -> int :
	"""Queues the neutral text into the delivered copies of each ban. Returns how many message edits were queued."""
	from classes.bans import Bans
	queued = 0
	for count, ban_id in enumerate(ban_ids, 1) :
		if count % 10 == 0 :
			await asyncio.sleep(0)
		queued += await Bans().update_delivered_reason(bot, ban_id, REDACTED_REASON)
	return queued


# ============================================================
async def backfill_delivered(bot, rows) -> int :
	"""Once: updates the delivered copies of bans whose stored reason was redacted before delivered copies were
	updated. Writes BACKFILL_MARKER afterwards; does nothing once it exists. Returns how many bans it covered."""
	if os.path.exists(BACKFILL_MARKER) :
		return 0
	earlier = [ban_id for ban_id, reason in rows if reason == REDACTED_REASON]
	queued = await update_delivered(bot, earlier)
	os.makedirs(os.path.dirname(BACKFILL_MARKER), exist_ok=True)
	with open(BACKFILL_MARKER, "w", encoding="utf-8") as marker :
		marker.write(f"Delivered copies of {len(earlier)} earlier redacted bans queued for update ({queued} messages) "
		             f"on {datetime.now(tz=timezone.utc).isoformat()}.\n")
	logging.info(f"Redaction catch-up: queued {queued} message updates for {len(earlier)} earlier redacted bans.")
	return len(earlier)
