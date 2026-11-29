import json
import logging

from sqlalchemy import Select
from sqlalchemy.orm import joinedload
from sqlalchemy.util import to_list

from database.current import Bans, Proof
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
	def get(self, ban_id: str | int = None, user_id: int = None) -> list | None :
		with self.createsession() as session :

			if isinstance(ban_id, str) :
				ban_id = int(ban_id)
			if user_id :
				return to_list(session.scalars(Select(Proof).join(Bans).options(joinedload(Proof.ban)).where(Proof.uid == user_id)).all())
			return to_list(session.scalars(Select(Proof).join(Bans).options(joinedload(Proof.ban)).where(Proof.ban_id == ban_id)).all())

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
