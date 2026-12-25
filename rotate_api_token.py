r"""Rotates the API token BanWatch shares with AgeVerifier and Forum Manager (compliance/04-dpia.md, action 4).

AgeVerifier calls BanWatch's /bans API with the token in the X-Auth-Token header, and Forum Manager uses the
same token for the ban count (/bans/count/{user_id}). Every side has to change at once, so this writes a new
random token into all the env files in one step:

  BanWatch      main.env  API_TOKEN=...       (also removes the legacy RPSECSECRET line)
  AgeVerifier   .env      BANWATCH_TOKEN=...
  Forum Manager .env      BANWATCH_TOKEN=...  (only with --forummanager-env)

Pass --forummanager-env if Forum Manager uses the ban count; without it that file is left alone, and Forum
Manager's requests are refused until its BANWATCH_TOKEN is changed by hand.

Every file is checked and prepared before any is replaced, other lines and file permissions are kept, and the
token is never printed: only a short fingerprint, so you can check the files match. The bots read the token at
startup, so restart them afterwards (or pass --restart with their supervisor program names).

Usage, from the banwatch folder on the server (use your own paths and supervisor program names):
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env --restart banwatch ageverifier
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env \
      --forummanager-env ../forummanager/.env --restart banwatch ageverifier forummanager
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

BANWATCH_KEY = "API_TOKEN"
LEGACY_BANWATCH_KEY = "RPSECSECRET"
AGEVERIFIER_KEY = "BANWATCH_TOKEN"
FORUMMANAGER_KEY = "BANWATCH_TOKEN"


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
def _prepare(path: Path, content: str) -> Path :
	"""Writes `content` to a temp file next to `path` with the same permissions; returns the temp path."""
	handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
	with os.fdopen(handle, "w", encoding="utf-8", newline="") as file :
		file.write(content)
	shutil.copymode(path, temp)
	return Path(temp)


# ============================================================
def rotate(banwatch_env: Path, ageverifier_env: Path, token: str | None = None,
           forummanager_env: Path | None = None) -> str :
	"""Writes a new token to the env files (Forum Manager's only if given) and returns it. Raises before
	touching any file if one is missing; once every temp file is written, the replacements happen back to back."""
	targets = [(banwatch_env, BANWATCH_KEY, (LEGACY_BANWATCH_KEY,)), (ageverifier_env, AGEVERIFIER_KEY, ())]
	if forummanager_env is not None :
		targets.append((forummanager_env, FORUMMANAGER_KEY, ()))
	for path, _, _ in targets :
		if not path.is_file() :
			raise FileNotFoundError(f"{path} does not exist")
	token = token or new_token()
	contents = [(path, set_env_value(path.read_text(encoding="utf-8"), key, token, remove=remove))
	            for path, key, remove in targets]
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
def main(argv: list[str] | None = None) -> int :
	parser = argparse.ArgumentParser(description="Rotate the API token BanWatch shares with AgeVerifier "
	                                             "and Forum Manager.")
	parser.add_argument("--banwatch-env", type=Path, default=Path(__file__).resolve().parent / "main.env",
	                    help="BanWatch env file (default: main.env next to this script)")
	parser.add_argument("--ageverifier-env", type=Path, required=True,
	                    help="AgeVerifier's .env; required, since rotating one side only breaks its lookups")
	parser.add_argument("--forummanager-env", type=Path,
	                    help="Forum Manager's .env; pass it if Forum Manager uses the ban count")
	parser.add_argument("--restart", nargs="+", metavar="PROGRAM",
	                    help="supervisor programs to restart afterwards, e.g. "
	                         "--restart banwatch ageverifier forummanager")
	args = parser.parse_args(argv)

	try :
		token = rotate(args.banwatch_env, args.ageverifier_env, forummanager_env=args.forummanager_env)
	except (OSError, ValueError) as e :
		print(f"Not rotated: {e}", file=sys.stderr)
		return 1
	print(f"Rotated the API token (fingerprint {fingerprint(token)}) in:\n"
	      f"  {args.banwatch_env} ({BANWATCH_KEY})\n  {args.ageverifier_env} ({AGEVERIFIER_KEY})")
	if args.forummanager_env is not None :
		print(f"  {args.forummanager_env} ({FORUMMANAGER_KEY})")
	else :
		print(f"Forum Manager was not updated. If it uses the ban count it needs this token too: copy {BANWATCH_KEY} "
		      f"from {args.banwatch_env} to {FORUMMANAGER_KEY} in its .env and restart it. Next time, pass "
		      f"--forummanager-env.")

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
