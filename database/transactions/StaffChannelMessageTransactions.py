from datetime import datetime

from sqlalchemy import Select, delete

from database.current import StaffChannelMessages
from database.transactions.DatabaseController import DatabaseTransactions


class StaffChannelMessageTransactions(DatabaseTransactions) :
	"""Banwatch's staff-channel posts per ban; see classes/staffcopies.py."""

	# ============================================================
	def add(self, ban_id: int, channel_id: int, message_id: int) -> None :
		with self.createsession() as session :
			if session.scalar(Select(StaffChannelMessages).where(StaffChannelMessages.message_id == message_id)) :
				return
			session.add(StaffChannelMessages(ban_id=ban_id, channel_id=channel_id, message_id=message_id))
			self.commit(session)

	# ============================================================
	def get_by_ban_id(self, ban_id: int) -> list[StaffChannelMessages] :
		with self.createsession() as session :
			return list(session.scalars(Select(StaffChannelMessages).where(StaffChannelMessages.ban_id == ban_id)).all())

	# ============================================================
	def delete_by_ban_id(self, ban_id: int) -> int :
		with self.createsession() as session :
			result = session.execute(delete(StaffChannelMessages).where(StaffChannelMessages.ban_id == ban_id))
			self.commit(session)
			return result.rowcount

	# ============================================================
	def delete_older_than(self, channel_id: int, cutoff: datetime) -> int :
		"""Drops the rows for messages the age purge has removed from a channel."""
		with self.createsession() as session :
			result = session.execute(delete(StaffChannelMessages).where(
				StaffChannelMessages.channel_id == channel_id, StaffChannelMessages.created_at < cutoff))
			self.commit(session)
			return result.rowcount
