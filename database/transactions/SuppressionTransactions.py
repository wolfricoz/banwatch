from datetime import datetime

from sqlalchemy import Select, delete, func, update

from database.current import BanSuppressions, Bans
from database.transactions.DatabaseController import DatabaseTransactions

# reason_code of a ban that may be imported again. It suppresses nothing; the row only keeps the ban's original date.
RETURNING = "returning"


class SuppressionTransactions(DatabaseTransactions) :
	"""Removed bans the sweep must not re-import; see classes/ban/retention.py and prebanwatch.py."""

	# ============================================================
	def add(self, ban_id: int, guild_id: int, reason_code: str, original_created_at: datetime | None = None) -> None :
		"""original_created_at: see BanSuppressions. A row that exists already is replaced, its date included."""
		self.add_bulk({ban_id : original_created_at}, guild_id, reason_code)

	# ============================================================
	def add_bulk(self, bans: dict[int, datetime | None], guild_id: int, reason_code: str, chunk_size: int = 500) -> None :
		"""add() for many bans of one server: ban id to original_created_at."""
		ban_ids = list(bans)
		for start in range(0, len(ban_ids), chunk_size) :
			chunk = ban_ids[start :start + chunk_size]
			with self.createsession() as session :
				known = {row.ban_id : row for row in
				         session.scalars(Select(BanSuppressions).where(BanSuppressions.ban_id.in_(chunk)))}
				for ban_id in chunk :
					row = known.get(ban_id)
					if row is None :
						session.add(BanSuppressions(ban_id=ban_id, guild_id=guild_id, reason_code=reason_code,
						                            original_created_at=bans[ban_id]))
					else :
						row.reason_code = reason_code
						row.original_created_at = bans[ban_id]
				self.commit(session)

	# ============================================================
	def mark_returning(self, guild_id: int, reason_code: str) -> int :
		"""Turns the server's suppressions with this code into RETURNING ones: the sweep may import those bans again, and
		BanTransactions.add() then takes the date and deletes the row. Rows of bans that were not removed yet go at once.
		Returns how many bans can come back because of this call."""
		stored = Select(Bans.ban_id).where(Bans.gid == guild_id)
		with self.createsession() as session :
			session.execute(delete(BanSuppressions).where(BanSuppressions.guild_id == guild_id,
			                                              BanSuppressions.reason_code.in_((reason_code, RETURNING)),
			                                              BanSuppressions.ban_id.in_(stored))
			                .execution_options(synchronize_session=False))
			result = session.execute(update(BanSuppressions).where(BanSuppressions.guild_id == guild_id,
			                                                       BanSuppressions.reason_code == reason_code)
			                         .values(reason_code=RETURNING))
			self.commit(session)
			return result.rowcount

	# ============================================================
	def exists(self, ban_id: int) -> bool :
		with self.createsession() as session :
			return session.scalar(Select(BanSuppressions.id).where(BanSuppressions.ban_id == ban_id)) is not None

	# ============================================================
	def get_ids_for_guild(self, guild_id: int, returning: bool = False) -> set[int] :
		"""The ban ids the sweep must skip. returning also includes the RETURNING rows, which it must not skip."""
		query = Select(BanSuppressions.ban_id).where(BanSuppressions.guild_id == guild_id)
		if not returning :
			query = query.where(BanSuppressions.reason_code != RETURNING)
		with self.createsession() as session :
			return set(session.scalars(query))

	# ============================================================
	def clear(self, ban_id: int) -> bool :
		"""The ban was lifted (or banned afresh): a future ban gets a new record. Returns whether a row went."""
		with self.createsession() as session :
			result = session.execute(delete(BanSuppressions).where(BanSuppressions.ban_id == ban_id))
			self.commit(session)
			return result.rowcount > 0

	# ============================================================
	def clear_missing(self, guild_id: int, still_banned: set[int]) -> int :
		"""Clears the guild's suppressions whose ban is no longer on its Discord ban list (lifted while the bot
		was not watching). still_banned: the ban ids the sweep saw. Returns how many were cleared."""
		gone = self.get_ids_for_guild(guild_id, returning=True) - set(still_banned)
		if not gone :
			return 0
		with self.createsession() as session :
			result = session.execute(delete(BanSuppressions).where(BanSuppressions.ban_id.in_(gone)))
			self.commit(session)
			return result.rowcount

	# ============================================================
	def count(self) -> int :
		with self.createsession() as session :
			return session.scalar(Select(func.count(BanSuppressions.id))) or 0
