"""Clears the wrong "Imported <date> (Pre-BanWatch record; ...)" label from BanWatch-era ban records.

What went wrong. In April 2026 a one-off developer command (set_audit_message, live 2026-04-12 to 2026-04-16)
walked the approved-bans channel back a number of days. For every broadcast it found, it looked up the ban by the
"ban ID" in the embed footer and, when that ban's created_at fell before 2026, set
date_override = "Imported <broadcast date> (Pre-BanWatch record; actual date unknown. ...)".
The lookup shows date_override in place of the record date, so other servers read these bans as pre-BanWatch
imports from April 2026.

The condition was too broad. "Created before 2026" is not "pre-BanWatch": BanWatch has recorded bans since 2024,
and created_at is when BanWatch first recorded the ban (for bans broadcast before 2024-10-30 it was backfilled
from the broadcast message's time). The rule the rest of the code uses is message: a ban with a broadcast message
(bans.message set) is a BanWatch record; one without is pre-BanWatch. And every ban the command touched was found
through a broadcast in that channel, so the date it wrote was the April 2026 broadcast date, later than when
BanWatch had recorded the ban. For those records the label is inaccurate (GDPR Art. 5(1)(d)).

The fix. apply() clears the label where message is set, so the lookup shows created_at again, now labelled as
the date BanWatch recorded the ban. Where message is NULL the label stays. Before changing anything apply() writes
the old values to a CSV in BACKUP_DIR; undo() puts them back from the newest backup, skipping bans whose override
was set again since. find() and report() change nothing. The operator runs all of it with fix_import_dates.py
(a script, not a /dev command: the dev group already has Discord's maximum of 25 subcommands).

Retention (classes/ban/retention.py) is not affected: it counts from created_at and never reads date_override.
"""
import csv
import io
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from database.transactions.BanTransactions import BanTransactions

PREFIX = "Imported "
BACKUP_DIR = os.path.join("settings", "import-date-backups")
RESTORED_SUFFIX = ".restored"


@dataclass
class Split :
	"""The "Imported ..." overrides, split into those to clear and those to keep."""
	wrong: list
	kept: list


# ============================================================
def find() -> Split :
	"""Reads every ban carrying an "Imported ..." override. wrong: a BanWatch record (message set); kept: no
	broadcast message, so the pre-BanWatch label may be right."""
	rows = BanTransactions().get_date_overrides(PREFIX)
	return Split(wrong=[row for row in rows if row.message is not None],
	             kept=[row for row in rows if row.message is None])


# ============================================================
def report(split: Split) -> str :
	"""A CSV of every affected ban for the developer to check: ban_id, action, created_at, current label."""
	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow(["ban_id", "action", "has_broadcast_message", "created_at", "date_override"])
	for action, rows in (("clear", split.wrong), ("keep", split.kept)) :
		for row in rows :
			created = row.created_at.strftime("%Y-%m-%d") if row.created_at else ""
			writer.writerow([row.ban_id, action, "yes" if row.message is not None else "no", created, row.date_override])
	return out.getvalue()


# ============================================================
def summary(split: Split) -> str :
	years = {}
	for row in split.wrong :
		year = str(row.created_at.year) if row.created_at else "unknown"
		years[year] = years.get(year, 0) + 1
	by_year = ", ".join(f"{year}: {count}" for year, count in sorted(years.items())) or "none"
	return (f"{len(split.wrong)} bans have a broadcast message but show the \"Imported ... Pre-BanWatch\" label "
	        f"(by year recorded: {by_year}). {len(split.kept)} without a broadcast message keep it.")


# ============================================================
def _backup(rows, now: datetime) -> str :
	os.makedirs(BACKUP_DIR, exist_ok=True)
	path = os.path.join(BACKUP_DIR, f"{now:%Y%m%dT%H%M%SZ}.csv")
	with open(path, "w", newline="", encoding="utf-8") as file :
		writer = csv.writer(file)
		writer.writerow(["ban_id", "date_override"])
		writer.writerows([row.ban_id, row.date_override] for row in rows)
	return path


# ============================================================
def apply(by: str, now: datetime | None = None) -> tuple[int, str | None] :
	"""Backs up, then clears, the override on every BanWatch record that has one. Returns (cleared, backup path);
	(0, None) when there was nothing to do."""
	split = find()
	if not split.wrong :
		return 0, None
	path = _backup(split.wrong, now or datetime.now(tz=timezone.utc))
	cleared = BanTransactions().set_date_overrides({row.ban_id : None for row in split.wrong})
	# Counts and the backup's path only: no ban ids or label text in the log.
	logging.info(f"[import_dates] {by} cleared {cleared} wrong pre-BanWatch labels; backup {path}")
	return cleared, path


# ============================================================
def latest_backup() -> str | None :
	if not os.path.isdir(BACKUP_DIR) :
		return None
	names = sorted(name for name in os.listdir(BACKUP_DIR) if name.endswith(".csv"))
	return os.path.join(BACKUP_DIR, names[-1]) if names else None


# ============================================================
def undo(by: str) -> tuple[int, int, str | None] :
	"""Puts back the overrides from the newest backup, skipping bans that have an override again (or are gone).
	The backup is then renamed so a second undo doesn't reuse it. Returns (restored, skipped, backup path)."""
	path = latest_backup()
	if path is None :
		return 0, 0, None
	with open(path, newline="", encoding="utf-8") as file :
		values = {int(line["ban_id"]) : line["date_override"] for line in csv.DictReader(file)}
	restored = BanTransactions().set_date_overrides(values, only_if_empty=True)
	os.replace(path, path + RESTORED_SUFFIX)
	logging.info(f"[import_dates] {by} restored {restored} of {len(values)} labels from {path}")
	return restored, len(values) - restored, path
