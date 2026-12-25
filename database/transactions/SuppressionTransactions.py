from sqlalchemy import Select, delete, func, update

from database.current import BanSuppressions
from database.transactions.DatabaseController import DatabaseTransactions


class SuppressionTransactions(DatabaseTransactions) :
	"""Removed bans the sweep must not re-import; see classes/ban/retention.py and prebanwatch.py."""

	# ============================================================
	def add(self, ban_id: int, guild_id: int, reason_code: str) -> None :
		with self.createsession() as session :
			row = session.scalar(Select(BanSuppressions).where(BanSuppressions.ban_id == ban_id))
			if row is None :
				session.add(BanSuppressions(ban_id=ban_id, guild_id=guild_id, reason_code=reason_code))
			else :
				row.reason_code = reason_code
			self.commit(session)

	# ============================================================
	def add_bulk(self, ban_ids: list[int], guild_id: int, reason_code: str, chunk_size: int = 500) -> None :
		"""add() for many bans of one server."""
		for start in range(0, len(ban_ids), chunk_size) :
			chunk = ban_ids[start :start + chunk_size]
			with self.createsession() as session :
				known = set(session.scalars(Select(BanSuppressions.ban_id).where(BanSuppressions.ban_id.in_(chunk))))
				if known :
					session.execute(update(BanSuppressions).where(BanSuppressions.ban_id.in_(known))
					                .values(reason_code=reason_code))
				session.add_all([BanSuppressions(ban_id=ban_id, guild_id=guild_id, reason_code=reason_code)
				                 for ban_id in chunk if ban_id not in known])
				self.commit(session)

	# ============================================================
	def clear_reason(self, guild_id: int, reason_code: str) -> int :
		"""Clears the server's suppressions with this code, so the sweep imports those bans again. Returns how many."""
		with self.createsession() as session :
			result = session.execute(delete(BanSuppressions).where(BanSuppressions.guild_id == guild_id,
			                                                       BanSuppressions.reason_code == reason_code))
			self.commit(session)
			return result.rowcount

	# ============================================================
	def exists(self, ban_id: int) -> bool :
		with self.createsession() as session :
			return session.scalar(Select(BanSuppressions.id).where(BanSuppressions.ban_id == ban_id)) is not None

	# ============================================================
	def get_ids_for_guild(self, guild_id: int) -> set[int] :
		with self.createsession() as session :
			return set(session.scalars(Select(BanSuppressions.ban_id).where(BanSuppressions.guild_id == guild_id)))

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
		gone = self.get_ids_for_guild(guild_id) - set(still_banned)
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
