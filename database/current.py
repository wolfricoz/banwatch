import json
import os
from datetime import datetime, timezone
from typing import List

import pymysql
from dotenv import load_dotenv
from sqlalchemy import BigInteger, Boolean, DateTime, Enum, ForeignKey, String, Text, UniqueConstraint, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Relationship, close_all_sessions, mapped_column, relationship
from sqlalchemy.sql import func
from sqlalchemy_utils import create_database, database_exists

pymysql.install_as_MySQLdb()
load_dotenv('main.env')
if os.path.exists("main.env") is False :
	load_dotenv("tests/main.env")
DB = os.getenv('DB')

# Opening a connection per session blocked the bot, since most DB calls run on the event loop.
# pool_timeout is short so an exhausted pool fails fast instead of freezing the loop; pre_ping and recycle replace
# connections the server or a firewall closed while they sat idle.
pool_options = {"pool_size" : 32, "max_overflow" : 8, "pool_timeout" : 5, "pool_pre_ping" : True, "pool_recycle" : 1800}
engine = create_engine(f"{DB}", echo=False, isolation_level="READ COMMITTED", **pool_options)
if not database_exists(engine.url) :
	create_database(engine.url)


def _reset_pool_after_fork() :
	"""A forked worker (gunicorn --preload) must not reuse the parent's pooled sockets; close=False leaves them to the parent."""
	engine.dispose(close=False)


if hasattr(os, "register_at_fork") :  # POSIX only; Windows has no fork
	os.register_at_fork(after_in_child=_reset_pool_after_fork)


class Base(DeclarativeBase) :
	pass



class Timestamps:
	"""Adds the created_at and updated_at columns to the session."""
	created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=func.now())
	updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=func.now(), onupdate=func.now())

class Staff(Timestamps, Base) :
	__tablename__ = "staff"
	id: Mapped[int] = mapped_column(primary_key=True)
	uid: Mapped[int] = mapped_column(BigInteger)
	role: Mapped[str] = mapped_column(String(128))


	def __int__(self) :
		return self.id


class Bans(Timestamps, Base) :
	__tablename__ = "bans"
	ban_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
	uid: Mapped[int] = mapped_column(BigInteger)
	gid: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id"))
	reason: Mapped[str] = mapped_column(String(4096, ), default="")
	message: Mapped[int] = mapped_column(BigInteger, nullable=True)
	# One of resources/bans/ban_status.py. Only BanTransactions writes it, so that every change is in the history.
	# server_default: a row written without a status is not shared.
	status: Mapped[str] = mapped_column(String(32), default="pending", server_default="pending", index=True)
	# When the status last changed. None for bans from before the column existed whose last change is not known.
	status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	# Replaced by status. Written along with it (ban_status.legacy_flags) for one release, read by nothing in the bot.
	approved: Mapped[bool] = mapped_column(Boolean, default=True)
	verified: Mapped[bool] = mapped_column(Boolean, default=False)
	hidden: Mapped[bool] = mapped_column(Boolean, default=False)
	created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
	staff: Mapped[str] = mapped_column(String(1024, ))
	edited: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
	edited_by: Mapped[str] = mapped_column(String(1024, ), nullable=True)
	date_override: Mapped[str] = mapped_column(String(128, ), nullable=True)
	# Who took the ban out of the review queue and when, whatever the decision: `status`
	# says whether it was shared. Set and cleared by BanTransactions; see compliance/04-dpia.md action 2.
	approved_by: Mapped[str | None] = mapped_column(String(1024, ), nullable=True)
	approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	# A verified ban's one-time renewal of its retention period (/staff renew_ban; compliance/04-dpia.md action 12).
	renewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	renewed_by: Mapped[str | None] = mapped_column(String(1024, ), nullable=True)
	renewal_reason: Mapped[str | None] = mapped_column(String(1024, ), nullable=True)
	# Minors policy (compliance/04-dpia.md, risk 5.6): "age" for an age ban (banned for being underage, or a minor's
	# lesser conduct converted to one), "serious" for a minor's serious-harm conduct record. Both live 2 years and
	# their evidence is shown to Banwatch staff only. None for everything else.
	minor_status: Mapped[str | None] = mapped_column(String(32, ), nullable=True)
	# The ban_id of the ban this one was cross-banned from, set when the ban is recorded (BanChecker.cross_ban_id).
	# None when it is not a cross-ban or the original is not known. No foreign key: the original may not have a row
	# yet, or no longer.
	cross_ban_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
	proof: Mapped[List["Proof"]] = relationship("Proof", back_populates="ban",
	                                            cascade="all, save-update, merge, delete, delete-orphan")
	appeals: Mapped[List["Appeals"]] = relationship("Appeals", back_populates="ban",
	                                                cascade="all, save-update, merge, delete, delete-orphan")
	# Reports about this ban go with the record, whichever path hard-deletes it (BanReports below).
	reports: Mapped[List["BanReports"]] = relationship("BanReports", back_populates="ban",
	                                                   cascade="all, save-update, merge, delete, delete-orphan")
	status_history: Mapped[List["BanStatusHistory"]] = relationship("BanStatusHistory", back_populates="ban",
	                                                                cascade="all, save-update, merge, delete, delete-orphan")
	guild: Mapped["Servers"] = relationship("Servers", back_populates="bans")
	deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None, nullable=True)

	def __int__(self) :
		return self.ban_id


