"""Stored /appeal reports (database.current.BanReports).

A report is written when it is submitted (modules/Appeals.py) and closed by BanWatch staff with the "Close report"
button on the staff-channel post (view/buttons/reportbuttons.py), which records the outcome, who closed it and when.
Rows are deleted together with their ban record; nothing here deletes them on its own.
"""
from datetime import datetime, timezone

from sqlalchemy import Select

from database.current import BanReports
from database.transactions.DatabaseController import DatabaseTransactions

OPEN = "open"
HANDLED = "handled"

# Outcome value: the label staff pick from and that the export and the staff channel show.
OUTCOMES = {
	"no_action"   : "No action: the ban stays as it is",
	"ban_edited"  : "Ban edited (reason or details corrected)",
	"ban_hidden"  : "Ban hidden from other servers",
	"ban_revoked" : "Ban revoked or removed from BanWatch",
	"ban_lifted"  : "The server lifted the ban",
}


class BanReportTransactions(DatabaseTransactions) :
	"""Adds, reads and closes stored ban reports."""

	# ============================================================
	def add(self, ban_id: int, reporter_id: int, guild_id: int, reason: str) -> BanReports :
		with self.createsession() as session :
			report = BanReports(ban_id=ban_id, reporter_id=reporter_id, guild_id=guild_id, reason=reason or "",
			                    status=OPEN, created_at=datetime.now(tz=timezone.utc))
			session.add(report)
			self.commit(session)
			return report

	# ============================================================
	def set_message(self, report_id: int, message_id: int) -> None :
		"""Records the staff-channel post of the report, once it is sent."""
		with self.createsession() as session :
			report = session.get(BanReports, report_id)
			if report is None :
				return
			report.message_id = message_id
			self.commit(session)

	# ============================================================
	def get(self, report_id: int) -> BanReports | None :
		with self.createsession() as session :
			return session.get(BanReports, report_id)

	# ============================================================
	def get_by_ban(self, ban_id: int) -> list[BanReports] :
		with self.createsession() as session :
			return list(session.scalars(Select(BanReports).where(BanReports.ban_id == ban_id)
			                            .order_by(BanReports.created_at, BanReports.id)).all())

	# ============================================================
	def find(self, ban_id: int, message_id: int | None = None) -> BanReports | None :
		"""The report a staff-channel post belongs to: the one posted as that message, otherwise the newest open
		report about the ban (a reply relayed from the reporter's DMs is a new post), otherwise the newest one."""
		with self.createsession() as session :
			if message_id is not None :
				report = session.scalar(Select(BanReports).where(BanReports.ban_id == ban_id,
				                                                 BanReports.message_id == message_id))
				if report is not None :
					return report
			newest = Select(BanReports).where(BanReports.ban_id == ban_id).order_by(BanReports.created_at.desc(),
			                                                                         BanReports.id.desc())
			return session.scalar(newest.where(BanReports.status == OPEN)) or session.scalar(newest)

	# ============================================================
	def close(self, report_id: int, outcome: str, handled_by: int) -> BanReports | None :
		"""Marks a report handled with its outcome, by whom and when (UTC). Closing it again replaces the outcome:
		staff can correct a mistake, and the row says who closed it last."""
		if outcome not in OUTCOMES :
			raise ValueError(f"Unknown report outcome: {outcome}")
		with self.createsession() as session :
			report = session.get(BanReports, report_id)
			if report is None :
				return None
			report.status = HANDLED
			report.outcome = outcome
			report.handled_by = handled_by
			report.handled_at = datetime.now(tz=timezone.utc)
			self.commit(session)
			return report
