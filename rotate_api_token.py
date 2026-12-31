r"""Rotates the API token BanWatch shares with its other apps (compliance/04-dpia.md, action 4).

AgeVerifier calls BanWatch's /bans API with the token in the X-Auth-Token header, Community Weaver uses the same
token for the ban count (/bans/count/{user_id}), and the Bot Dashboard uses it for /config. Every side has to
change at once, so this writes a new random token into all the env files in one step:

  BanWatch      main.env  API_TOKEN=...       (also removes the legacy RPSECSECRET line)
  AgeVerifier   .env      BANWATCH_TOKEN=...
  Community Weaver .env      BANWATCH_TOKEN=...  (only with --forummanager-env)
  Bot Dashboard .env      BANWATCH_KEY=...    (only with --dashboard-env)

The dashboard's .env also has a BANWATCH_TOKEN, but that is BanWatch's Discord bot token: it is never touched.

An app whose file is not passed keeps the old token, and its requests are refused until it is changed by hand;
the script prints a reminder for each. Every file is checked and prepared before any is replaced, and other
lines, owner, group and permissions are kept. If a file belongs to another user, such as the web server's, only
root can keep its owner, so run the script with sudo; without it nothing is changed. The token is never
printed: only a short fingerprint.

The bots read the token at startup, so restart them afterwards (or pass --restart with their supervisor program
names). The dashboard needs two steps by hand, in this order: `php artisan config:cache` in its folder, then a
restart of its queue and schedule workers. Leave those workers out of --restart, since it runs before the
config is cached again.

--check changes nothing: it says for each given file whether its token matches BanWatch's (match, differs or
not set). It reads the files only, so a running app or a cached dashboard config can still hold an older token.

Usage, from the banwatch folder on the server (use your own paths and supervisor program names):
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env --restart banwatch ageverifier
  sudo venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env \
      --forummanager-env ../forummanager/.env --dashboard-env /path/to/dashboard/.env \
      --restart banwatch ageverifier forummanager
  sudo venv/bin/python rotate_api_token.py --check --ageverifier-env ../ageverifier/.env \
      --forummanager-env ../forummanager/.env --dashboard-env /path/to/dashboard/.env
"""
import argparse
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

BANWATCH_KEY = "API_TOKEN"
LEGACY_BANWATCH_KEY = "RPSECSECRET"
AGEVERIFIER_KEY = "BANWATCH_TOKEN"
FORUMMANAGER_KEY = "BANWATCH_TOKEN"
# Not BANWATCH_TOKEN: in the dashboard's .env that is BanWatch's Discord bot token.
DASHBOARD_KEY = "BANWATCH_KEY"


# ============================================================
def new_token() -> str :
	return secrets.token_urlsafe(48)


# ============================================================
def fingerprint(token: str) -> str :
	"""First 8 hex characters of the token's SHA-256: enough to compare two files, useless to an attacker."""
	return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


# ============================================================
def _key_pattern(key: str) -> re.Pattern :
	return re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")


# ============================================================
def set_env_value(text: str, key: str, value: str, remove: tuple[str, ...] = ()) -> str :
	"""Returns `text` with `key` set to `value` (replacing every existing assignment, or appending one) and
	any `remove` keys deleted. Comments, blank lines and other keys are kept as they are."""
	newline = "\r\n" if "\r\n" in text else "\n"
	lines = text.splitlines()
	target = _key_pattern(key)
	dropped = [_key_pattern(name) for name in remove]
	output, written = [], False
	for line in lines :
		if any(pattern.match(line) for pattern in dropped) :
			continue
		if target.match(line) :
			if not written :
				output.append(f"{key}={value}")
				written = True
			continue
		output.append(line)
	if not written :
		output.append(f"{key}={value}")
	return newline.join(output) + newline


