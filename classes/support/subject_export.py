"""Everything BanWatch stores about one Discord user, for a data subject request (compliance/06, §4 and §9).

/dev export_user runs it and gives the operator a zip with one JSON file holding every section and one CSV per
section. collect() only reads the database; build() adds the two JSON settings files (user blacklist, legacy
appeals); to_zip() packs the result. Nothing is changed, deleted or sent anywhere else.

The export is an internal working copy, not something to forward as it is: it holds data about other people too
(moderators and staff in staff/approved_by/edited_by/renewed_by, other users in evidence and appeal messages), which
the procedure says to redact before anything goes to the requester.

What it cannot reach: the Discord messages themselves (delivered copies, approved-channel threads, review-queue
posts; the export lists where they are), the 7-day log files, Sentry and backups.

Ban ids are origin server id + user id, so a suppression row or staff-channel post whose ban row is already gone
can still be traced to the user.
"""
import asyncio
import csv
import io
import json
import zipfile
from datetime import date, datetime, timezone

from sqlalchemy import inspect, or_, select

from classes.ban import retention
from classes.configer import Configer
from database.current import (AppealMsgs, Appeals, BanMessages, BanSuppressions, Bans, Proof, Servers, Staff,
                              StaffChannelMessages, WarningEvidence, Warnings)
from database.transactions.DatabaseController import DatabaseTransactions

# JavaScript, spreadsheets and some JSON readers lose precision above 2**53, which every Discord id exceeds.
SAFE_INTEGER = 2 ** 53

# Section name: what it holds, for the README in the zip. The order is the order in the export.
SECTIONS = {
	"bans"                : "Every ban record about the user: hidden, pending and soft-deleted ones included, with the "
	                        "origin server's name and when retention would remove it",
	"delivered_copies"    : "Servers that received a copy of one of those bans (Art. 19 recipients)",
	"evidence"            : "Evidence for those bans, or filed against the user. Attachments are Discord CDN links "
	                        "that expire: download what you need now",
	"appeals"             : "Appeals against those bans",
	"appeal_messages"     : "The appeal conversations, and any appeal message the user sent or received",
	"legacy_appeals"      : "Appeals in the old settings/appeals.json file",
	"warnings"            : "Warnings recorded against the user",
	"warning_evidence"    : "Message references kept as evidence for those warnings",
	"suppressions"        : "Removed bans the sweep must not re-import while they stand on Discord",
	"staff_channel_posts" : "Where BanWatch's own staff-channel posts about those bans are (review queue, denied)",
	"servers_owned"       : "Servers in BanWatch that the user owns",
	"staff_role"          : "The user's BanWatch staff role, if any",
	"blacklist"           : "Whether the user is on BanWatch's user blacklist",
}


# ============================================================
def _value(value) :
	"""One stored value as JSON-safe data: dates as ISO 8601 (UTC when naive), large ids as text."""
	if isinstance(value, datetime) :
		return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
	if isinstance(value, date) :
		return value.isoformat()
	if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= SAFE_INTEGER :
		return str(value)
	return value


# ============================================================
def _row(obj, **extra) -> dict :
	"""A model instance as a dict of its columns (no relationships), plus any extra fields."""
	data = {attr.key : _value(getattr(obj, attr.key)) for attr in inspect(obj).mapper.column_attrs}
	data.update({key : _value(value) for key, value in extra.items()})
	return data


