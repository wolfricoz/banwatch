import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Type

from sqlalchemy import Select, and_, case, func, or_, select, text, update
from sqlalchemy.orm import contains_eager, joinedload

from classes.singleton import Singleton
from database.current import (BanMessages, BanReports, BanStatusHistory, Bans, BanSuppressions, Proof, Servers,
                              StaffChannelMessages)
from database.transactions.DatabaseController import DatabaseTransactions
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.SuppressionTransactions import RETURNING
from resources.bans import ban_status
from resources.bans.BanCheckVariables import AGE_REASON, MINOR_AGE
from resources.bans.ban_status import (APPROVED, CONCEALED, DISPUTED, EVIDENCE_REQUESTED, HIDDEN, LIFTED,
                                       PENDING, RESTORABLE, SHARED, STATUSES, UNAUDITED, VERIFIED)

# A reported ban whose server added evidence: staff decide on it in the review queue (classes/banreports.py).
DISPUTED_IN_REVIEW = and_(Bans.status == DISPUTED,
                          select(BanReports.id).where(BanReports.ban_id == Bans.ban_id,
                                                      BanReports.status == "review").exists())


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
				"verified" : "yes" if ban.status == VERIFIED else 'No'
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
	def add(self, uid: int, gid: int, reason: str, staff: str, status: str = PENDING, remove_deleted: bool = False,
	        approved_by: str | None = None, reason_code: str = ban_status.ADDED,
	        cross_ban_id: int | None = None) -> Bans | bool :
		"""approved_by: who approved the ban when it is added as shared (see approver()); it is also recorded as who made
		the change. cross_ban_id: the ban this one was cross-banned from. A ban that is already stored is re-added, see
		_readd(). One that was removed by its server's pre-BanWatch opt-out and is imported again keeps the date BanWatch
		first recorded it."""
		if status not in STATUSES :
			raise ValueError(f"Unknown ban status: {status}")
		ban_id = uid + gid
		with self.createsession() as session :

			# No reason in the log line: log files are copied into join-leaver files (DPIA 5.8, 5.12).
			logging.info(f"Adding ban {uid} in {gid} by {staff}")
			if ServerTransactions().exists(gid) is False :
				return False
			if self.exists(ban_id, remove_deleted=remove_deleted) :
				self._readd(ban_id, status, approved_by, cross_ban_id)
				return self.get(ban_id)

			now = datetime.now(tz=timezone.utc)
			ban = Bans(ban_id=ban_id, uid=uid, gid=gid, reason=reason, status=status, status_changed_at=now,
			           staff=staff, deleted_at=None, cross_ban_id=cross_ban_id, **ban_status.legacy_flags(status))
			if status in SHARED and status != UNAUDITED :
				ban.approved_by = self._approved_by_or_unknown(approved_by, ban_id)
				ban.approved_at = now
			if reason == AGE_REASON :
				# The catalogue's age reason makes this an age ban under the minors policy (DPIA risk 5.6).
				ban.minor_status = MINOR_AGE
			returning = session.scalar(select(BanSuppressions).where(BanSuppressions.ban_id == ban_id,
			                                                         BanSuppressions.reason_code == RETURNING))
			if returning :
				if returning.original_created_at :
					ban.created_at = returning.original_created_at
				session.delete(returning)
			session.add(ban)
			session.flush()
			self._record(session, ban_id, None, status, approved_by, reason_code, at=now)
			self.commit(session)
			return ban

	# ============================================================
	def _readd(self, ban_id: int, status: str, approved_by: str | None, cross_ban_id: int | None = None) -> None :
		"""Re-adds a ban we already know about (re-ban, sweep, cross-ban). That must not resurrect a concealed one: it
		keeps its status, and making it visible goes through /staff banvisibility. What it goes back to then does follow
		the re-add, so a verification never survives onto a ban that was added again."""
		with self.createsession() as session :
			current = session.scalar(select(Bans.status).where(Bans.ban_id == ban_id))
			if current == LIFTED :
				return
			if cross_ban_id is not None :
				# A re-add that doesn't know the original leaves the stored one alone.
				session.execute(update(Bans).where(Bans.ban_id == ban_id).values(cross_ban_id=cross_ban_id))
			if current not in CONCEALED :
				self.commit(session)
				self.set_status(ban_id, status, approved_by, ban_status.READDED)
				return
			if status in RESTORABLE and self._previous_status(session, ban_id) != status :
				# Two steps that cancel out: the record says when and to what the ban was re-added.
				self._record(session, ban_id, current, status, approved_by, ban_status.READDED)
				self._record(session, ban_id, status, current, approved_by, ban_status.READDED)
			self.commit(session)

	# ============================================================
	@staticmethod
	def _record(session, ban_id: int, old: str | None, new: str, changed_by: str | None, reason_code: str | None,
	            source: str = ban_status.BOT, at: datetime | None = None) -> None :
		"""Adds one row to the status history, in the session (and so the transaction) that makes the change."""
		session.add(BanStatusHistory(ban_id=ban_id, old_status=old, new_status=new, changed_by=changed_by, source=source,
		                             reason_code=reason_code, changed_at=at or datetime.now(tz=timezone.utc)))
		# One insert at a time: ids are the order of the changes.
		session.flush()

	# ============================================================
	def set_status(self, ban_id: int | Bans, status: str, changed_by: str | None = None,
	               reason_code: str | None = None) -> Type[Bans] | None :
		"""Moves a ban to another status: stamps status_changed_at, adds the history row and keeps the lookup cache and
		the old flags right. The only way to change a stored ban's status, next to the bulk versions below.

		changed_by: a label from approver() or 'system: ...'. It is also kept as approved_by when this takes the ban out
		of review; the first decision stands until the ban goes back to pending.
		Returns the ban as it is now, or None when it does not exist or was lifted. Setting the status it already has
		changes nothing and adds no history."""
		if status not in STATUSES :
			raise ValueError(f"Unknown ban status: {status}")
		ban_id = getattr(ban_id, "ban_id", ban_id)
		with self.createsession() as session :
			# Locked, so that two changes at once each record the status they really replaced.
			ban = session.get(Bans, ban_id, with_for_update=True)
			if ban is None :
				logging.error(f"Ban {ban_id} not found.")
				return None
			old = ban.status
			if old == LIFTED and status != LIFTED :
				logging.info(f"Ban {ban_id} was lifted; its status stays that way.")
				return None
			if old != status :
				self._apply(ban, status, changed_by)
				self._record(session, ban_id, old, status, changed_by, reason_code, at=ban.status_changed_at)
				logging.info(f"Ban {ban_id}: {old} -> {status} ({reason_code})")
			self.commit(session)
		if status not in SHARED :
			# /user checkall reads the cache, not the database, and it is only rebuilt on the full ban sweep. Without this
			# a ban that is no longer shared keeps being reported until then.
			self.drop_from_cache(ban)
		return self.get(ban_id, override=True)

	# ============================================================
	def _apply(self, ban: Bans, status: str, changed_by: str | None) -> None :
		old, now = ban.status, datetime.now(tz=timezone.utc)
		ban.status, ban.status_changed_at, ban.updated_at = status, now, datetime.now()
		for flag, value in ban_status.legacy_flags(status, ban.approved, ban.verified).items() :
			setattr(ban, flag, value)
		if status == LIFTED :
			ban.deleted_at = datetime.now()
		elif status == PENDING :
			ban.approved_by = ban.approved_at = None
		elif old == PENDING or (old in EVIDENCE_REQUESTED and status not in EVIDENCE_REQUESTED) \
				or (status in SHARED and status != UNAUDITED and ban.approved_by is None) :
			ban.approved_by = self._approved_by_or_unknown(changed_by, ban.ban_id)
			ban.approved_at = now

	# ============================================================
	@staticmethod
	def _previous_status(session, ban_id: int) -> str :
		"""What a concealed ban was before it was concealed; PENDING when it never was anything else."""
		return session.scalar(select(BanStatusHistory.old_status)
		                      .where(BanStatusHistory.ban_id == ban_id, BanStatusHistory.old_status.in_(RESTORABLE),
		                             BanStatusHistory.new_status.in_(CONCEALED))
		                      .order_by(BanStatusHistory.id.desc()).limit(1)) or PENDING

	# ============================================================
	def previous_status(self, ban_id: int) -> str :
		with self.createsession() as session :
			return self._previous_status(session, ban_id)

	# ============================================================
	def unhide(self, ban_id: int, changed_by: str | None = None) -> Type[Bans] | None :
		"""Gives a concealed ban the status it had before; a ban that isn't concealed keeps the one it has. A ban that was
		never approved goes back to pending, so this never shares a ban nobody decided on. None: not found or lifted."""
		ban = self.get(ban_id, override=True)
		if ban is None or ban.status == LIFTED :
			return None
		if ban.status not in CONCEALED :
			return ban
		return self.set_status(ban_id, self.previous_status(ban_id), changed_by, ban_status.UNHIDDEN)

	# ============================================================
	def get_history(self, ban_id: int) -> list[BanStatusHistory] :
		with self.createsession() as session :
			return list(session.scalars(select(BanStatusHistory).where(BanStatusHistory.ban_id == ban_id)
			                            .order_by(BanStatusHistory.id)).all())

	# ============================================================
	def in_review(self, ban: Bans | Type[Bans]) -> bool :
		"""True when staff can decide on this ban in the review queue: it is pending, or disputed with evidence from its
		server. Anything else was already handled, or waits for the server."""
		if ban.status == PENDING :
			return True
		if ban.status != DISPUTED :
			return False
		with self.createsession() as session :
			return session.scalar(select(Bans.ban_id).where(Bans.ban_id == ban.ban_id, DISPUTED_IN_REVIEW)) is not None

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
				Bans.status.in_(RESTORABLE),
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
				     Bans.status.in_(SHARED),
				     Servers.deleted_at.is_(None),
				     Servers.hidden.is_(False),
				     Servers.active.is_(True))).all()

	# ============================================================
	def get_appealable(self, user_id) :
		"""The bans a user can appeal: every live ban in a server BanWatch is still in, hidden or not.
		The status only decides whether other servers see the ban; the user is banned either way, until it is lifted."""
		with self.createsession() as session :
			return session.query(Bans).options(joinedload(Bans.guild)).join(Servers).filter(
				and_(Bans.uid == user_id,
				     Bans.status != LIFTED,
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
				     Bans.status.in_(SHARED),
				     Servers.deleted_at.is_(None),
				     Servers.hidden.is_(False),
				     Servers.active.is_(True))).count()

	# ============================================================
	def get_all(self, override=False) :
		with self.createsession() as session :
			if override :
				return session.scalars(Select(Bans).options(joinedload(Bans.guild))).all()
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
					and_(Bans.status.in_(SHARED), Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).all()

	# ============================================================
	def get_audit(self, override=False) :
		"""The bans /staff audit_bans runs through the checker: the unaudited ones, and approved ones that were never
		broadcast."""
		with self.createsession() as session :
			if override :
				return session.scalars(
					Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
						and_(Bans.status.in_(RESTORABLE),
						     Servers.deleted_at.is_(None),
						     Servers.hidden.is_(False)))).all()
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.guild)).where(
					and_(or_(Bans.status == UNAUDITED, and_(Bans.status == APPROVED, Bans.message.is_(None))),
					     Servers.deleted_at.is_(None),
					     Servers.active.is_(True),
					     Servers.hidden.is_(False)))).all()

	# ============================================================
	def get_all_pending(self) :
		"""The staff review queue: every pending ban, and the disputed ones whose server added evidence."""
		with self.createsession() as session :
			return session.scalars(
				Select(Bans).join(Servers).options(joinedload(Bans.proof)).where(
					and_(or_(Bans.status == PENDING, DISPUTED_IN_REVIEW), Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).unique().all()

	# ============================================================
	def count(self, result_type="all", server_id = None) :
		"""How many bans there are, of one kind or in total, optionally for one server.

		:param result_type: a status, or one of "available" (not concealed or lifted), "concealed", "prebanwatch", "all".
		"""
		conditions = {
			"available"   : [Bans.status.in_(RESTORABLE)],
			"concealed"   : [Bans.status.in_(CONCEALED)],
			"prebanwatch" : [Bans.message.is_(None), Bans.status.in_(RESTORABLE)],
			"all"         : [],
		}
		result_type = result_type.lower()
		where = [Bans.status == result_type] if result_type in STATUSES else conditions[result_type]
		if server_id :
			where = [*where, Bans.gid == server_id]
		with self.createsession() as session :
			return session.scalar(select(func.count(Bans.ban_id)).where(*where)) or 0

	# ============================================================
	def delete_soft(self, ban_id: int, changed_by: str | None = None) -> bool :
		"""Marks a ban as lifted, whatever its status or server: a ban that is gone from Discord is gone here too. The
		record is purged 30 days later (modules/databasetasks.py)."""
		ban = self.get(ban_id, override=True)
		if not ban or ban.status == LIFTED or not self.set_status(ban_id, LIFTED, changed_by, ban_status.UNBANNED) :
			logging.info(f"Ban {ban_id} not found or already removed, skipping.")
			return False
		logging.info(f"Ban soft removed {ban_id}.")
		return True

	# ============================================================
	def _set_status_bulk(self, ban_ids: list[int], status: str, from_statuses: tuple, changed_by: str | None,
	                     reason_code: str, chunk_size: int = 500) -> int :
		"""set_status() for many bans, with a few statements per chunk instead of several per ban. Only touches bans in one
		of from_statuses. Does not touch the lookup cache or approved_by. Returns how many changed."""
		changed = 0
		for start in range(0, len(ban_ids), chunk_size) :
			with self.createsession() as session :
				rows = session.execute(select(Bans.ban_id, Bans.status)
				                       .where(Bans.ban_id.in_(ban_ids[start :start + chunk_size]),
				                              Bans.status.in_(from_statuses)).with_for_update()).all()
				if not rows :
					continue
				now = datetime.now(tz=timezone.utc)
				values = {"status" : status, "status_changed_at" : now, "updated_at" : datetime.now()}
				values.update({"deleted_at" : datetime.now()} if status == LIFTED else {"hidden" : True})
				session.execute(update(Bans).where(Bans.ban_id.in_([row.ban_id for row in rows])).values(**values))
				session.add_all([BanStatusHistory(ban_id=row.ban_id, old_status=row.status, new_status=status,
				                                  changed_by=changed_by, source=ban_status.BOT, reason_code=reason_code,
				                                  changed_at=now) for row in rows])
				self.commit(session)
				changed += len(rows)
		return changed

	# ============================================================
	def delete_soft_bulk(self, ban_ids: list[int], chunk_size: int = 500) -> int :
		"""delete_soft() for many bans at once: the reconciliation sweep can flag thousands of stale bans per guild.

		:return: number of bans actually lifted.
		"""
		removed = self._set_status_bulk(ban_ids, LIFTED, tuple(s for s in STATUSES if s != LIFTED), ban_status.SWEEP,
		                                ban_status.UNBANNED, chunk_size)
		logging.info(f"Bulk soft-removed {removed}/{len(ban_ids)} bans.")
		return removed

	# ============================================================
	def hide_bulk(self, ban_ids: list[int], chunk_size: int = 500, changed_by: str | None = None) -> int :
		"""Hides many bans at once, for /staff hide_flagged and the like. This does not touch the lookup cache: the caller
		has the uids and drops them with drop_from_cache().

		:return: number of bans actually hidden (bans that were already concealed are not counted).
		"""
		hidden = self._set_status_bulk(ban_ids, HIDDEN, RESTORABLE, changed_by, ban_status.HIDDEN_BY_RULE, chunk_size)
		logging.info(f"Bulk hid {hidden}/{len(ban_ids)} bans.")
		return hidden

	# ============================================================
	def get_prebanwatch(self, guild_id: int) -> list :
		"""A server's visible or pending bans that came from the import of its existing ban list, as rows: ban_id, uid,
		created_at, and has_copies (BanWatch posted it somewhere: in other servers or in its staff channels). See
		classes/ban/prebanwatch.py.

		Imported means the sweep approved or added it. The history starts in December 2026 and approved_by in November
		2026; for a ban from before the history, no broadcast message means pre-BanWatch, as in the lookup. An import that
		was broadcast before approved_by existed can't be told from a ban the server shared itself, and is left out."""
		added = select(BanStatusHistory.id).where(BanStatusHistory.ban_id == Bans.ban_id,
		                                          BanStatusHistory.old_status.is_(None))
		has_copies = or_(Bans.message.is_not(None),
		                 select(BanMessages.id).where(BanMessages.ban_id == Bans.ban_id).exists(),
		                 select(StaffChannelMessages.id).where(StaffChannelMessages.ban_id == Bans.ban_id).exists())
		with self.createsession() as session :
			return session.execute(
				select(Bans.ban_id, Bans.uid, Bans.created_at, has_copies.label("has_copies"))
				.where(Bans.gid == guild_id, Bans.status.in_(RESTORABLE),
				       or_(Bans.status == UNAUDITED, Bans.approved_by == ban_status.SWEEP,
				           added.where(BanStatusHistory.changed_by == ban_status.SWEEP).exists(),
				           and_(Bans.message.is_(None), ~added.exists())))).all()

	# ============================================================
	def get_flagged(self, guild_id: int, reason_code: str) -> list[int] :
		"""The server's visible or pending bans that have a suppression with this code: their removal has not finished."""
		with self.createsession() as session :
			return list(session.scalars(
				select(Bans.ban_id).join(BanSuppressions, BanSuppressions.ban_id == Bans.ban_id)
				.where(Bans.gid == guild_id, Bans.status.in_(RESTORABLE), BanSuppressions.reason_code == reason_code)))

	# ============================================================
	def delete_permanent_bulk(self, ban_ids: list[int], reason: str, chunk_size: int = 200) -> int :
		"""delete_permanent() for many visible or pending bans. The caller drops them from the lookup cache and makes sure
		no posted copies are left behind. Returns how many were deleted."""
		deleted = 0
		for start in range(0, len(ban_ids), chunk_size) :
			with self.createsession() as session :
				bans = session.scalars(select(Bans).where(Bans.ban_id.in_(ban_ids[start :start + chunk_size]),
				                                          Bans.status.in_(RESTORABLE))).all()
				for ban in bans :
					session.delete(ban)
				self.commit(session)
				deleted += len(bans)
		logging.info(f"Permanently removed {deleted}/{len(ban_ids)} bans ({reason})")
		return deleted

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
	           message: int = None,
	           reason: str = None,
	           edited: datetime = None,
	           edited_by: str = None,
	           date_override: str = None,
	           override: bool = True,
	           minor_status: str = None
	           ) -> bool | Bans | type[Bans] :
		"""Changes a ban's fields. Not its status: that goes through set_status(), which keeps the history.
		minor_status: MINOR_AGE or MINOR_SERIOUS (minors policy). A reason changed to AGE_REASON marks an age ban."""
		with self.createsession() as session :

			# Callers hand us either a ban id or a Bans object that an earlier - by now closed -
			# session loaded. Writing to a detached instance is silently discarded on commit, which
			# is how hide actions once ended up doing nothing at all. Always re-load the row in THIS session so the values
			# below are actually written.
			ban_id = ban if isinstance(ban, int) else getattr(ban, 'ban_id', None)
			ban = self.get(ban_id, session, override=True) if ban_id is not None else None
			if not ban :
				logging.error(f"Ban {ban_id} not found.")
				return False
			updates = {
				'updated_at'    : datetime.now(),
				'message'       : message,
				'reason'        : reason,
				'edited'        : edited,
				'edited_by'     : edited_by,
				'date_override' : date_override,
				'gid'           : gid,
				'uid'           : uid,
				'minor_status'  : minor_status,
			}

			for field, value in updates.items() :
				if field == 'reason' and ban.edited and not override :
					continue
				if value is not None :
					setattr(ban, field, value)
			if reason == AGE_REASON and ban.reason == AGE_REASON and ban.minor_status is None :
				# Staff picked the catalogue's age reason: an age ban under the minors policy (DPIA risk 5.6).
				ban.minor_status = MINOR_AGE
			# Field names only: values include a new ban reason, which must not reach the logs (DPIA 5.8).
			changed = [field for field, value in updates.items() if value is not None and field != 'updated_at']
			logging.info(f"Updated {ban.ban_id}: {', '.join(changed)}")
			self.commit(session)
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
			return session.query(Bans).filter(Bans.status == LIFTED).all()

	# ============================================================
	def get_approved_messages(self, guild_id: int | None = None) -> list[tuple[int, int | None]] :
		"""(ban_id, approved-channel message id) of every ban record, or of those of one server, lifted ones included."""
		query = select(Bans.ban_id, Bans.message)
		if guild_id is not None :
			query = query.where(Bans.gid == guild_id)
		with self.createsession() as session :
			return [tuple(row) for row in session.execute(query)]

	# ============================================================
	def get_retention_rows(self) -> list :
		"""Every ban that is not lifted, as plain rows with what the retention rules need (classes/ban/retention.py):
		ban_id, uid, gid, created_at, status, status_changed_at, renewed_at, message, minor_status, and previous_status
		(what a ban hidden for an evidence request was before; None for the others)."""
		earlier = (select(BanStatusHistory.old_status)
		           .where(BanStatusHistory.ban_id == Bans.ban_id, BanStatusHistory.old_status.in_(RESTORABLE),
		                  BanStatusHistory.new_status.in_(CONCEALED))
		           .order_by(BanStatusHistory.id.desc()).limit(1).correlate(Bans).scalar_subquery())
		with self.createsession() as session :
			return session.execute(select(Bans.ban_id, Bans.uid, Bans.gid, Bans.created_at, Bans.status,
			                              Bans.status_changed_at, Bans.renewed_at, Bans.message, Bans.minor_status,
			                              case((Bans.status.in_(EVIDENCE_REQUESTED), earlier)).label("previous_status"))
			                       .where(Bans.status != LIFTED)).all()

	# ============================================================
	def renew(self, ban_id: int, renewed_by: str, reason: str) -> str | None :
		"""Renews a ban's retention period, once: a verified adult ban (+5 years) or a minor's serious-harm record
		(+2 years). Age bans are never renewed. Returns None on success, or why it was refused."""
		with self.createsession() as session :
			ban = self.get(ban_id, session, override=True)
			if ban is None or ban.status == LIFTED :
				return "ban not found"
			if ban.minor_status == MINOR_AGE :
				return "age bans cannot be renewed"
			if ban.status != VERIFIED :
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

		The same servers as get_all_pending(), but without the disputed bans: those are decided one by one, together
		with their report.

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
					and_(Bans.status == PENDING,
					     Bans.reason.ilike(f"%{escaped}%", escape="!"),
					     Servers.deleted_at.is_(None),
					     Servers.hidden.is_(False)))).unique().all()

	#	=== Statistics ===

	# ============================================================
	def status_statistic(self, guild_id: int = None) -> dict[str, int] :
		"""How many bans have each status, by its label. Statuses without bans are left out."""
		query = select(Bans.status, func.count(Bans.ban_id)).group_by(Bans.status)
		if guild_id :
			query = query.where(Bans.gid == guild_id)
		with self.createsession() as session :
			counts = dict(session.execute(query).all())
		return {ban_status.LABELS[status] : counts[status] for status in STATUSES if counts.get(status)}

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