# ============================================================
def _keep_owner(path: Path, temp: str) -> None :
	"""Gives `temp` the owner and group of `path`. Raises if that isn't allowed, instead of changing the owner."""
	if not hasattr(os, "chown") :  # Windows
		return
	wanted, current = os.stat(path), os.stat(temp)
	if (wanted.st_uid, wanted.st_gid) == (current.st_uid, current.st_gid) :
		return
	try :
		os.chown(temp, wanted.st_uid, wanted.st_gid)
	except PermissionError as e :
		raise PermissionError(f"{path} belongs to another user or group, which only root can keep; "
		                      f"run this with sudo") from e


# ============================================================
def _prepare(path: Path, content: str) -> Path :
	"""Writes `content` to a temp file next to `path` with the same owner, group and permissions; returns the
	temp path. On failure the temp file is removed, since it holds the token."""
	handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
	try :
		with os.fdopen(handle, "w", encoding="utf-8", newline="") as file :
			file.write(content)
		_keep_owner(path, temp)
		shutil.copymode(path, temp)
	except BaseException :
		os.unlink(temp)
		raise
	return Path(temp)


# ============================================================
def _resolve(paths: list[Path]) -> list[Path] :
	"""The real files behind `paths`, so a symlinked .env stays a symlink. Raises if one is missing or given twice:
	the same variable can mean something else in another app's file."""
	resolved = []
	for path in paths :
		if not path.is_file() :
			raise FileNotFoundError(f"{path} does not exist")
		real = path.resolve()
		if real in resolved :
			raise ValueError(f"{path} was given for more than one app")
		resolved.append(real)
	return resolved


# ============================================================
def rotate(banwatch_env: Path, ageverifier_env: Path, token: str | None = None,
           forummanager_env: Path | None = None, dashboard_env: Path | None = None) -> str :
	"""Writes a new token to the env files (Community Weaver's and the dashboard's only if given) and returns it.
	Raises before touching any file if one is missing or can't be replaced; once every temp file is written, the
	replacements happen back to back."""
	targets = [(banwatch_env, BANWATCH_KEY, (LEGACY_BANWATCH_KEY,)), (ageverifier_env, AGEVERIFIER_KEY, ())]
	if forummanager_env is not None :
		targets.append((forummanager_env, FORUMMANAGER_KEY, ()))
	if dashboard_env is not None :
		targets.append((dashboard_env, DASHBOARD_KEY, ()))
	paths = _resolve([path for path, _, _ in targets])
	token = token or new_token()
	contents = [(path, set_env_value(path.read_text(encoding="utf-8"), key, token, remove=remove))
	            for path, (_, key, remove) in zip(paths, targets)]
	temps = []
	try :
		# One at a time, so a failure halfway still cleans up the temp files (with the token) already written.
		for path, content in contents :
			temps.append(_prepare(path, content))
		for temp, (path, _) in zip(temps, contents) :
			os.replace(temp, path)
	finally :
		for temp in temps :
			if temp.exists() :
				temp.unlink()
	return token


# ============================================================
def check(banwatch_env: Path, others: list[tuple[Path, str]]) -> list[tuple[Path, str, str]] :
	"""Compares each (path, key) in `others` with BanWatch's token, read-only. Returns (path, key, result) with
	result "match", "differs" or "not set"; BanWatch's own file is only listed, as "not set", when it has none."""
	_resolve([banwatch_env, *(path for path, _ in others)])
	banwatch = dotenv_values(banwatch_env, encoding="utf-8")
	expected = banwatch.get(BANWATCH_KEY) or banwatch.get(LEGACY_BANWATCH_KEY)
	results = [] if expected else [(banwatch_env, BANWATCH_KEY, "not set")]
	for path, key in others :
		value = dotenv_values(path, encoding="utf-8").get(key)
		results.append((path, key, "not set" if not value else "match" if value == expected else "differs"))
	return results


# ============================================================
def _run_check(banwatch_env: Path, others: list[tuple[Path, str]]) -> int :
	"""Prints the --check results; returns 0 only if every file matches."""
	try :
		results = check(banwatch_env, others)
	except (OSError, ValueError) as e :
		print(f"Not checked: {e}", file=sys.stderr)
		return 1
	print(f"Compared with the API token in {banwatch_env}; nothing was changed:")
	for path, key, result in results :
		print(f"  {path} ({key}): {result}")
	return 0 if all(result == "match" for _, _, result in results) else 1


