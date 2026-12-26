"""Checks that main.env has every setting the bot knows, and offers to add the ones that are missing:
`python -m scripts.check_env`. update.sh runs it, because an update can bring new settings.

.env.example is the only list of settings; the top of that file explains how to describe one. This script must not import
the bot's own code: importing the database connects to it, and that needs a complete main.env.

- At a terminal it explains each missing setting and asks for it. Without one (cron) it only prints what is missing.
- It ends with 1, which stops the update, if a setting the bot can't run without is missing or empty.
- An optional setting that is empty is a choice. One that is skipped here is noted in main.env as `#NAME=`, so it isn't
  asked about again. A comment and not `NAME=`, so that for the bot nothing changes: empty isn't the same as missing for
  every setting.
- What is already in main.env is never printed or changed. New lines go to the end, where they win from an earlier empty
  one.
"""
import os
import re
import stat
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

from dotenv import dotenv_values

ENV = Path("main.env")
EXAMPLE = Path(".env.example")
# Hidden while typing, whether or not .env.example says [secret].
SECRET_NAME = re.compile("TOKEN|PASSWORD|SECRET|KEY|DSN")
TAGS = re.compile(r"((?:\[\w+\] *)*)(.*)")
LEFT_OUT = re.compile(r"^#[ \t]*(\w+)=\S*[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class Setting :
	"""One key of .env.example."""
	name: str
	description: str
	example: str
	default: str
	required: bool
	secret: bool


def read_settings(file: Path = EXAMPLE) -> list[Setting] :
	"""Every key with the comment above it. Keys right below each other share that comment."""
	defaults = dotenv_values(file, interpolate=False)
	settings, comment, used = [], [], False
	for line in map(str.strip, file.read_text(encoding="utf-8").splitlines()) :
		if line.startswith("#") and not used :
			comment.append(line[1 :].strip())
		elif line.startswith("#") :
			comment, used = [line[1 :].strip()], False
		elif not line :
			comment, used = [], False
		else :
			name = line.partition("=")[0].strip()
			settings.append(make_setting(name, comment, defaults.get(name) or ""))
			used = True
	return settings


def make_setting(name: str, comment: list[str], default: str) -> Setting :
	examples = [line.removeprefix("Example:").strip() for line in comment if line.startswith("Example:")]
	tags, description = TAGS.match(" ".join(line for line in comment if not line.startswith("Example:"))).groups()
	return Setting(name, description, " ".join(examples), default, "[required]" in tags,
	               "[secret]" in tags or bool(SECRET_NAME.search(name)))


def missing(settings: list[Setting], file: Path) -> list[Setting] :
	values = dotenv_values(file)
	left_out = set(LEFT_OUT.findall(file.read_text(encoding="utf-8"))) if file.exists() else set()

	def is_missing(setting: Setting) -> bool :
		if setting.required :
			return not values.get(setting.name)
		return values.get(setting.name) is None and setting.name not in left_out

	return [setting for setting in settings if is_missing(setting)]


def quote(value: str) -> str :
	"""The value as python-dotenv reads it back exactly.

	Two things can't be escaped: ${NAME}, which it fills in even inside quotes, and a backslash at the end, which it takes
	together with the closing quote. `${:-x}` writes those: a variable without a name, whose default is x.
	"""
	text = value.replace("\\", "\\\\").replace("'", "\\'").replace("${", "${:-$}{")
	if value.endswith("\\") :
		text = text[:-2] + "${:-\\\\}"
	return f"'{text}'"


def append(file: Path, line: str, adds: dict[str, str]) -> None :
	"""Adds a line to main.env, which must add exactly `adds`. The new file is made beside the old one and then takes its
	place, so an interruption leaves the old one as it was."""
	file = file.resolve()  # If main.env is a link, it stays one.
	exists = file.exists()
	old = file.read_bytes() if exists else b""
	if old and not old.endswith(b"\n") :
		old += b"\n"
	# Only the owner can read a file made by mkstemp.
	handle, name = tempfile.mkstemp(dir=file.parent, prefix=".env.part-")
	try :
		with open(handle, "wb") as new :
			new.write(old + line.encode() + b"\n")
			new.flush()
			os.fsync(new.fileno())
		if dotenv_values(name) != dotenv_values(file) | adds :
			raise ValueError("the new line can't be read back. Look for a line in main.env with a quote that isn't closed")
		if exists :
			keep_access(file, name)
		os.replace(name, file)
	finally :
		Path(name).unlink(missing_ok=True)


def keep_access(old: Path, new: str) -> None :
	"""Gives the new file the old one's owner and permissions, or fails: the bot must still be able to read it."""
	status = old.stat()
	if hasattr(os, "chown") :
		os.chown(new, status.st_uid, status.st_gid)
	os.chmod(new, stat.S_IMODE(status.st_mode))


def explain(setting: Setting) -> None :
	print(f"\n{setting.name} ({'required' if setting.required else 'optional'})")
	print(textwrap.fill(setting.description, 100, initial_indent="  ", subsequent_indent="  ", break_long_words=False,
	                    break_on_hyphens=False))
	if setting.example :
		print(f"  Example: {setting.example}")


def ask(setting: Setting) -> str :
	"""What the user types, or the default. Empty means skip."""
	if setting.default :
		print(f"  Press Enter to use {setting.default}.")
	elif setting.required :
		print("  The bot can't run without this. If you skip it with Enter, the update stops.")
	else :
		print("  Press Enter to skip it. You won't be asked again; you can still add it to main.env yourself.")
	if setting.secret :
		print("  What you type stays hidden.")
	while True :
		value = (getpass if setting.secret else input)(f"{setting.name}: ")
		if value.isprintable() :
			return value if value.strip() else setting.default
		print("  That has a character in it that isn't text, for example from an arrow key. Please try again.")


def fill_in(settings: list[Setting], file: Path) -> None :
	"""Asks for each setting and saves every answer right away."""
	print(f"Settings missing in main.env: {len(settings)}. Each answer is saved right away.")
	for setting in settings :
		explain(setting)
		value = ask(setting)
		if value :
			append(file, f"{setting.name}={quote(value)}", {setting.name : value})
		elif not setting.required :
			append(file, f"#{setting.name}=", {})


def report(settings: list[Setting]) -> None :
	print("These settings are missing in main.env:")
	for setting in settings :
		explain(setting)
	print("\nTo fill them in, run: python -m scripts.check_env")


def check(file: Path, example: Path) -> int :
	settings = read_settings(example)
	todo = missing(settings, file)
	if todo and sys.stdin.isatty() :
		if not file.exists() and input("There is no main.env yet. Make one now? [Y/n] ").strip().lower() not in ("", "y", "yes") :
			return 1
		fill_in(todo, file)
		todo = missing(settings, file)
	elif todo :
		report(todo)
	needed = [setting.name for setting in todo if setting.required]
	if needed :
		print(f"\nThe bot can't run without: {', '.join(needed)}")
		return 1
	if not todo :
		print("No settings are missing in main.env.")
	return 0


def main(file: Path = ENV, example: Path = EXAMPLE) -> int :
	try :
		return check(file, example)
	except (KeyboardInterrupt, EOFError) :
		print("\nStopped. The answers you already gave are saved.")
	except (OSError, ValueError) as e :
		# A UnicodeError quotes the text it is about, and that can be a secret.
		reason = "it isn't UTF-8 text" if isinstance(e, UnicodeError) else e
		print(f"\nmain.env can't be read or changed: {reason}")
	return 1


if __name__ == "__main__" :
	sys.exit(main())
