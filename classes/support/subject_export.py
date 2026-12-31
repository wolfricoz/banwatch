"""Everything BanWatch stores about one Discord user, for a data subject request (compliance/06, §4 and §9).

/dev export_user runs it and gives the operator a zip with one JSON file holding every section and one CSV per
section, and the evidence attachments in the same zip, one folder per ban (evidence/<ban_id>/). Always one zip,
never split. collect() only reads the database; build() adds the settings files (user blacklist, legacy appeals),
read without creating or changing them; evidence_files() and fetch_evidence() download the attachments; to_zip()
packs it all; upload() hands it to the operator's own download service (the one ThreadWeaver uses): a one-time,
password-protected link instead of a Discord attachment. Nothing in BanWatch is changed or deleted.

Evidence attachments are stored as Discord CDN links, which expire. Before downloading, the bot asks Discord for
fresh links (POST /attachments/refresh-urls, up to 50 per call). Only Discord's own hosts are fetched; any other
link is listed in evidence/manifest.csv and left alone.

The export is an internal working copy, not something to forward as it is: it holds data about other people too
(moderators and staff in staff/approved_by/changed_by/edited_by/renewed_by/handled_by, other users in
evidence, appeal messages and ban reports), which the procedure says to redact before anything goes to the requester.

What it cannot reach: the Discord messages themselves (delivered copies, approved-channel threads, review-queue
posts; the export lists where they are), the 7-day log files, Sentry and backups.

Ban ids are origin server id + user id, so a suppression row or staff-channel post whose ban row is already gone
can still be traced to the user.
"""
import asyncio
import csv
import secrets
import string
import io
import json
import logging
import os
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

import aiohttp
import discord
from sqlalchemy import inspect, or_, select

from classes.ban import retention
from database.current import (AppealMsgs, Appeals, BanMessages, BanReports, BanStatusHistory,
                              BanSuppressions, Bans, Proof, Servers,
                              Staff, StaffChannelMessages, TempBans, WarningEvidence, Warnings)
from database.transactions.BanTransactions import BanTransactions
from database.transactions.DatabaseController import DatabaseTransactions

CONFIG_PATH = os.path.join("settings", "Config.json")
# Read by the bot until commit 5be5fd2 (2026-01-27) renamed it; on a case-sensitive file system the old file stayed
# behind, unused, with the blacklist as it was then. Reported so an access request covers it too.
OLD_CONFIG_PATH = os.path.join("settings", "config.json")
APPEALS_PATH = os.path.join("settings", "appeals.json")

DISCORD_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}
MAX_FILE_BYTES = 25 * 1024 * 1024
REFRESH_BATCH = 50

# JavaScript, spreadsheets and some JSON readers lose precision above 2**53, which every Discord id exceeds.
SAFE_INTEGER = 2 ** 53

