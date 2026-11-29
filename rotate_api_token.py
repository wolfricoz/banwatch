"""Rotates the shared API token between Banwatch and AgeVerifier (compliance/04-dpia.md, action 4).

AgeVerifier calls Banwatch's /bans API with the token in the X-Auth-Token header. Both sides have to change
at once, so this writes a new random token into both env files in one step:

  Banwatch    main.env  API_TOKEN=...       (also removes the legacy RPSECSECRET line)
  AgeVerifier .env      BANWATCH_TOKEN=...

Both files are prepared before either is replaced, other lines and file permissions are kept, and the token
is never printed: only a short fingerprint, so you can check both files match. Both bots read the token at
startup, so restart them afterwards (or pass --restart with their supervisor program names).

Usage, from the banwatch folder on the server:
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env
  venv/bin/python rotate_api_token.py --ageverifier-env ../ageverifier/.env --restart banwatch ageverifier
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
def rotate(banwatch_env: Path, ageverifier_env: Path, token: str | None = None) -> str :
	"""Writes a new token to both env files and returns it. Raises before touching either file if one is
	missing; once both temp files are written, the two replacements happen back to back."""
	for path in (banwatch_env, ageverifier_env) :
		if not path.is_file() :
			raise FileNotFoundError(f"{path} does not exist")
	token = token or new_token()
	banwatch_text = set_env_value(banwatch_env.read_text(encoding="utf-8"), BANWATCH_KEY, token,
	                              remove=(LEGACY_BANWATCH_KEY,))
	ageverifier_text = set_env_value(ageverifier_env.read_text(encoding="utf-8"), AGEVERIFIER_KEY, token)
	temps = []
	try :
		temps = [_prepare(banwatch_env, banwatch_text), _prepare(ageverifier_env, ageverifier_text)]
		os.replace(temps[0], banwatch_env)
		os.replace(temps[1], ageverifier_env)
	finally :
		for temp in temps :
			if temp.exists() :
				temp.unlink()
	return token


# ============================================================
def main(argv: list[str] | None = None) -> int :
	parser = argparse.ArgumentParser(description="Rotate the API token shared by Banwatch and AgeVerifier.")
	parser.add_argument("--banwatch-env", type=Path, default=Path(__file__).resolve().parent / "main.env",
	                    help="Banwatch env file (default: main.env next to this script)")
	parser.add_argument("--ageverifier-env", type=Path, required=True,
	                    help="AgeVerifier's .env; required, since rotating one side only breaks its lookups")
	parser.add_argument("--restart", nargs="+", metavar="PROGRAM",
	                    help="supervisor programs to restart afterwards, e.g. --restart banwatch ageverifier")
	args = parser.parse_args(argv)

	try :
		token = rotate(args.banwatch_env, args.ageverifier_env)
	except (OSError, ValueError) as e :
		print(f"Not rotated: {e}", file=sys.stderr)
		return 1
	print(f"Rotated the API token (fingerprint {fingerprint(token)}) in:\n"
	      f"  {args.banwatch_env} ({BANWATCH_KEY})\n  {args.ageverifier_env} ({AGEVERIFIER_KEY})")

	if not args.restart :
		print("Restart both bots so they pick up the new token.")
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
