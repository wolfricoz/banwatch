from sqlalchemy import Select, delete, func

from database.current import BanSuppressions
from database.transactions.DatabaseController import DatabaseTransactions


class SuppressionTransactions(DatabaseTransactions) :
	"""Bans removed by expiry or erasure that the sweep must not re-import; see classes/ban/retention.py."""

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
