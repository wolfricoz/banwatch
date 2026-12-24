"""Stored /appeal reports (database.current.BanReports).

A report is written when it is submitted (modules/Appeals.py). It is closed with an outcome by BanWatch staff ("Close
report", view/buttons/reportbuttons.py), by their decision on the ban after an evidence request, or automatically when
the server hides the ban itself; classes/banreports.py describes the states. handled_by is empty for the last one.
Rows are deleted together with their ban record; nothing here deletes them on its own.
"""
from datetime import datetime, timezone

from sqlalchemy import Select, update

from database.current import BanReports, Bans
from database.transactions.DatabaseController import DatabaseTransactions
from resources.bans.ban_status import LIFTED

# At most 16 characters (BanReports.status).
OPEN = "open"
WAITING = "waiting"
REVIEW = "review"
HANDLED = "handled"

# Outcome value: the label staff pick from and that the export and the staff channel show.
OUTCOMES = {
	"no_action"   : "No action: the ban stays as it is",
	"ban_edited"  : "Ban edited (reason or details corrected)",
	"ban_hidden"  : "Ban hidden from other servers",
	"ban_shared"  : "Evidence checked: the ban is shared again",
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
	def get_unhandled(self, ban_id: int) -> list[BanReports] :
		"""The reports about a ban that are not closed yet, oldest first."""
		return [report for report in self.get_by_ban(ban_id) if report.status != HANDLED]

	# ============================================================
	def get_all_unhandled(self) -> list[BanReports] :
		"""Every report that is not closed yet, oldest first, leaving out bans the server has lifted."""
		with self.createsession() as session :
			return list(session.scalars(Select(BanReports).join(Bans, Bans.ban_id == BanReports.ban_id)
			                            .where(BanReports.status != HANDLED, Bans.status != LIFTED)
			                            .order_by(BanReports.created_at, BanReports.id)).all())

	# ============================================================
	def set_status(self, report_ids: list[int], status: str) -> None :
		"""Moves reports to OPEN, WAITING or REVIEW; closing goes through close(). Waiting starts without a sent time:
		set_request_sent() adds it once the request reached the server."""
		values = {"status" : status}
		if status == WAITING :
			values["request_sent_at"] = None
		self._update(report_ids, values)

	# ============================================================
	def set_request_sent(self, report_ids: list[int], sent_at: datetime | None = None) -> None :
		self._update(report_ids, {"request_sent_at" : sent_at or datetime.now(tz=timezone.utc)})

	# ============================================================
	def _update(self, report_ids: list[int], values: dict) -> None :
		if not report_ids :
			return
		with self.createsession() as session :
			session.execute(update(BanReports).where(BanReports.id.in_(report_ids)).values(**values))
			self.commit(session)

	# ============================================================
	def find(self, ban_id: int, message_id: int | None = None) -> BanReports | None :
		"""The report a staff-channel post belongs to: the one posted as that message, otherwise the newest
		unhandled report about the ban (a reply relayed from the reporter's DMs is a new post), otherwise the newest."""
		with self.createsession() as session :
			if message_id is not None :
				report = session.scalar(Select(BanReports).where(BanReports.ban_id == ban_id,
				                                                 BanReports.message_id == message_id))
				if report is not None :
					return report
			newest = Select(BanReports).where(BanReports.ban_id == ban_id).order_by(BanReports.created_at.desc(),
			                                                                         BanReports.id.desc())
			return session.scalar(newest.where(BanReports.status != HANDLED)) or session.scalar(newest)

	# ============================================================
	def close(self, report_id: int, outcome: str, handled_by: int | None) -> BanReports | None :
		"""Marks a report handled with its outcome, by whom (None: automatically) and when (UTC).
		Closing it again replaces the outcome: staff can correct a mistake, and the row says who closed it last."""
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
