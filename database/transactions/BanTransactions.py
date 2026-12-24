import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Type

from sqlalchemy import Select, and_, select, text, update
from sqlalchemy.orm import contains_eager, joinedload

from classes.singleton import Singleton
from database.current import Bans, Proof, Servers
from database.transactions.DatabaseController import DatabaseTransactions
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans.BanCheckVariables import AGE_REASON, MINOR_AGE


class BanTransactions(DatabaseTransactions, metaclass=Singleton) :
	local_cache = {}

	async def populate_cache(self) :
		ban: Bans
		bans = self.get_all()
		self.local_cache = {}
		count = 0

		for ban in bans :
			data = {
				"guild"    : ban.guild.name,
				"reason"   : ban.reason,
				"date"     : ban.created_at.strftime("%m/%d/%Y") if ban.message is not None else 'Pre-BanWatch',
				"verified" : "yes" if ban.verified else 'No'
			}
			if str(ban.uid) not in self.local_cache :
				self.local_cache[str(ban.uid)] = {}
			self.local_cache[str(ban.uid)][str(ban.ban_id)] = data
			count += 1
			if count % 1000 == 0 :
				logging.info(f"Cached {count} bans...")
				await asyncio.sleep(0)
		logging.info(f"Completed caching {count} bans.")

	# ============================================================
	def exists(self, ban_id: int, remove_deleted: bool = False) -> bool :
		with self.createsession() as session :
			ban = session.scalar(Select(Bans).where(Bans.ban_id == ban_id))
			if ban is not None and ban.deleted_at and remove_deleted :
				# The record of a lifted ban goes now, before its 30 days are up: the new ban replaces it.
				self.delete_permanent(ban_id, reason=f"replaced by a new record of the same ban; it was soft-deleted "
				                                     f"{ban.deleted_at:%Y-%m-%d %H:%M %z}")
				return False
			return session.scalar(Select(Bans).where(Bans.ban_id == ban_id))

	# ============================================================
	def add(self, uid: int, gid: int, reason: str, staff: str, approved: bool = False, verified: bool = False,
	        hidden: bool = False, remove_deleted: bool = False, approved_by: str | None = None) -> Bans | bool :
		"""approved_by: who approved the ban when approved=True (see approver()); ignored otherwise."""
		with self.createsession() as session :

			# No reason in the log line: log files are copied into join-leaver files (DPIA 5.8, 5.12).
			logging.info(f"Adding ban {uid} in {gid} by {staff}")
			if ServerTransactions().exists(gid) is False :
				return False
			if self.exists(uid + gid, remove_deleted=remove_deleted) :
				# Re-adding a ban we already know about (re-ban, sweep, cross-ban) must not resurrect
				# a hidden one: hidden=False is passed down as None so the stored flag survives.
				# Only an explicit hidden=True hides here; un-hiding goes through /staff banvisibility.
				self.update(ban=uid + gid, gid=gid, uid=uid, approved=approved, verified=verified,
				            hidden=True if hidden else None, approved_by=approved_by)
				return self.get(uid + gid)

			ban = Bans(ban_id=uid + gid, uid=uid, gid=gid, reason=reason, approved=approved, verified=verified, hidden=hidden,
			           staff=staff, deleted_at=None)
			if approved :
				ban.approved_by = self._approved_by_or_unknown(approved_by, uid + gid)
				ban.approved_at = datetime.now(tz=timezone.utc)
			if reason == AGE_REASON :
				# The catalogue's age reason makes this an age ban under the minors policy (DPIA risk 5.6).
				ban.minor_status = MINOR_AGE
			session.add(ban)
			self.commit(session)
			return ban

	# ============================================================
	@staticmethod
	def approver(user, via: str | None = None) -> str :
		"""The approved_by label for a person: 'name (id)', optionally with the route, e.g. 'via /staff
		approve_pending'. The id keeps the trail usable after a rename. Automatic approvals pass a
		'system: ...' string to the approval call instead."""
		label = f"{getattr(user, 'name', user)} ({getattr(user, 'id', 'unknown id')})"
		return f"{label} via {via}" if via else label

	# ============================================================
	@staticmethod
	def _approved_by_or_unknown(approved_by: str | None, ban_id: int) -> str :
		"""Every approval should say who made it; a missing label is a bug in the caller, not a reason
		to leave the trail empty."""
		if approved_by :
			return approved_by
		logging.warning(f"Ban {ban_id} was approved without an approver; recording 'unknown'.")
		return "unknown"

	# ============================================================
	def get(self, ban_id: int = None, current_session=None, override: bool = False) -> Type[Bans] | None :
		with self.createsession() as session :
			if current_session :
				session = current_session
			if override :
				return session.query(Bans) \
					.options(joinedload(Bans.guild), joinedload(Bans.proof)) \
					.filter(Bans.ban_id == ban_id) \
					.first()

			return session.query(Bans) \
				.join(Servers, Servers.id == Bans.gid) \
				.outerjoin(Proof, Proof.ban_id == Bans.ban_id) \
				.options(contains_eager(Bans.guild), contains_eager(Bans.proof)) \
				.filter(
				Bans.ban_id == ban_id,
				Bans.deleted_at.is_(None),
				Bans.hidden.is_(False),
				Servers.deleted_at.is_(None),
				Servers.hidden.is_(False)
			).first()

	# ============================================================
	def get_all_user(self, user_id, override=False) :
		with self.createsession() as session :
			if override :
				return session.scalars(
					Select(Bans).options(joinedload(Bans.guild)).join(Servers).where(Bans.uid == user_id)).all()
			return session.query(Bans).options(joinedload(Bans.guild)).join(Servers).filter(
				and_(Bans.uid == user_id,
				     Bans.deleted_at.is_(None),
				     Bans.hidden.is_(False),
				     Servers.deleted_at.is_(None),
				     Bans.approved.is_(True),
				     Servers.hidden.is_(False),
				     Servers.active.is_(True))).all()

	# ============================================================
	def get_appealable(self, user_id) :
		"""The bans a user can appeal: every live ban in a server BanWatch is still in, hidden or not.
		Hiding and approval only decide whether other servers see the ban; the user is banned either way."""
		with self.createsession() as session :
			return session.query(Bans).options(joinedload(Bans.guild)).join(Servers).filter(
				and_(Bans.uid == user_id,
				     Bans.deleted_at.is_(None),
				     Servers.deleted_at.is_(None),
				     Servers.active.is_(True))).all()

	# ============================================================
	def count_all_user(self, user_id, override=False) :
		with self.createsession() as session :
			if override :
				return session.query(Bans).where(Bans.uid == user_id).count()
			# Same filters as get_all_user, so the count matches the bans a lookup shows.
			return session.query(Bans).join(Servers).filter(
				and_(Bans.uid == user_id,
				     Bans.deleted_at.is_(None),
				     Bans.hidden.is_(False),
				     Servers.deleted_at.is_(None),
				     Bans.approved.is_(True),
				     Servers.hidden.is_(False),
				     Servers.active.is_(True))).count()

	# ============================================================
	def get_all(self, override=False) :
		with self.createsession() as session :
			if override :
				return session.scalars(Select(Bans).options(joinedload(Bans.guild))).all()
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
					and_(Bans.deleted_at.is_(None), Bans.hidden.is_(False), Bans.approved.is_(True), Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).all()

	# ============================================================
	def get_audit(self, override=False) :
		with self.createsession() as session :
			if override :
				return session.scalars(
					Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
						and_(Bans.deleted_at.is_(None),
						     Bans.hidden.is_(False),
						     Servers.deleted_at.is_(None),
						     Servers.hidden.is_(False)))).all()
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
					and_(Bans.deleted_at.is_(None),
					     Bans.verified.is_(False),
					     Bans.hidden.is_(False),
					     Bans.approved.is_(True),
					     Bans.message.is_(None),
					     Servers.deleted_at.is_(None),
					     Servers.active.is_(True),
					     Servers.hidden.is_(False)))).all()

	# ============================================================
	def get_all_pending(self) :
		with self.createsession() as session :
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.proof)).where(
					and_(Bans.deleted_at.is_(None), Bans.hidden.is_(False), Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).unique().all()

	# ============================================================
	# noinspection SqlResolve
	def count(self, result_type="all", server_id = None) :
		"""
		This function takes: available, approved, hidden, and deleted as result type, leave empty for all bans
		:param result_type:
		:return:
		"""
		server = ""
		params: dict = {}
		if server_id :
			server = " AND GID = :gid"
			params["gid"] = server_id

		with self.createsession() as session :

			match result_type.lower() :
				case "available" :
					return session.execute(text(f"SELECT count(*) FROM bans WHERE hidden = false AND deleted_at IS NULL {server}"), params).scalar()
				case "verified" :
					return session.execute(
						text(f"SELECT count(*) FROM bans WHERE approved = TRUE AND verified = TRUE AND hidden = FALSE {server}"), params).scalar()
				case "hidden" :
					return session.execute(text(f"SELECT count(*) FROM bans WHERE hidden = true {server}"), params).scalar()
				case "deleted" :
					return session.execute(text(f"SELECT count(*) FROM bans WHERE deleted_at IS NOT NULL {server}"), params).scalar()
				case "approved" :
					return session.execute(
						text(f"SELECT count(*) FROM bans WHERE approved = TRUE AND verified = FALSE AND hidden = FALSE {server}"), params).scalar()
				case "pending" :
					return session.execute(
						text(f"SELECT count(*) FROM bans WHERE approved = FALSE AND verified = FALSE AND hidden = FALSE {server}"), params).scalar()
				case "prebanwatch" :
					return session.execute(text(f"SELECT count(*) FROM bans WHERE message IS NULL and hidden = false {server}"), params).scalar()
				case _ :
					return session.execute(text(f"SELECT count(*) FROM bans {server}"), params).scalar()

	# ============================================================
	def delete_soft(self, ban_id: int) -> bool :
		with self.createsession() as session :
			# override=True: this is a maintenance path, so it must find hidden bans and bans in
			# hidden/deleted servers too. The filtered lookup silently returns None for those.
			ban = self.get(ban_id, session, override=True)
			if not ban or ban.deleted_at :
				logging.info(f"Ban {ban_id} not found or already removed, skipping.")
				return False
			ban.deleted_at = datetime.now()
			self.commit(session)
			logging.info(f"Ban soft removed {ban_id}.")
			return True

	# ============================================================
	def delete_soft_bulk(self, ban_ids: list[int], chunk_size: int = 500) -> int :
		"""Soft-removes many bans in one statement per chunk instead of one round-trip each.

		Used by the reconciliation sweep, which can flag thousands of stale bans per guild.
		Like delete_soft this deliberately ignores hidden/visibility filters - a ban that is gone
		from Discord must be recorded as gone regardless of whether it is broadcastable.

		:return: number of rows actually updated.
		"""
		if not ban_ids :
			return 0
		removed = 0
		for start in range(0, len(ban_ids), chunk_size) :
			chunk = ban_ids[start :start + chunk_size]
			with self.createsession() as session :
				result = session.execute(
					update(Bans)
					.where(and_(Bans.ban_id.in_(chunk), Bans.deleted_at.is_(None)))
					.values(deleted_at=datetime.now())
				)
				# Read rowcount before commit() - it closes the session in its finally block.
				removed += result.rowcount
				self.commit(session)
		logging.info(f"Bulk soft-removed {removed}/{len(ban_ids)} bans.")
		return removed

	# ============================================================
	def hide_bulk(self, ban_ids: list[int], chunk_size: int = 500) -> int :
		"""Hides many bans in one statement per chunk instead of one update() round-trip each.

		Used by /staff hide_flagged, which can hide thousands of bans at once. Unlike update(hidden=True)
		this does not touch the lookup cache: the caller has the uids and drops them with drop_from_cache().

		:return: number of rows actually updated (bans that were already hidden are not counted).
		"""
		if not ban_ids :
			return 0
		hidden = 0
		for start in range(0, len(ban_ids), chunk_size) :
			chunk = ban_ids[start :start + chunk_size]
			with self.createsession() as session :
				result = session.execute(
					update(Bans)
					.where(and_(Bans.ban_id.in_(chunk), Bans.hidden.is_(False)))
					.values(hidden=True, updated_at=datetime.now())
				)
				# Read rowcount before commit() - it closes the session in its finally block.
				hidden += result.rowcount
				self.commit(session)
		logging.info(f"Bulk hid {hidden}/{len(ban_ids)} bans.")
		return hidden

	# ============================================================
	def delete_permanent(self, ban: int | Type[Bans], reason: str = "no reason given") -> bool :
		"""Hard-deletes a ban record with its evidence, appeals and stored reports. reason says which path removed it; it goes in
		the log line, the only trace left once the row is gone (keep ban reasons and names out of it)."""
		with self.createsession() as session :

			if isinstance(ban, int) :
				ban = self.get(ban, override=True)
			if not ban :
				logging.info(f"Permanent delete skipped: ban not found ({reason}).")
				return False
			logging.info(f"Permanently removing ban: {ban.ban_id} ({reason})")
			session.delete(ban)
			self.commit(session)
			return True

	# ============================================================
	def update(self, ban: int | Bans | Type[Bans],
	           gid: int = None,
	           uid: int = None,
	           approved: bool = None,
	           verified: bool = None,
	           hidden: bool = None,
	           deleted_at: bool = None,
	           message: int = None,
	           reason: str = None,
	           edited: datetime = None,
	           edited_by: str = None,
	           date_override: str = None,
	           override: bool = True,
	           approved_by: str = None,
	           minor_status: str = None,
	           evidence_requested_at: datetime = None
	           ) -> bool | Bans | type[Bans] :
		"""approved_by is recorded, with the time, only when this call moves the ban out of the queue
		(approved False -> True). Approving an already-approved ban (a verification, a re-add) keeps the
		first decision; returning a ban to the queue (approved True -> False) clears both.
		minor_status: MINOR_AGE or MINOR_SERIOUS (minors policy). A reason changed to AGE_REASON marks an age ban.
		evidence_requested_at: when an evidence request hid the ban; cleared here once the ban is shared again."""
		with self.createsession() as session :

			# Callers hand us either a ban id or a Bans object that an earlier - by now closed -
			# session loaded. Writing to a detached instance is silently discarded on commit, which
			# is how hide actions (/staff banvisibility, the hide buttons, premium search_bans)
			# ended up doing nothing at all. Always re-load the row in THIS session so the values
			# below are actually written.
			ban_id = ban if isinstance(ban, int) else getattr(ban, 'ban_id', None)
			ban = self.get(ban_id, session, override=True) if ban_id is not None else None
			if not ban :
				logging.error(f"Ban {ban_id} not found.")
				return False
			updates = {
				'approved'      : approved,
				'verified'      : verified,
				'hidden'        : hidden,
				'updated_at'    : datetime.now(),
				'deleted_at'    : datetime.now() if deleted_at else None if deleted_at is False else ban.deleted_at,
				'message'       : message,
				'reason'        : reason,
				'edited'        : edited,
				'edited_by'     : edited_by,
				'date_override' : date_override,
				'gid'           : gid,
				'uid'           : uid,
				'minor_status'  : minor_status,
				'evidence_requested_at' : evidence_requested_at,
			}

			was_approved = bool(ban.approved)
			for field, value in updates.items() :
				if field == 'reason' and ban.edited and not override :
					continue
				if value is not None :
					setattr(ban, field, value)
			if approved is True and not was_approved :
				ban.approved_by = self._approved_by_or_unknown(approved_by, ban.ban_id)
				ban.approved_at = datetime.now(tz=timezone.utc)
			elif approved is False and was_approved :
				ban.approved_by = None
				ban.approved_at = None
			if ban.approved and not ban.hidden :
				# Shared again: the evidence request is over, and a later hide must not count from it.
				ban.evidence_requested_at = None
			if reason == AGE_REASON and ban.reason == AGE_REASON and ban.minor_status is None :
				# Staff picked the catalogue's age reason: an age ban under the minors policy (DPIA risk 5.6).
				ban.minor_status = MINOR_AGE
			# Field names only: values include a new ban reason, which must not reach the logs (DPIA 5.8).
			changed = [field for field, value in updates.items() if value is not None and field != 'updated_at']
			logging.info(f"Updated {ban.ban_id}: {', '.join(changed)}")
			self.commit(session)
			if hidden is True or approved is False :
				# /user checkall reads the cache, not the database, and it is only rebuilt on the
				# full ban sweep. Without this a freshly hidden ban, or one sent back to the review
				# queue, keeps being reported until then (the cache holds approved, visible bans only).
				self.drop_from_cache(ban)
			return ban

	# ============================================================
	def drop_from_cache(self, ban: Bans | Type[Bans]) -> None :
		"""Removes a single ban from the lookup cache built by populate_cache()."""
		user_bans = self.local_cache.get(str(ban.uid))
		if not user_bans :
			return
		user_bans.pop(str(ban.ban_id), None)
		if not user_bans :
			self.local_cache.pop(str(ban.uid), None)

	# ============================================================
	def get_date_overrides(self, prefix: str) -> list :
		"""Every ban, soft-deleted included, whose date_override starts with prefix, as plain rows:
		ban_id, message, created_at, date_override (classes/ban/import_dates.py)."""
		with self.createsession() as session :
			return session.execute(select(Bans.ban_id, Bans.message, Bans.created_at, Bans.date_override)
			                       .where(Bans.date_override.like(f"{prefix}%"))
			                       .order_by(Bans.ban_id)).all()

	# ============================================================
	def set_date_overrides(self, values: dict[int, str | None], only_if_empty: bool = False) -> int :
		"""Sets date_override per ban id in one transaction; None clears it (update() can't, it skips None).
		only_if_empty leaves bans that have an override again untouched. Returns how many rows changed."""
		changed = 0
		with self.createsession() as session :
			for ban_id, value in values.items() :
				query = update(Bans).where(Bans.ban_id == ban_id).values(date_override=value)
				if only_if_empty :
					query = query.where(Bans.date_override.is_(None))
				changed += session.execute(query).rowcount
			self.commit(session)
		return changed

	# ============================================================
	def get_deleted_bans(self) -> list[type[Bans]] :
		with self.createsession() as session :
			return session.query(Bans).filter(Bans.deleted_at.isnot(None)).all()

	# ============================================================
	def get_retention_rows(self) -> list :
		"""Every live (not soft-deleted) ban, as plain rows with what the retention rules need (classes/ban/
		retention.py): ban_id, uid, gid, created_at, verified, hidden, approved, renewed_at, message, minor_status,
		evidence_requested_at."""
		with self.createsession() as session :
			return session.execute(select(Bans.ban_id, Bans.uid, Bans.gid, Bans.created_at, Bans.verified, Bans.hidden,
			                              Bans.approved, Bans.renewed_at, Bans.message, Bans.minor_status,
			                              Bans.evidence_requested_at)
			                       .where(Bans.deleted_at.is_(None))).all()

	# ============================================================
	def renew(self, ban_id: int, renewed_by: str, reason: str) -> str | None :
		"""Renews a ban's retention period, once: a verified adult ban (+5 years) or a minor's serious-harm record
		(+2 years). Age bans are never renewed. Returns None on success, or why it was refused."""
		with self.createsession() as session :
			ban = self.get(ban_id, session, override=True)
			if ban is None or ban.deleted_at is not None :
				return "ban not found"
			if ban.minor_status == MINOR_AGE :
				return "age bans cannot be renewed"
			if not ban.verified :
				return "only verified bans can be renewed"
			if ban.renewed_at is not None :
				return "this ban has already been renewed once"
			ban.renewed_at = datetime.now(tz=timezone.utc)
			ban.renewed_by = renewed_by
			ban.renewal_reason = reason
			self.commit(session)
			return None

	# ============================================================
	def get_reasons(self) -> list[tuple[int, str]] :
		"""(ban_id, reason) for every stored ban, hidden and soft-deleted included, for the daily redaction
		(classes/ban/redaction.py). Two columns only: it runs over the whole table."""
		with self.createsession() as session :
			return [tuple(row) for row in session.execute(select(Bans.ban_id, Bans.reason)).all()]

	# ============================================================
	def get_pending_by_reason(self, word: str) -> list[Type[Bans]] :
		"""Pending bans whose reason contains `word`, case-insensitively.

		Mirrors the visibility filters of get_all_pending() so this returns exactly the subset of
		bans staff already see in the review queue, plus the approved=False filter that
		get_all_pending() leaves to its caller to apply in Python.

		:param word: staff supplied search term, matched as a substring of the ban reason.
		:return: the matching pending bans, guild and proof eagerly loaded.
		"""
		# The word comes straight from a slash command, so its LIKE wildcards have to be escaped or
		# a staffer typing "%" would match - and bulk approve - every pending ban in the database.
		# "!" is the escape character rather than the usual backslash: MySQL also treats a
		# backslash as a string escape, so an ESCAPE '\' clause is ambiguous there.
		escaped = word.replace("!", "!!").replace("%", "!%").replace("_", "!_")
		with self.createsession() as session :
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.proof), joinedload(Bans.guild)).where(
					and_(Bans.approved.is_(False),
					     Bans.hidden.is_(False),
					     Bans.deleted_at.is_(None),
					     Bans.reason.ilike(f"%{escaped}%", escape="!"),
					     Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).unique().all()

	#	=== Statistics ===

	# ============================================================
	def status_statistic(self, guild_id: int = None) -> dict[str, int] :
		"""

		:return:
		"""
		return {
			'approved' : self.count("approved", server_id=guild_id),
			'hidden'   : self.count("hidden", server_id=guild_id),
			'verified' : self.count("verified", server_id=guild_id),
			'pending'  : self.count("pending", server_id=guild_id),
			'deleted'  : self.count("deleted", server_id=guild_id),
		}

	# ============================================================
	def trend_statistic(self, guild_id: int = None, days = 30) -> dict[Any, Any] | dict[str, Any] | dict[str, str] | dict[
		bytes, bytes] :
		with self.createsession() as session :
			return dict(session.execute(
        text(
            "SELECT created_at::date, COUNT(*) "
            "FROM bans "
            "WHERE created_at > NOW() - CAST(:days || ' DAY' AS INTERVAL) and gid = :gid "
            "GROUP BY 1"
        ),
        {"days": days, 'gid': guild_id}
    ).all())
