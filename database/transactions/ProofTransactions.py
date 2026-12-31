"""Evidence and who may see it.

Proof.status holds one mark per piece of evidence:

  pending       waiting for Banwatch staff;
  public        every server that can see the ban;
  confidential  the server that made the ban;
  hidden        Banwatch staff only;
  removal       its server or staff want it gone: hidden from other servers until staff delete or re-mark it.

Banwatch staff see every piece. The server that made the ban sees all but the hidden ones.
"""
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import Select, and_, delete, func, not_, or_, update
from sqlalchemy.orm import joinedload
from sqlalchemy.util import to_list

from database.current import Bans, Proof, Servers
from database.transactions.DatabaseController import DatabaseTransactions
from resources.bans.ban_status import LIFTED, SHARED


PENDING = "pending"
PUBLIC = "public"
CONFIDENTIAL = "confidential"
HIDDEN = "hidden"
REMOVAL = "removal"

# The marks staff give after checking a piece. A ban needs one of these before it can be verified.
APPROVED = (PUBLIC, CONFIDENTIAL, HIDDEN)
# The marks that wait for a staff decision.
WAITING = (PENDING, REMOVAL)


class ProofTransactions(DatabaseTransactions) :


	def exists(self, ban_id: int) :
		with self.createsession() as session :

			return session.scalar(Select(Proof).where(Proof.ban_id == ban_id))

	# ============================================================
	def add(self, ban_id: int, user_id: int, proof: str, attachments: list[str], submitted_by: int | None = None,
	        stored_message_id: int | None = None, status: str = PENDING) -> Proof | bool :
		"""Stores evidence, waiting for staff approval unless a status is given."""
		with self.createsession() as session :

			logging.info(f"Adding proof for {ban_id} with {proof} and {len(attachments)} attachments")
			proof = Proof(ban_id=ban_id, uid=user_id, proof=proof, attachments=json.dumps(attachments), status=status,
			              submitted_by=submitted_by, stored_message_id=stored_message_id)
			session.add(proof)
			self.commit(session)
			return proof

	# ============================================================
	def get(self, ban_id: str | int = None, user_id: int = None, staff: bool = False,
	        guild_id: int | None = None) -> list | None :
		"""Evidence for a ban or a user. Pass staff=True only for Banwatch staff, never for server moderators:
		staff see every entry.

		Everyone else (server moderators) sees public evidence (see the module docstring), and only where the ban
		itself is shown to other servers, the same rule as the lookup (BanTransactions.get_all_user): approved
		or verified, from a server that is not hidden, removed or inactive. guild_id is the asking
		server: it also sees the evidence of its own bans while they are hidden or still waiting for review, whatever
		its mark except "hidden", so it can manage its own proof, but not once the ban is lifted (unbanned or
		removed).

		Evidence of a ban about a minor (Bans.minor_status set) is shown to Banwatch staff only, the origin
		server included (minors policy, compliance/04-dpia.md risk 5.6)."""
		with self.createsession() as session :

			if isinstance(ban_id, str) :
				ban_id = int(ban_id)
			query = Select(Proof).join(Bans).options(joinedload(Proof.ban))
			query = query.where(Proof.uid == user_id) if user_id else query.where(Proof.ban_id == ban_id)
			if not staff :
				query = query.join(Servers, Servers.id == Bans.gid).where(Bans.minor_status.is_(None),
				                                                         self._visible_to(guild_id))
			return to_list(session.scalars(query).all())

	# ============================================================
	@staticmethod
	def _ban_shared() :
		"""Bans that other servers may see at all, whatever the mark of their evidence."""
		return and_(Bans.status.in_(SHARED),
		            Servers.deleted_at.is_(None),
		            Servers.hidden.is_(False),
		            Servers.active.is_(True))

	# ============================================================
	@staticmethod
	def _visible_to(guild_id: int | None) :
		"""Which evidence a server may see: public evidence of bans shared with other servers, plus everything staff
		did not hide on its own live bans."""
		shared = and_(Proof.status == PUBLIC, ProofTransactions._ban_shared())
		if guild_id is None :
			return shared
		return or_(shared, and_(Bans.gid == guild_id, Bans.status != LIFTED, Proof.status != HIDDEN))

	# ============================================================
	def count(self, ban_id: str | int = None, user_id: int = None):
		with self.createsession() as session :

			if isinstance(ban_id, str) :
				ban_id = int(ban_id)
			if user_id :
				return session.query(Proof).where(Proof.uid == user_id).count()
			return session.query(Proof).where(Proof.ban_id == ban_id).count()

	# ============================================================
	def get_one(self, proof_id: int) -> Proof | None :
		"""One piece of evidence with its ban, whatever its mark. For staff paths and the bot itself."""
		with self.createsession() as session :
			return session.scalar(Select(Proof).options(joinedload(Proof.ban)).where(Proof.id == proof_id))

	# ============================================================
	def get_waiting(self) -> list[int] :
		"""The ids of all evidence that waits for a staff decision, oldest first. Not that of lifted bans, which is
		deleted with them."""
		with self.createsession() as session :
			return list(session.scalars(Select(Proof.id).join(Bans).where(Proof.status.in_(WAITING), Bans.status != LIFTED)
			                            .order_by(Proof.id)).all())

	# ============================================================
	def is_shared(self, proof_id: int) -> bool :
		"""True when other servers may see this evidence now: public, of a shared ban, and not about a minor."""
		with self.createsession() as session :
			return session.scalar(Select(Proof.id).join(Bans).join(Servers, Servers.id == Bans.gid)
			                      .where(Proof.id == proof_id, Bans.minor_status.is_(None),
			                             self._visible_to(None))) is not None

	# ============================================================
	def _to_clear(self) :
		"""Evidence that may still be in its ban's thread while other servers may not see it: recorded copies, and
		evidence from before copies were recorded. Of the latter only when the whole ban is not shared, because its copies
		can't be told apart from those of the ban's other evidence."""
		ban_shared = and_(self._ban_shared(), Bans.minor_status.is_(None))
		recorded = and_(Proof.thread_messages.is_not(None), Proof.thread_messages != "[]",
		                or_(Proof.status != PUBLIC, not_(ban_shared)))
		unrecorded = and_(Proof.thread_messages.is_(None), Proof.submitted_by.is_(None), Bans.message.is_not(None),
		                  not_(ban_shared))
		return or_(recorded, unrecorded)

	# ============================================================
	def get_bans_to_clear(self, limit: int, skip: list[int] = ()) -> list[int] :
		"""Bans with evidence for evidencereview.clear_unshared(), newest changes first."""
		with self.createsession() as session :
			return list(session.scalars(
				Select(Bans.ban_id).join(Proof, Proof.ban_id == Bans.ban_id).join(Servers, Servers.id == Bans.gid)
				.where(self._to_clear(), Bans.ban_id.not_in(skip)).group_by(Bans.ban_id, Bans.updated_at)
				.order_by(Bans.updated_at.desc()).limit(limit)).all())

	# ============================================================
	def get_to_clear(self, ban_id: int) -> list[Proof] :
		with self.createsession() as session :
			return list(session.scalars(
				Select(Proof).join(Bans).join(Servers, Servers.id == Bans.gid).options(joinedload(Proof.ban))
				.where(Proof.ban_id == ban_id, self._to_clear())).all())

	# ============================================================
	def count_approved(self, ban_id: int) -> int :
		"""How many pieces staff checked and kept, for the rule that a verified ban needs reviewed evidence."""
		with self.createsession() as session :
			return session.scalar(Select(func.count()).select_from(Proof)
			                      .where(Proof.ban_id == int(ban_id), Proof.status.in_(APPROVED)))

	# ============================================================
	def mark(self, proof_id: int, status: str, staff_id: int, expected: str) -> bool :
		"""Records a staff decision. `expected` is the mark the staff member was looking at: False when the evidence
		is gone or has another mark by now, so two decisions can't silently overwrite each other."""
		if status not in APPROVED :
			raise ValueError(f"{status} is not a mark staff can give")
		return self._change(proof_id, expected, status=status, reviewed_by=staff_id,
		                    reviewed_at=datetime.now(tz=timezone.utc), removal_requested_by=None,
		                    removal_requested_at=None)

	# ============================================================
	def request_removal(self, proof_id: int, user_id: int, expected: str) -> bool :
		"""Marks evidence for removal, which hides it from other servers. Same `expected` rule as mark()."""
		return self._change(proof_id, expected, status=REMOVAL, removal_requested_by=user_id,
		                    removal_requested_at=datetime.now(tz=timezone.utc))

	# ============================================================
	def _change(self, proof_id: int, expected: str, **values) -> bool :
		with self.createsession() as session :
			result = session.execute(update(Proof).where(Proof.id == proof_id, Proof.status == expected).values(**values))
			self.commit(session)
			return result.rowcount == 1

	# ============================================================
	def set_messages(self, proof_id: int, **values) -> None :
		"""Records where Discord holds copies: review_message_id, or thread_messages as [[thread id, message id], ...].
		An empty list is stored too: it says that the thread has no copy, where NULL says that nothing was recorded."""
		if "thread_messages" in values :
			values["thread_messages"] = json.dumps(values["thread_messages"])
		with self.createsession() as session :
			session.execute(update(Proof).where(Proof.id == proof_id).values(**values))
			self.commit(session)

	# ============================================================
	def replace_attachment(self, proof_id: int, part: str, link: str) -> bool :
		"""Replaces the attachment link that contains `part`. False when the evidence or that link is gone."""
		with self.createsession() as session :
			proof = session.scalar(Select(Proof).where(Proof.id == proof_id).with_for_update())
			links = proof.get_attachments() if proof else []
			if not any(part in old for old in links) :
				return False
			proof.attachments = json.dumps([link if part in old else old for old in links])
			self.commit(session)
			return True

	# ============================================================
	def delete_expected(self, proof_id: int, expected: str) -> bool :
		"""Deletes evidence that still has the mark the staff member was looking at."""
		with self.createsession() as session :
			result = session.execute(delete(Proof).where(Proof.id == proof_id, Proof.status == expected))
			self.commit(session)
			return result.rowcount == 1

	# ============================================================
	def delete(self, proof_id: int) -> bool :
		with self.createsession() as session :

			entry: Proof = session.scalar(Select(Proof).where(Proof.id == proof_id))
			if entry is None :
				return False
			logging.info(f"Deleting evidence {proof_id} from {entry.ban_id}")
			if not entry :
				return False
			session.delete(entry)
			self.commit(session)
			return True

	# ============================================================
	def get_for_audit(self) -> list[tuple[int, int, str, str, int | None]] :
		"""(proof id, ban id, evidence text, attachments json, the ban's approved-message id) for every evidence
		entry, for /staff audit_evidence (classes/evidenceaudit.py). Plain columns: it reads the whole table."""
		with self.createsession() as session :
			rows = session.execute(Select(Proof.id, Proof.ban_id, Proof.proof, Proof.attachments, Bans.message)
			                       .join(Bans, Bans.ban_id == Proof.ban_id)).all()
			return [tuple(row) for row in rows]
