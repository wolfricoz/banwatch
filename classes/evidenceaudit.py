"""The evidence audit behind /staff audit_evidence (compliance/04-dpia.md, action 10, risk 5.3).

Evidence can carry more personal data than a ban needs: real names, contact details, other users in a
screenshot. Two checks, both read-only:

  Text check: every evidence text through the same content rules as ban reasons (flagged terms, then the
  PII heuristics), listing the entries that hit.
  Random sample: a handful of entries, chosen at random, for a person to review, screenshots included.
  Images cannot be checked automatically, so this is the only check they get.

The report quotes evidence text, so the command sends it to the staff member who ran it only. Attachment URLs
are Discord CDN links that expire; each entry also links the ban's evidence thread in the approved channel.
build_report() takes plain data so it can be tested without a bot.
"""
import asyncio
import json
import random
from dataclasses import dataclass, field

from classes.ban.BanChecker import BanChecker
from database.transactions.ProofTransactions import ProofTransactions

DEFAULT_SAMPLE = 20
TEXT_PREVIEW = 120


@dataclass
class Entry :
	proof_id: int
	ban_id: int
	text: str
	attachments: list[str] = field(default_factory=list)
	approved_message: int | None = None


@dataclass
class Finding :
	entry: Entry
	rule: str
	detail: str = ""


# ============================================================
def to_entries(rows) -> list[Entry] :
	entries = []
	for proof_id, ban_id, text, attachments, approved_message in rows :
		try :
			urls = json.loads(attachments) if attachments else []
		except (TypeError, ValueError) :
			urls = []
		entries.append(Entry(proof_id, ban_id, text or "", urls if isinstance(urls, list) else [], approved_message))
	return entries


# ============================================================
async def check_texts(entries: list[Entry], terms: dict[str, list]) -> list[Finding] :
	"""Entries whose text hits a flagged term or the PII heuristics."""
	findings = []
	for count, entry in enumerate(entries, 1) :
		if count % 500 == 0 :
			await asyncio.sleep(0)
		if not entry.text.strip() :
			continue
		verdict = await BanChecker.content_verdict(entry.text, terms=terms)
		if verdict is not None :
			_, rule, detail = verdict
			findings.append(Finding(entry, rule, detail))
	return findings


# ============================================================
def pick_sample(entries: list[Entry], size: int, rng: random.Random | None = None) -> list[Entry] :
	"""Up to `size` random entries, preferring ones with attachments, since screenshots get no other check."""
	rng = rng or random.Random()
	with_files = [entry for entry in entries if entry.attachments]
	pool = with_files if len(with_files) >= size else entries
	return rng.sample(pool, min(size, len(pool)))


# ============================================================
async def run(sample_size: int = DEFAULT_SAMPLE) -> tuple[list[Finding], list[Entry], int] :
	"""Loads the evidence and the flagged terms once, then runs both checks."""
	entries = to_entries(await asyncio.to_thread(ProofTransactions().get_for_audit))
	terms = await asyncio.to_thread(BanChecker.load_terms)
	return await check_texts(entries, terms), pick_sample(entries, sample_size), len(entries)


# ============================================================
def _thread_link(entry: Entry, guild_id: int | None) -> str :
	if guild_id and entry.approved_message :
		return f"https://discord.com/channels/{guild_id}/{entry.approved_message}"
	return "no approved-channel thread"


# ============================================================
def _preview(text: str, length: int = TEXT_PREVIEW) -> str :
	text = " ".join(text.split())
	return text if len(text) <= length else text[:length - 1] + "…"


# ============================================================
def build_report(findings: list[Finding], sample: list[Entry], total: int, guild_id: int | None) -> tuple[str, str] :
	"""The summary message and the full report for the attached file."""
	by_rule = {}
	for finding in findings :
		by_rule[finding.rule] = by_rule.get(finding.rule, 0) + 1
	counts = ", ".join(f"{rule}: {count}" for rule, count in sorted(by_rule.items())) or "none"
	message = (f"**Evidence audit:** {total} evidence entries checked. {len(findings)} hit a content rule ({counts}). "
	           f"{len(sample)} entries sampled for you to review by hand, screenshots included. Details in the "
	           f"attached file; nothing was changed.")
	lines = ["# Evidence audit", "",
	         "## Text check: entries that hit a content rule", "proof_id | ban_id | rule | evidence text"]
	lines += [f"{f.entry.proof_id} | {f.entry.ban_id} | {f.rule}{f' ({f.detail})' if f.detail else ''} | "
	          f"{_preview(f.entry.text)}" for f in findings] or ["(none)"]
	lines += ["", "## Random sample: review these by hand",
	          "Check for real names, contact details, documents, and other users visible in screenshots. "
	          "Attachment links may have expired; the thread link shows the files in the approved channel.", ""]
	for entry in sample :
		lines.append(f"proof {entry.proof_id} | ban {entry.ban_id} | thread: {_thread_link(entry, guild_id)}")
		lines.append(f"  text: {_preview(entry.text) or '(none)'}")
		lines += [f"  file: {url}" for url in entry.attachments]
	return message[:2000], "\n".join(lines) + "\n"