# Section name: what it holds, for the README in the zip. The order is the order in the export.
SECTIONS = {
	"bans"                : "Every ban record about the user: hidden, pending and soft-deleted ones included, with the "
	                        "origin server's name and when retention would remove it",
	"ban_status_history"  : "Every status those bans have had, when it changed and who changed it. Bans from before "
	                        "this was recorded have no history from before then",
	"delivered_copies"    : "Servers that received a copy of one of those bans (Art. 19 recipients)",
	"temporary_bans"      : "When temporary bans of the user that still stand will be lifted",
	"evidence"            : "Evidence for those bans, or filed against the user. The attachments are in "
	                        "evidence/<ban_id>/; evidence/manifest.csv says which file belongs to which row",
	"appeals"             : "Appeals against those bans",
	"appeal_messages"     : "The appeal conversations, and any appeal message the user sent or received",
	"legacy_appeals"      : "Appeals in the old settings/appeals.json file",
	"ban_reports"         : "/appeal reports the user made, and reports by anyone about the user's bans: the text, when, "
	                        "and how staff handled it. role says which (reporter, subject or both)",
	"warnings"            : "Warnings recorded against the user",
	"warning_evidence"    : "Message references kept as evidence for those warnings",
	"suppressions"        : "Removed bans the sweep must not re-import while they stand on Discord",
	"staff_channel_posts" : "Where BanWatch's own staff-channel posts about those bans are (review queue, denied)",
	"servers_owned"       : "Servers in BanWatch that the user owns",
	"staff_role"          : "The user's BanWatch staff role, if any",
	"blacklist"           : "Whether the user is on the user blacklist, in the file in use and in the obsolete "
	                        "settings/config.json left behind by the rename of 2026-01-27",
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
def _report_role(report, user_id: int, ban_ids: list[int]) -> str :
	reporter, subject = report.reporter_id == user_id, report.ban_id in ban_ids
	return "both" if reporter and subject else "reporter" if reporter else "subject"


# ============================================================
def collect(user_id: int) -> dict[str, list[dict]] :
	"""Reads every database row about the user. Read-only; the JSON-file sections are added by build()."""
	with DatabaseTransactions().createsession() as session :
		server_names = dict(session.execute(select(Servers.id, Servers.name)).all())

		bans = session.scalars(select(Bans).where(Bans.uid == user_id).order_by(Bans.created_at)).all()
		ban_ids = [ban.ban_id for ban in bans]
		ban_rows = []
		for ban in bans :
			expiry = retention.expiry_of(ban, BanTransactions().previous_status(ban.ban_id)) if ban.created_at is not None else None
			ban_rows.append(_row(ban, server_name=server_names.get(ban.gid),
			                     retention_category=expiry.category if expiry else None,
			                     retention_expires_at=expiry.expires_at if expiry else None))

		history = session.scalars(select(BanStatusHistory).where(BanStatusHistory.ban_id.in_(ban_ids))
		                          .order_by(BanStatusHistory.ban_id, BanStatusHistory.id)).all()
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
		# As reporter (in full, whoever's ban it was) and as the banned user (a report about their ban is theirs too).
		reports = session.scalars(select(BanReports).where(or_(BanReports.reporter_id == user_id,
		                                                       BanReports.ban_id.in_(ban_ids)))
		                          .order_by(BanReports.created_at, BanReports.id)).all()
		warnings = session.scalars(select(Warnings).where(Warnings.user_id == user_id)
		                           .order_by(Warnings.created_at)).all()
		temp_bans = session.scalars(select(TempBans).where(TempBans.user_id == user_id)).all()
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
			"ban_status_history"  : [_row(h) for h in history],
			"delivered_copies"    : [_row(c, server_name=server_names.get(c.server_id)) for c in copies],
			"temporary_bans"      : [_row(t, server_name=server_names.get(t.guild_id)) for t in temp_bans],
			"evidence"            : [_row(p) for p in evidence],
			"appeals"             : [_row(a) for a in appeals],
			"appeal_messages"     : [_row(m) for m in appeal_msgs],
			"ban_reports"         : [_row(r, role=_report_role(r, user_id, ban_ids), server_name=server_names.get(r.guild_id))
			                         for r in reports],
			"warnings"            : [_row(w, server_name=server_names.get(w.guild_id)) for w in warnings],
			"warning_evidence"    : [_row(e) for e in warning_evidence],
			"suppressions"        : [_row(s, server_name=server_names.get(s.guild_id)) for s in suppressions],
			"staff_channel_posts" : [_row(p) for p in staff_posts],
			"servers_owned"       : [_row(s) for s in owned],
			"staff_role"          : [_row(s) for s in staff],
		}


# ============================================================
def _read_json(path: str) -> dict :
	"""A settings file, or {} when it is missing or unreadable. Never creates or changes it."""
	if not os.path.exists(path) :
		return {}
	try :
		with open(path, encoding="utf-8") as f :
			data = json.load(f)
	except (OSError, ValueError) as e :
		logging.warning(f"Export: could not read {path}: {e}")
		return {}
	return data if isinstance(data, dict) else {}


# ============================================================
def _same_file(a: str, b: str) -> bool :
	try :
		return os.path.samefile(a, b)
	except OSError :
		return False


# ============================================================
def blacklist_rows(user_id: int) -> list[dict] :
	"""Whether the user is listed in the blacklist file in use and, where it exists, in the obsolete one."""
	def listed(path) :
		entries = _read_json(path).get("user_blacklist", [])
		return any(str(entry) == str(user_id) for entry in entries)

	rows = [{"file" : CONFIG_PATH, "status" : "in use", "listed" : listed(CONFIG_PATH)}]
	if os.path.exists(OLD_CONFIG_PATH) and not _same_file(OLD_CONFIG_PATH, CONFIG_PATH) :
		rows.append({"file"   : OLD_CONFIG_PATH, "status" : "obsolete: not read since the rename of 2026-01-27",
		             "listed" : listed(OLD_CONFIG_PATH)})
	return rows


# ============================================================
def legacy_appeal_rows(user_id: int) -> list[dict] :
	entries = _read_json(APPEALS_PATH).get(str(user_id)) or {}
	if not isinstance(entries, dict) :
		return [{"value" : entries}]
	return [{"server_id" : server_id, **(entry if isinstance(entry, dict) else {"value" : entry})}
	        for server_id, entry in entries.items()]


# ============================================================
async def build(user_id: int) -> dict :
	"""The full export: the database sections, the blacklist and legacy appeals, and when it was made."""
	sections = await asyncio.to_thread(collect, user_id)
	sections["legacy_appeals"] = legacy_appeal_rows(user_id)
	sections["blacklist"] = blacklist_rows(user_id)
	ordered = {name : sections[name] for name in SECTIONS}
	return {
		"user_id"      : str(user_id),
		"generated_at" : datetime.now(tz=timezone.utc).isoformat(),
		"sections"     : ordered,
	}