# ============================================================
def _print_reminders(args: argparse.Namespace) -> None :
	"""What still has to be done by hand for Community Weaver and the dashboard."""
	if args.forummanager_env is None :
		print(f"Community Weaver was not updated. If it uses the ban count it needs this token too: copy {BANWATCH_KEY} "
		      f"from {args.banwatch_env} to {FORUMMANAGER_KEY} in its .env and restart it. Next time, pass "
		      f"--forummanager-env.")
	if args.dashboard_env is None :
		print(f"The Bot Dashboard was not updated. It needs this token too: copy {BANWATCH_KEY} from "
		      f"{args.banwatch_env} to {DASHBOARD_KEY} in its .env (not to BANWATCH_TOKEN, which is the Discord bot "
		      f"token there). Next time, pass --dashboard-env.")
	print("The dashboard keeps using the old token until you run `php artisan config:cache` in its folder and then "
	      "restart its queue and schedule workers.")


# ============================================================
def main(argv: list[str] | None = None) -> int :
	parser = argparse.ArgumentParser(description="Rotate the API token BanWatch shares with AgeVerifier, "
	                                             "Community Weaver and the Bot Dashboard.")
	parser.add_argument("--banwatch-env", type=Path, default=Path(__file__).resolve().parent / "main.env",
	                    help="BanWatch env file (default: main.env next to this script)")
	parser.add_argument("--ageverifier-env", type=Path,
	                    help="AgeVerifier's .env; required to rotate, since rotating one side only breaks its lookups")
	parser.add_argument("--forummanager-env", type=Path,
	                    help="Community Weaver's .env; pass it if Community Weaver uses the ban count")
	parser.add_argument("--dashboard-env", type=Path,
	                    help=f"the Bot Dashboard's .env; only {DASHBOARD_KEY} is changed. Run `php artisan "
	                         f"config:cache` there afterwards and restart its workers")
	parser.add_argument("--restart", nargs="+", metavar="PROGRAM",
	                    help="supervisor programs to restart afterwards, e.g. "
	                         "--restart banwatch ageverifier forummanager")
	parser.add_argument("--check", action="store_true",
	                    help="change nothing; say for each given env file whether its token matches BanWatch's")
	args = parser.parse_args(argv)
	others = [(path, key) for path, key in ((args.ageverifier_env, AGEVERIFIER_KEY),
	                                        (args.forummanager_env, FORUMMANAGER_KEY),
	                                        (args.dashboard_env, DASHBOARD_KEY)) if path is not None]

	if args.check :
		if args.restart :
			parser.error("--check changes nothing, so it can't be used with --restart")
		if not others :
			parser.error("--check needs at least one env file to compare, e.g. --dashboard-env")
		return _run_check(args.banwatch_env, others)
	if args.ageverifier_env is None :
		parser.error("the following arguments are required: --ageverifier-env")

	try :
		token = rotate(args.banwatch_env, args.ageverifier_env, forummanager_env=args.forummanager_env,
		               dashboard_env=args.dashboard_env)
	except (OSError, ValueError) as e :
		print(f"Not rotated: {e}", file=sys.stderr)
		return 1
	print(f"Rotated the API token (fingerprint {fingerprint(token)}) in:")
	for path, key in [(args.banwatch_env, BANWATCH_KEY), *others] :
		print(f"  {path} ({key})")
	_print_reminders(args)

	if not args.restart :
		print("Restart the bots so they pick up the new token.")
		return 0
	failed = False
	for program in args.restart :
		result = subprocess.run(["sudo", "supervisorctl", "restart", program])
		failed = failed or result.returncode != 0
	if failed :
		print("A restart failed; restart the remaining bots by hand.", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__" :
	sys.exit(main())