# ============================================================
def collect(user_id: int) -> dict[str, list[dict]] :
	"""Reads every database row about the user. Read-only; the JSON-file sections are added by build()."""
	with DatabaseTransactions().createsession() as session :
		server_names = dict(session.execute(select(Servers.id, Servers.name)).all())

		bans = session.scalars(select(Bans).where(Bans.uid == user_id).order_by(Bans.created_at)).all()
		ban_ids = [ban.ban_id for ban in bans]
		ban_rows = []
		for ban in bans :
			expiry = retention.expiry_of(ban) if ban.created_at is not None else None
			ban_rows.append(_row(ban, server_name=server_names.get(ban.gid),
			                     retention_category=expiry.category if expiry else None,
			                     retention_expires_at=expiry.expires_at if expiry else None))

		copies = session.scalars(select(BanMessages).where(BanMessages.ban_id.in_(ban_ids))
		                         .order_by(BanMessages.ban_id, BanMessages.created_at)).all()
		evidence = session.scalars(select(Proof).where(or_(Proof.ban_id.in_(ban_ids), Proof.uid == user_id))
		                           .order_by(Proof.created_at)).all()
		appeals = session.scalars(select(Appeals).where(Appeals.ban_id.in_(ban_ids))
		                          .order_by(Appeals.created_at)).all()
		appeal_ids = [appeal.id for appeal in appeals]
		appeal_msgs = session.scalars(select(AppealMsgs).where(or_(AppealMsgs.appeal_id.in_(appeal_ids),
		                                                           AppealMsgs.sender == user_id,
		                                                           AppealMsgs.recipient == user_id))
		                              .order_by(AppealMsgs.created)).all()
		warnings = session.scalars(select(Warnings).where(Warnings.user_id == user_id)
		                           .order_by(Warnings.created_at)).all()
		warning_ids = [warning.id for warning in warnings]
		warning_evidence = session.scalars(select(WarningEvidence)
		                                   .where(or_(WarningEvidence.warning_id.in_(warning_ids),
		                                              WarningEvidence.user_id == user_id))).all()
		# Kept after the ban row is gone: ban_id - guild_id is the user id.
		suppressions = session.scalars(select(BanSuppressions)
		                               .where(BanSuppressions.ban_id - BanSuppressions.guild_id == user_id)).all()
		# No guild column: a post belongs to the user when ban_id - user_id is a known server.
		staff_posts = session.scalars(select(StaffChannelMessages)
		                              .where(or_(StaffChannelMessages.ban_id.in_(ban_ids),
		                                         (StaffChannelMessages.ban_id - user_id).in_(select(Servers.id))))
		                              .order_by(StaffChannelMessages.created_at)).all()
		owned = session.scalars(select(Servers).where(Servers.owner_id == user_id)).all()
		staff = session.scalars(select(Staff).where(Staff.uid == user_id)).all()

		return {
			"bans"                : ban_rows,
			"delivered_copies"    : [_row(c, server_name=server_names.get(c.server_id)) for c in copies],
			"evidence"            : [_row(p) for p in evidence],
			"appeals"             : [_row(a) for a in appeals],
			"appeal_messages"     : [_row(m) for m in appeal_msgs],
			"warnings"            : [_row(w, server_name=server_names.get(w.guild_id)) for w in warnings],
			"warning_evidence"    : [_row(e) for e in warning_evidence],
			"suppressions"        : [_row(s, server_name=server_names.get(s.guild_id)) for s in suppressions],
			"staff_channel_posts" : [_row(p) for p in staff_posts],
			"servers_owned"       : [_row(s) for s in owned],
			"staff_role"          : [_row(s) for s in staff],
		}


# ============================================================
async def build(user_id: int) -> dict :
	"""The full export: the database sections, the blacklist and legacy appeals, and when it was made."""
	sections = await asyncio.to_thread(collect, user_id)
	legacy = await Configer.get_user_appeals(user_id) or {}
	sections["legacy_appeals"] = [{"server_id" : server_id, **(entry if isinstance(entry, dict) else {"value" : entry})}
	                              for server_id, entry in legacy.items()]
	sections["blacklist"] = [{"blacklisted" : bool(await Configer.is_user_blacklisted(user_id))}]
	ordered = {name : sections[name] for name in SECTIONS}
	return {
		"user_id"      : str(user_id),
		"generated_at" : datetime.now(tz=timezone.utc).isoformat(),
		"sections"     : ordered,
	}


# ============================================================
def _csv(rows: list[dict]) -> str :
	columns = []
	for row in rows :
		columns += [key for key in row if key not in columns]
	out = io.StringIO()
	writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
	writer.writeheader()
	for row in rows :
		writer.writerow({key : json.dumps(value) if isinstance(value, (dict, list)) else value
		                 for key, value in row.items()})
	return out.getvalue()


# ============================================================
def readme(export: dict) -> str :
	sections = export["sections"]
	lines = [
		f"BanWatch data export for Discord user {export['user_id']}",
		f"Made {export['generated_at']} by /dev export_user.",
		"",
		"INTERNAL WORKING COPY. It also holds data about other people: moderators and staff (staff, approved_by,",
		"edited_by, renewed_by, sender/recipient) and other users in evidence and appeal messages. Redact them as",
		"compliance/06 section 4 says before anything goes to the requester.",
		"",
		"export.json holds every section; each CSV holds one. Ids are written as text so spreadsheets keep every",
		"digit: import the CSVs with all columns as text.",
		"",
		"Sections (rows):",
	]
	for name, description in SECTIONS.items() :
		lines.append(f"- {name} ({len(sections[name])}): {description}")
	lines += [
		"",
		"Not included: the Discord messages themselves (delivered copies, approved-channel threads, review-queue",
		"and denied posts; delivered_copies and staff_channel_posts say where they are), log files (kept 7 days),",
		"Sentry and backups.",
	]
	return "\n".join(lines) + "\n"


# ============================================================
def to_zip(export: dict) -> bytes :
	"""export.json, one CSV per non-empty section, and README.txt."""
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive :
		archive.writestr("README.txt", readme(export))
		archive.writestr("export.json", json.dumps(export, indent=2, ensure_ascii=False))
		for name, rows in export["sections"].items() :
			if rows :
				archive.writestr(f"{name}.csv", _csv(rows))
	return buffer.getvalue()


# ============================================================
def filename(user_id: int, now: datetime | None = None) -> str :
	now = now or datetime.now(tz=timezone.utc)
	return f"banwatch-export-{user_id}-{now:%Y-%m-%d}.zip"