class Proof(Timestamps,Base) :
	__tablename__ = "proof"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(ForeignKey("bans.ban_id"))
	uid: Mapped[int] = mapped_column(BigInteger)
	proof: Mapped[str] = mapped_column(String(4096, ))
	attachments: Mapped[str] = mapped_column(String(10000, ))
	# Who may see it: pending, public, confidential, hidden or removal (database/transactions/ProofTransactions.py).
	# New evidence is pending until Banwatch staff mark it (classes/evidencereview.py).
	status: Mapped[str] = mapped_column(String(16, ), default="pending", server_default="pending")
	submitted_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	reviewed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	removal_requested_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	removal_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	# Where Discord holds copies, so a decision can update or delete them: the stored original in the evidence
	# channel, the open review post, and the copies in the ban's thread as JSON [[thread id, message id], ...].
	stored_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	review_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	thread_messages: Mapped[str | None] = mapped_column(Text, nullable=True)
	ban: Mapped["Bans"] = relationship("Bans", back_populates="proof", )

	def get_attachments(self) :
		return json.loads(self.attachments)

	# ============================================================
	def get_thread_messages(self) -> list[list[int]] :
		return json.loads(self.thread_messages) if self.thread_messages else []

	# ============================================================
	def __int__(self) :
		return self.id


class Servers(Timestamps, Base) :
	__tablename__ = "servers"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
	owner: Mapped[str] = mapped_column(String(1024, ))
	name: Mapped[str] = mapped_column(String(1024, ))
	member_count: Mapped[int] = mapped_column(BigInteger)
	hidden: Mapped[bool] = mapped_column(Boolean, default=False)
	invite: Mapped[str] = mapped_column(String(256, ), default="")
	updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
	deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=None, nullable=True)
	active: Mapped[bool] = mapped_column(Boolean, default=True)
	bans: Mapped[List["Bans"]] = relationship("Bans", back_populates="guild",
	                                          cascade="save-update, merge, delete, delete-orphan")
	premium: Mapped[DateTime] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
	owner_id: Mapped[int] = mapped_column(BigInteger, nullable=True)

	def __int__(self) :
		return self.id


class Appeals(Timestamps,Base) :
	__tablename__ = "appeals"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(ForeignKey("bans.ban_id"))
	message: Mapped[str] = mapped_column(String(2000, ))
	status: Mapped[str] = mapped_column(Enum('approved', 'pending', 'denied', name='status_enum'), nullable=False,
	                                    default='pending')
	ban: Mapped["Bans"] = relationship("Bans", back_populates="appeals", )
	msgs: Mapped[List["AppealMsgs"]] = relationship("AppealMsgs", back_populates="appeal",
	                                                cascade="all, save-update, merge, delete, delete-orphan")

	def __int__(self) :
		return self.id





class AppealMsgs(Timestamps, Base) :
	__tablename__ = "appeal_msgs"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	message: Mapped[str] = mapped_column(String(2000, ))
	sender: Mapped[int] = mapped_column(BigInteger)  # this can be either the server, staff member, or user.
	recipient: Mapped[int] = mapped_column(BigInteger)  # this can be either the server, staff member, or user.
	created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
	appeal_id: Mapped[int] = mapped_column(ForeignKey("appeals.id"))
	appeal: Mapped["Appeals"] = Relationship( "Appeals", back_populates="msgs", )



def _utcnow() -> datetime :
	return datetime.now(tz=timezone.utc)


class BanReports(Timestamps, Base) :
	"""A /appeal report about a ban: who reported it, why, and how BanWatch staff handled it."""
	# The staff-channel post is purged after 90 days; this row is the lasting record. It is personal data about the
	# reporter and the banned user, so it never outlives the ban: the foreign key (ON DELETE CASCADE) and
	# Bans.reports remove it with the ban record. Status and outcome values: database/transactions/
	# BanReportTransactions.py.
	__tablename__ = "ban_reports"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("bans.ban_id", ondelete="CASCADE"), index=True)
	reporter_id: Mapped[int] = mapped_column(BigInteger, index=True)
	guild_id: Mapped[int] = mapped_column(BigInteger)
	reason: Mapped[str] = mapped_column(String(4096), default="")
	# Set in Python, always UTC: the MySQL test database has no time zone in its DATETIME columns.
	created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
	message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	status: Mapped[str] = mapped_column(String(16), default="open")
	outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
	handled_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
	handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	# When the evidence request reached the server. None on a "waiting" report: it could not be delivered.
	request_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
	ban: Mapped["Bans"] = relationship("Bans", back_populates="reports")

	def __int__(self) :
		return self.id