# ============================================================
class DownloadError(Exception) :
	"""An evidence attachment could not be downloaded; the message says why."""


# ============================================================
@dataclass
class EvidenceFile :
	"""One attachment of an evidence row, where it goes in the export, and what became of it."""
	ban_id: str
	evidence_id: str
	link: str
	path: str
	status: str = "not tried"


# ============================================================
def attachment_links(raw) -> list[str] :
	"""The links in a proof.attachments value: a JSON list (ProofTransactions.add), or older free text."""
	if not raw :
		return []
	try :
		data = json.loads(raw)
	except (TypeError, ValueError) :
		data = None
	if isinstance(data, list) :
		items = [str(item) for item in data]
	elif isinstance(data, str) :
		items = [data]
	else :
		items = re.findall(r"https?://\S+", str(raw))
	return [item.strip() for item in items if item and item.strip()]


# ============================================================
def _file_name(link: str) -> str :
	name = os.path.basename(urlsplit(link).path) or "attachment"
	return re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80 :]


# ============================================================
def evidence_files(export: dict) -> list[EvidenceFile] :
	"""Every attachment of the export's evidence rows, each with its path: evidence/<ban_id>/<row>-<n>-<name>."""
	files = []
	for row in export["sections"]["evidence"] :
		for number, link in enumerate(attachment_links(row.get("attachments")), start=1) :
			ban_id, evidence_id = str(row.get("ban_id")), str(row.get("id"))
			files.append(EvidenceFile(ban_id, evidence_id, link,
			                          f"evidence/{ban_id}/{evidence_id}-{number}-{_file_name(link)}"))
	return files


# ============================================================
def _is_discord(link: str) -> bool :
	return urlsplit(link).hostname in DISCORD_HOSTS and urlsplit(link).scheme == "https"


# ============================================================
async def fetch_evidence(files: list[EvidenceFile], refresh, download, max_bytes: int = MAX_FILE_BYTES) -> dict :
	"""Downloads the Discord-hosted attachments: {path: bytes}. Sets each file's status.

	refresh(links) -> {old link: fresh link} and download(link, max_bytes) -> bytes are passed in, so this runs
	without Discord in tests. A failed refresh falls back to the stored links, which may still work."""
	wanted = []
	for file in files :
		if _is_discord(file.link) :
			wanted.append(file)
		else :
			file.status = "not downloaded: not a Discord attachment link"
	fresh = {}
	links = list(dict.fromkeys(file.link for file in wanted))
	for start in range(0, len(links), REFRESH_BATCH) :
		try :
			fresh.update(await refresh(links[start :start + REFRESH_BATCH]) or {})
		except Exception as e :
			logging.warning(f"Export: refreshing attachment links failed: {e}")
	contents = {}
	for file in wanted :
		link = fresh.get(file.link, file.link)
		if not _is_discord(link) :
			file.status = "not downloaded: the refreshed link is not a Discord attachment link"
			continue
		try :
			contents[file.path] = await download(link, max_bytes)
			file.status = "downloaded"
		except DownloadError as e :
			file.status = f"not downloaded: {e}"
		except Exception as e :
			file.status = f"not downloaded: {type(e).__name__}"
	return contents


# ============================================================
async def read_body(response, limit: int) -> bytes :
	"""The whole body of an HTTP response, refusing more than limit bytes and anything cut short.

	Reads chunk by chunk until the end: response.content.read(n) returns only what has arrived so far, which cut
	images off after their first chunk (they opened as black)."""
	if response.status != 200 :
		raise DownloadError(f"HTTP {response.status} (the link may have expired; get it from the message in Discord)")
	chunks, size = [], 0
	async for chunk in response.content.iter_chunked(64 * 1024) :
		size += len(chunk)
		if size > limit :
			raise DownloadError(f"larger than {limit // (1024 * 1024)} MB; get it from the message in Discord")
		chunks.append(chunk)
	expected = response.headers.get("Content-Length")
	if expected and expected.isdigit() and int(expected) != size :
		raise DownloadError(f"incomplete: got {size} of {expected} bytes; get it from the message in Discord")
	return b"".join(chunks)


# ============================================================
async def download_evidence(bot, files: list[EvidenceFile], max_bytes: int = MAX_FILE_BYTES) -> dict :
	"""fetch_evidence with the bot's own Discord session for fresh links and a plain HTTP client for the files."""
	async def refresh(links) :
		route = discord.http.Route("POST", "/attachments/refresh-urls")
		data = await bot.http.request(route, json={"attachment_urls" : links})
		return {item["original"] : item["refreshed"] for item in (data or {}).get("refreshed_urls", [])}

	async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session :
		async def download(link, limit) :
			async with session.get(link) as response :
				return await read_body(response, limit)

		return await fetch_evidence(files, refresh, download, max_bytes)


