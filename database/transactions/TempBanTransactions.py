from datetime import datetime

from sqlalchemy import delete, select

from database.current import TempBans
from database.transactions.DatabaseController import DatabaseTransactions


class TempBanTransactions(DatabaseTransactions) :

	# ============================================================
	def add(self, user_id: int, guild_id: int, expires_at: datetime) -> None :
		"""One row per user and server; a new temporary ban replaces an old one."""
		with self.createsession() as session :
			session.execute(delete(TempBans).where(TempBans.user_id == user_id, TempBans.guild_id == guild_id))
			session.add(TempBans(user_id=user_id, guild_id=guild_id, expires_at=expires_at))
			self.commit(session)

	# ============================================================
	def remove(self, user_id: int, guild_id: int) -> bool :
		"""Returns whether there was a temporary ban."""
		with self.createsession() as session :
			result = session.execute(delete(TempBans).where(TempBans.user_id == user_id, TempBans.guild_id == guild_id))
			self.commit(session)
			return result.rowcount > 0

	# ============================================================
	def expired(self, now: datetime) -> list[TempBans] :
		with self.createsession() as session :
			return list(session.scalars(select(TempBans).where(TempBans.expires_at <= now).order_by(TempBans.expires_at)).all())
