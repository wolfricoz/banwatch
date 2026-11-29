"""What Banwatch lets Sentry see (sentry-sdk 3.x). Used by main.py's sentry_sdk.init().

Ban reasons are allegations about identifiable people (compliance/04-dpia.md, risk 5.8). They must not
reach Sentry, which is for stack traces. Three layers keep them out:

1. DATA_COLLECTION turns off what the SDK collects on its own: user identity and IP, HTTP bodies and IP
   headers. Stack-frame variables are allowlisted: every variable name is kept, but only names that mark
   an id, count or status keep their value. A denylist is not enough here: a discord.BanEntry or a Bans
   row in a variable called `entry` or `ban` serialises with the reason in it, under any name.
2. main.py sends only WARNING+ log records as breadcrumbs and turns Sentry Logs off, so the routine
   INFO stream (which names users and servers) never leaves the machine.
3. scrub_event / scrub_breadcrumb are the backstop: any string that still carries "reason: ..." or
   "reason=..." (a discord.BanEntry repr, a log line, an exception message) has everything after the
   marker replaced. Over-filtering a debugging string is fine; leaking an allegation is not.

redact_arguments() is for the command context Banwatch attaches to its own events (modules/logs.py).
"""
import re
from typing import Any

FILTERED = "[Filtered]"

# Terms are matched partially and case-insensitively by the SDK; its built-in denylist (auth, token, secret,
# password, key, session, ...) applies on top, even in allowlist mode. Careful with short terms: "id" would
# also match "evidence", so ids are matched as "_id", "uid" and "gid".
_SAFE_VARIABLE_TERMS = ["_id", "uid", "gid", "count", "status", "index", "priority", "attempt", "total",
                        "current", "page", "limit", "maximum", "level"]
_IP_TERMS = ["forwarded", "-ip", "remote-", "via", "-user"]

DATA_COLLECTION = {
	"user_info"            : False,
	"http_bodies"          : [],
	"http_headers"         : {"request": {"mode": "denylist", "terms": _IP_TERMS}},
	"cookies"              : {"mode": "denylist", "terms": _IP_TERMS},
	"url_query_params"     : {"mode": "denylist", "terms": _IP_TERMS},
	"queues"               : False,
	"gen_ai"               : {"inputs": False, "outputs": False},
	"mcp"                  : {"inputs": False, "outputs": False},
	"stack_frame_variables": {"mode": "allowlist", "terms": _SAFE_VARIABLE_TERMS},
}

# "reason: x", "reason x", "reason=x", "reason='x'", "with reason:\nx". Everything after the marker goes,
# newlines included, because a reason is often the last and longest part of the line.
_REASON = re.compile(r"(\breason\b\s*[:=]?\s*)\S.*", re.IGNORECASE | re.DOTALL)

# Slash-command options that hold free text written by a moderator or a banned user.
_FREE_TEXT_OPTIONS = ("reason", "text", "message", "evidence", "proof", "note", "description", "appeal")


# ============================================================
def scrub_text(text: Any) -> Any :
	"""Replaces whatever follows a 'reason' marker. Non-strings are returned unchanged."""
	if not isinstance(text, str) :
		return text
	return _REASON.sub(lambda match : match.group(1) + FILTERED, text)


# ============================================================
def _scrub(value: Any) -> Any :
	"""scrub_text applied to every string in a nested dict/list, as found in frame vars and contexts."""
	if isinstance(value, str) :
		return scrub_text(value)
	if isinstance(value, dict) :
		return {key : _scrub(item) for key, item in value.items()}
	if isinstance(value, list) :
		return [_scrub(item) for item in value]
	return value


# ============================================================
def scrub_breadcrumb(crumb: dict, hint: dict) -> dict :
	"""before_breadcrumb hook."""
	if "message" in crumb :
		crumb["message"] = scrub_text(crumb["message"])
	if "data" in crumb :
		crumb["data"] = _scrub(crumb["data"])
	return crumb


# ============================================================
def scrub_event(event: dict, hint: dict) -> dict :
	"""before_send hook: scrubs messages, exception values, frame variables, breadcrumbs and contexts."""
	if "message" in event :
		event["message"] = scrub_text(event["message"])
	logentry = event.get("logentry")
	if isinstance(logentry, dict) :
		for key in ("message", "formatted") :
			if key in logentry :
				logentry[key] = scrub_text(logentry[key])
		if "params" in logentry :
			logentry["params"] = _scrub(logentry["params"])

	for exception in (event.get("exception") or {}).get("values") or [] :
		if "value" in exception :
			exception["value"] = scrub_text(exception["value"])
		for frame in (exception.get("stacktrace") or {}).get("frames") or [] :
			if "vars" in frame :
				frame["vars"] = _scrub(frame["vars"])

	for thread in (event.get("threads") or {}).get("values") or [] :
		for frame in (thread.get("stacktrace") or {}).get("frames") or [] :
			if "vars" in frame :
				frame["vars"] = _scrub(frame["vars"])

	breadcrumbs = event.get("breadcrumbs")
	if isinstance(breadcrumbs, dict) and "values" in breadcrumbs :
		breadcrumbs["values"] = [scrub_breadcrumb(crumb, {}) for crumb in breadcrumbs["values"]]

	for key in ("contexts", "extra") :
		if key in event :
			event[key] = _scrub(event[key])
	return event


# ============================================================
def redact_arguments(options: list[dict] | None) -> str :
	"""Slash-command options as 'name: value', with free-text values replaced. Used for Sentry only;
	the local log file keeps the full arguments for 7 days."""
	try :
		return ", ".join(
			f"{option['name']}: {FILTERED if option['name'] in _FREE_TEXT_OPTIONS else option['value']}"
			for option in options)
	except (KeyError, TypeError) :
		return "No data"