# ============================================================
def manifest_csv(files: list[EvidenceFile]) -> str :
	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow(["ban_id", "evidence_id", "file", "status", "link"])
	for file in files :
		writer.writerow([file.ban_id, file.evidence_id, file.path, file.status, file.link])
	return out.getvalue()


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
def readme(export: dict, files: list[EvidenceFile] | None = None) -> str :
	sections = export["sections"]
	files = files or []
	downloaded = sum(1 for file in files if file.status == "downloaded")
	lines = [
		f"BanWatch data export for Discord user {export['user_id']}",
		f"Made {export['generated_at']} by /dev export_user.",
		"",
		"INTERNAL WORKING COPY. It also holds data about other people: moderators and staff (staff, approved_by,",
		"changed_by, edited_by, renewed_by, handled_by, sender/recipient), other users in evidence and appeal messages, and in",
		"ban_reports with role 'subject' the person who reported the user's ban (reporter_id, and the reason they",
		"wrote). Redact them as compliance/06 section 4 says before anything goes to the requester.",
		"",
		"export.json holds every section; each CSV holds one. Ids are written as text so spreadsheets keep every",
		"digit: import the CSVs with all columns as text.",
		"",
		f"Evidence attachments: {downloaded} of {len(files)} downloaded, in evidence/<ban_id>/. evidence/manifest.csv",
		"lists every attachment, its file and, for any that failed, why; fetch those from the message in Discord.",
		"Redact other people in the images before sending.",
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
def to_zip(export: dict, files: list[EvidenceFile] | None = None, contents: dict | None = None) -> bytes :
	"""The one export zip: README.txt, export.json, one CSV per non-empty section, and when there are attachments
	evidence/manifest.csv plus the downloaded files (contents: {path: bytes}) in evidence/<ban_id>/."""
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive :
		archive.writestr("README.txt", readme(export, files))
		if files :
			archive.writestr("evidence/manifest.csv", manifest_csv(files))
		for path in sorted(contents or {}) :
			archive.writestr(path, contents[path])
		archive.writestr("export.json", json.dumps(export, indent=2, ensure_ascii=False))
		for name, rows in export["sections"].items() :
			if rows :
				archive.writestr(f"{name}.csv", _csv(rows))
	return buffer.getvalue()


# ============================================================
def filename(user_id: int, now: datetime | None = None) -> str :
	now = now or datetime.now(tz=timezone.utc)
	return f"banwatch-export-{user_id}-{now:%Y-%m-%d}.zip"


# ============================================================
def upload_configured() -> bool :
	return all(os.getenv(name) for name in ("DOWNLOAD_URL_BACKEND", "DOWNLOAD_URL_FRONTEND", "DOWNLOAD_API"))


# ============================================================
async def upload(data: bytes, guild_id: int, now: datetime | None = None) -> dict | None :
	"""Hands the zip to the download service: {"link", "password"} for one download, or None when the service is not
	configured or the upload failed (logged). Same API as ThreadWeaver (classes/support/ThreadArchive.py).

	The service gets the zip but not the user id: the file is named by date only, and the reference is generic."""
	if not upload_configured() :
		return None
	now = now or datetime.now(tz=timezone.utc)
	password = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
	payload = aiohttp.FormData()
	payload.add_field("name", f"banwatch-export-{now:%Y-%m-%d}.zip")
	payload.add_field("password", password)
	payload.add_field("max_downloads", "1")
	payload.add_field("reference", "banwatch-subject-export")
	payload.add_field("file", data, filename=f"banwatch-export-{now:%Y-%m-%d}.zip", content_type="application/zip")
	url = f"{os.getenv('DOWNLOAD_URL_BACKEND')}/register/{guild_id}"
	headers = {"Authorization" : f"Bearer {os.getenv('DOWNLOAD_API')}"}
	try :
		async with aiohttp.ClientSession() as session :
			async with session.post(url, headers=headers, data=payload,
			                        timeout=aiohttp.ClientTimeout(total=300)) as response :
				if not response.ok :
					logging.error(f"Export upload failed: HTTP {response.status}")
					return None
				guid = (await response.json()).get("guid")
	except Exception as e :
		logging.error(f"Export upload failed: {type(e).__name__}: {e}")
		return None
	if not guid :
		logging.error("Export upload failed: the download service returned no guid")
		return None
	return {"link"     : f"{os.getenv('DOWNLOAD_URL_FRONTEND')}/download/{guild_id}/{guid}",
	        "password" : password}
