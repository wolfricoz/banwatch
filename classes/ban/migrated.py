"""One-off clean-up of the ban records /copy_bans created before copies were vetted on their original reason.

/copy_bans stored a copy as "[Migrated from <server>]<reason>", or "[Migrated from <server>]None" when the
original ban had no reason. The prefix made the reason non-empty, so the ban rules judged the prefix instead of
the original reason, and a copy could be shared although the source server's record of the same ban was hidden
or still pending. New copies carry the source server's id and are vetted by BanChecker.migrated_ban; this module
finds the existing visible copies and says which of them today's rules would hide:
  - the auto-hide rules (cross-ban, low value) on the original reason; or
  - a source record that is not shared: hidden, pending, deleted, or not found.

The source is the same user's ban in the server the prefix names. Old prefixes have only the server's name, so it
is matched by name among the servers of the same owner (/copy_bans only copies between one owner's servers); a
renamed server is not found, and that copy is hidden too. Review-type hits (flagged terms, PII) are left to the
weekly re-check.

/dev fix_migrated runs find_copies() as a dry run, attaches report(), and calls hide() only after confirmation.
"""
import asyncio
import logging
import re
from dataclasses import dataclass

from sqlalchemy import and_, func, select

from classes.ban.BanChecker import BanChecker
from database.current import Bans, Servers
from database.transactions.BanTransactions import BanTransactions
from resources.bans import ban_status
from resources.bans.ban_status import CONCEALED, LIFTED, RESTORABLE

# The server name in an old "[Migrated from <server>]" prefix, as written.
_LEGACY_NAME = re.compile(r"^\s*\[\s*migrated\s+from\s+(?P<name>[^\]]*)\]", re.IGNORECASE)

SHARED = "shared"
NOT_SHARED = "Source not shared"


@dataclass
class Copy :
	ban_id: int
	uid: int
	gid: int
	approved: bool
	source_gid: int | None
	source: str  # shared, pending, hidden, deleted, not found, ambiguous
	verdict: str | None  # why today's rules hide it, None when it may stay visible


# ============================================================
def _source_state(row, server) -> str :
	if row is None :
		return "not found"
	if row.status == LIFTED or server is None or server.deleted_at is not None :
		return "deleted"
	if row.status in CONCEALED or server.hidden :
		return "hidden"
	return SHARED if row.status in ban_status.SHARED else "pending"


# ============================================================
def _load() -> list[tuple] :
	"""(copy row, source gid, source state) for every visible ban whose reason has the /copy_bans prefix."""
	results = []
	with BanTransactions().createsession() as session :
		rows = session.execute(
			select(Bans).where(and_(Bans.status.in_(RESTORABLE),
			                        Bans.reason.ilike("%migrated%")))).scalars().all()
		for row in rows :
			is_copy, source_gid = BanChecker.migrated_source(row.reason)
			if not is_copy :
				continue
			if source_gid is not None :
				source = session.get(Bans, row.uid + source_gid)
				server = session.get(Servers, source_gid)
				results.append((row, source_gid, _source_state(source, server)))
				continue
			match = _LEGACY_NAME.match(row.reason or "")
			target = session.get(Servers, row.gid)
			if match is None or target is None :
				results.append((row, None, "not found"))
				continue
			conditions = [Servers.id != row.gid,
			              func.lower(func.trim(Servers.name)) == match.group("name").strip().lower()]
			if target.owner_id is not None :
				conditions.append(Servers.owner_id == target.owner_id)
			candidates = session.execute(
				select(Bans, Servers).join(Servers, Servers.id == Bans.gid)
				.where(and_(Bans.uid == row.uid, *conditions))).all()
			if len(candidates) == 1 :
				source, server = candidates[0]
				results.append((row, server.id, _source_state(source, server)))
			else :
				results.append((row, None, "ambiguous" if candidates else "not found"))
	return results


# ============================================================
async def find_copies() -> list[Copy] :
	"""Every visible /copy_bans copy, with its source and today's verdict. Changes nothing."""
	plan = []
	for row, source_gid, source in await asyncio.to_thread(_load) :
		# The original reason alone, so only the cross-ban and low-value rules can answer here.
		verdict = await BanChecker.auto_hide_verdict(BanChecker.original_reason(row.reason))
		if verdict is None and source != SHARED :
			verdict = NOT_SHARED
		plan.append(Copy(row.ban_id, row.uid, row.gid, row.status in ban_status.SHARED, source_gid, source, verdict))
	return plan


# ============================================================
def to_hide(plan: list[Copy]) -> list[Copy] :
	return [copy for copy in plan if copy.verdict is not None]


# ============================================================
async def hide(targets: list[Copy]) -> int :
	"""Hides the given copies, as /staff banvisibility hide:True does. Returns how many changed."""
	hidden = await asyncio.to_thread(BanTransactions().hide_bulk, [copy.ban_id for copy in targets],
	                                 changed_by="system: /dev fix_migrated")
	for copy in targets :
		BanTransactions().drop_from_cache(copy)
	logging.info(f"[fix_migrated] hid {hidden}/{len(targets)} migrated bans")
	return hidden


# ============================================================
def report(plan: list[Copy]) -> str :
	"""The dry-run list. Ids and verdicts only: the reasons stay in the database."""
	lines = ["action | ban_id | server | status | source server | source | verdict"]
	for copy in sorted(plan, key=lambda c : (c.verdict is None, c.ban_id)) :
		lines.append(f"{'hide' if copy.verdict else 'keep'} | {copy.ban_id} | {copy.gid} | "
		             f"{'approved' if copy.approved else 'pending'} | {copy.source_gid or '-'} | {copy.source} | "
		             f"{copy.verdict or '-'}")
	return "\n".join(lines) + "\n"
