"""Rewrites stored ban reasons that contain conviction-type language (compliance/04-dpia.md, actions 6 and 7).

The terms are flagged_terms rows with action "redact" (seeded by migration d7e2b4c9a1f3, managed with
/checklist). BanChecker treats them as review hits, so a new ban that uses them is held for staff before it is
shared; this is the backstop for reasons already stored, run daily by modules.tasks.clean_convict_bans.
"""
import asyncio
import logging

from classes.TermsChecker import TermsChecker
from database.transactions.BanTransactions import BanTransactions
from database.transactions.FlaggedTermsTransactions import FlaggedTermsTransactions
from resources.bans.BanCheckVariables import REDACTED_REASON

REDACT_ACTION = "redact"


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
async def redact_stored_reasons() -> int :
	"""Replaces every stored reason that matches an active redact term with REDACTED_REASON. Returns how many."""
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
	return len(ban_ids)
