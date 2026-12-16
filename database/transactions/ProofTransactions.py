import json
import logging

from sqlalchemy import Select, and_, or_
from sqlalchemy.orm import joinedload
from sqlalchemy.util import to_list

from database.current import Bans, Proof, Servers
from database.transactions.DatabaseController import DatabaseTransactions


class ProofTransactions(DatabaseTransactions) :


	def exists(self, ban_id: int) :
		with self.createsession() as session :

			return session.scalar(Select(Proof).where(Proof.ban_id == ban_id))

	# ============================================================
	def add(self, ban_id: int, user_id: int, proof: str, attachments: list[str]) -> Proof | bool :
		with self.createsession() as session :

			logging.info(f"Adding proof for {ban_id} with {proof} and {len(attachments)} attachments")
			proof = Proof(ban_id=ban_id, uid=user_id, proof=proof, attachments=json.dumps(attachments))
			session.add(proof)
			self.commit(session)
			return proof

	# ============================================================
	def get(self, ban_id: str | int = None, user_id: int = None, staff: bool = False,
	        guild_id: int | None = None) -> list | None :
		"""Evidence for a ban or a user. Pass staff=True only for Banwatch staff, never for server moderators:
		staff see every entry.

		Everyone else (server moderators) sees evidence only where the ban itself is shown to other servers,
		the same rule as the lookup (BanTransactions.get_all_user): not hidden, approved, not soft-deleted, from a
		server that is not hidden, removed or inactive. guild_id is the asking server: it also sees the evidence
		of its own bans while they are hidden or still waiting for review, so it can manage its own proof, but
		not once the ban is soft-deleted (unbanned or removed).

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
	def _visible_to(guild_id: int | None) :
		"""Which bans' evidence a server may see: the bans shared with other servers, plus its own live ones."""
		shared = and_(Bans.deleted_at.is_(None),
		              Bans.hidden.is_(False),
		              Bans.approved.is_(True),
		              Servers.deleted_at.is_(None),
		              Servers.hidden.is_(False),
		              Servers.active.is_(True))
		if guild_id is None :
			return shared
		return or_(shared, and_(Bans.gid == guild_id, Bans.deleted_at.is_(None)))

	# ============================================================
	def count(self, ban_id: str | int = None, user_id: int = None):
		with self.createsession() as session :

			if isinstance(ban_id, str) :
				ban_id = int(ban_id)
			if user_id :
				return session.query(Proof).where(Proof.uid == user_id).count()
			return session.query(Proof).where(Proof.ban_id == ban_id).count()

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