class BanStatusHistory(Base) :
	"""Every status a ban has had: from what, to what, by whom, from where and when."""
	# Never holds a ban reason or report text, only a code (ban_status.py). Goes with the ban record.
	__tablename__ = "ban_status_history"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("bans.ban_id", ondelete="CASCADE"), index=True)
	old_status: Mapped[str | None] = mapped_column(String(32), nullable=True)  # None: the ban was added
	new_status: Mapped[str] = mapped_column(String(32))
	changed_by: Mapped[str | None] = mapped_column(String(1024), nullable=True)
	source: Mapped[str] = mapped_column(String(16))
	reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
	changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
	ban: Mapped["Bans"] = relationship("Bans", back_populates="status_history")


class Config(Timestamps,Base) :
	# Reminder to self you can add multiple keys in this database
	__tablename__ = "config"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	guild: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"))
	key: Mapped[str] = mapped_column(String(512), primary_key=True)
	value: Mapped[str] = mapped_column(String(1980))


class FlaggedTerms(Timestamps,Base) :
	__tablename__ = "flagged_terms"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	term: Mapped[str] = mapped_column(String(512, ), unique=True)
	action: Mapped[str] = mapped_column(String(128, ))
	regex: Mapped[bool] = mapped_column(Boolean, default=False)
	active: Mapped[bool] = mapped_column(Boolean, default=True)


class BanReasons(Timestamps,Base) :
	__tablename__ = "ban_reasons"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	server_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"))
	name: Mapped[str] = mapped_column(String(256))
	description: Mapped[str] = mapped_column(String(100))
	reason: Mapped[str] = mapped_column(String(512), unique=True)
	active: Mapped[bool] = mapped_column(Boolean, default=True)


class BanMessages(Timestamps,Base) :
	__tablename__ = "ban_messages"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	server_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"))
	ban_id: Mapped[int] = mapped_column(BigInteger)
	message_id: Mapped[int] = mapped_column(BigInteger, unique=True)


class BanSuppressions(Timestamps, Base) :
	"""Bans removed by expiry or erasure, so the sweep does not re-import them while they stand."""
	# Cleared when the ban is lifted on Discord, so a later re-ban gets a fresh record (compliance/04-dpia.md,
	# action 12). Holds no reason text: the ban id, the server, why it was removed, and when.
	# original_created_at: only for a server's pre-BanWatch opt-out, the removed ban's created_at. A ban imported again
	# gets it back (classes/ban/prebanwatch.py).
	__tablename__ = "ban_suppressions"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(BigInteger, unique=True)
	guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
	reason_code: Mapped[str] = mapped_column(String(64))
	original_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TempBans(Timestamps, Base) :
	"""When a temporary ban has to be lifted (classes/ban/temp_ban.py). Gone once it is."""
	__tablename__ = "temp_bans"
	__table_args__ = (UniqueConstraint("user_id", "guild_id", name="uq_temp_bans_user_guild"),)
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	user_id: Mapped[int] = mapped_column(BigInteger)
	guild_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"))
	expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class StaffChannelMessages(Timestamps, Base) :
	"""Banwatch's own posts about a ban in its staff channels, deleted together with the ban record."""
	# Review queue and denied channel posts (compliance/04-dpia.md, action 8). No foreign key to bans: the row
	# must outlive the ban row long enough to delete the messages it points at.
	__tablename__ = "staff_channel_messages"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	ban_id: Mapped[int] = mapped_column(BigInteger, index=True)
	channel_id: Mapped[int] = mapped_column(BigInteger)
	message_id: Mapped[int] = mapped_column(BigInteger, unique=True)


class Warnings(Timestamps, Base) :
	__tablename__ = "warnings"
	id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
	user_id: Mapped[int] = mapped_column(BigInteger, unique=False)
	guild_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"), unique=False)
	reason: Mapped[str] = mapped_column(String(4048), unique=False)
	evidence: Mapped[List["WarningEvidence"]] = relationship(
		"WarningEvidence",
		back_populates="warning",
		cascade="all, delete-orphan"  # Deleting a warning will automatically delete its evidence
	)


class WarningEvidence(Timestamps, Base) :
	__tablename__ = "warning_evidence"

	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	warning_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("warnings.id", ondelete="CASCADE"))
	user_id: Mapped[int] = mapped_column(BigInteger, unique=False)
	guild_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("servers.id", ondelete="CASCADE"), unique=False)
	message_id: Mapped[int] = mapped_column(BigInteger, unique=True)

	# MANY-TO-ONE: Many evidence pieces link back to one warning
	warning: Mapped["Warnings"] = relationship("Warnings", back_populates="evidence")



def create_bot_database() :
	Base.metadata.create_all(engine)


# ============================================================
def drop_bot_database() :
	if os.getenv('DISCORD_TOKEN') is not None :
		raise Exception("You cannot drop the database while the bot is in production")
	close_all_sessions()
	Base.metadata.drop_all(engine)
