"""Reads settings from main.env that the bot can do without.

main.py and the modules read these while they load, so an empty or mistyped one used to stop the whole start-up.
Here it only gives a warning. Settings the bot can't run without are marked [required] in .env.example instead.
"""
import logging
import os

from sentry_sdk.utils import BadDsn, Dsn


# ============================================================
def number(name: str, default: int | float) -> int | float :
	"""The setting as the same kind of number as `default`, or `default` if it is missing, empty or not a number."""
	value = (os.getenv(name) or "").strip()
	if not value :
		return default
	try :
		return type(default)(value)
	except ValueError :
		logging.warning(f"{name} in main.env is not a valid number, using {default}")
		return default


# ============================================================
def sentry_dsn() -> str :
	"""SENTRY_DSN, or an empty text (Sentry is then off) if it is missing, empty or not a DSN. Not None: with that,
	sentry_sdk.init reads SENTRY_DSN itself."""
	value = (os.getenv("SENTRY_DSN") or "").strip()
	try :
		if value :
			Dsn(value)
	except BadDsn :
		# The error can quote a part of the DSN, so it isn't logged.
		logging.warning("SENTRY_DSN in main.env is not a valid DSN, Sentry is off")
		return ""
	return value
