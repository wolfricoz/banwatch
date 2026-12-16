"""Clears the wrong "Imported <date> (Pre-BanWatch record; ...)" label from BanWatch-era bans.

Why and which bans: see classes/ban/import_dates.py. In short, bans that have a broadcast message (bans.message
set) are BanWatch records and lose the label, so the lookup shows the date BanWatch recorded them; bans without
one keep it. created_at is not changed, so retention is not affected.

Run it from the banwatch folder on the server. It uses the database in main.env.

  venv/bin/python fix_import_dates.py              preview: counts, and import-dates-preview.csv to check
  venv/bin/python fix_import_dates.py --apply      asks "yes", saves the old values to
                                                   settings/import-date-backups/<time>.csv, then clears them
  venv/bin/python fix_import_dates.py --undo       puts back the values from the newest backup, skipping bans
                                                   that have a label again; asks "yes" first

The bot can keep running: lookups read the label from the database each time.
"""
import argparse
import sys

from dotenv import load_dotenv

PREVIEW_FILE = "import-dates-preview.csv"


# ============================================================
def ask(question: str) -> bool :
	return input(f"{question} Type yes to continue: ").strip().lower() == "yes"


# ============================================================
def main(argv=None) -> int :
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	mode = parser.add_mutually_exclusive_group()
	mode.add_argument("--apply", action="store_true", help="clear the wrong labels, after a backup")
	mode.add_argument("--undo", action="store_true", help="restore the labels from the newest backup")
	parser.add_argument("--by", default="operator (fix_import_dates.py)", help="name for the log line")
	args = parser.parse_args(argv)

	from classes.ban import import_dates

	if args.undo :
		path = import_dates.latest_backup()
		if path is None :
			print("There is no backup to restore.")
			return 1
		if not ask(f"Restore the labels from {path}?") :
			print("Nothing was changed.")
			return 0
		restored, skipped, path = import_dates.undo(args.by)
		print(f"Restored {restored} labels from {path}; skipped {skipped} that have a label again or are gone.")
		return 0

	split = import_dates.find()
	with open(PREVIEW_FILE, "w", newline="", encoding="utf-8") as file :
		file.write(import_dates.report(split))
	print(import_dates.summary(split))
	print(f"Every affected ban is listed in {PREVIEW_FILE} (delete it when done: it holds ban ids).")
	if not args.apply or not split.wrong :
		print("Nothing was changed.")
		return 0
	if not ask(f"Clear the label on {len(split.wrong)} bans? The old values are saved first.") :
		print("Nothing was changed.")
		return 0
	cleared, path = import_dates.apply(args.by)
	print(f"Cleared {cleared} labels. Backup: {path} (fix_import_dates.py --undo puts them back).")
	return 0


if __name__ == "__main__" :
	load_dotenv("main.env")
	sys.exit(main())
