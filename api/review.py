"""Staff decisions made on the website: evidence, pending bans, and a server's request to remove its evidence.

The website reads the database itself, but every change goes through here, so the bot stays the only one that writes
these decisions and the copies in Discord follow. The caller is trusted to have checked the person's login; whether
that person is Banwatch staff, and whether the evidence is that server's, is checked again here.
"""
import asyncio
import base64
import binascii
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from api.auth.auth import Auth
from classes import banreview, evidenceredaction, evidencereview
from classes.access import AccessControl
from classes.queue import queue
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ProofTransactions import ProofTransactions

router = APIRouter()

PNG = b"\x89PNG\r\n\x1a\n"
# Seconds to wait for Discord to take a picture. The website waits a little longer than this.
UPLOAD_TIMEOUT = 45


class EvidenceDecision(BaseModel) :
	"""A staff decision on evidence. `expected` is the mark shown when they decided."""
	staff_id: int
	action: Literal["public", "confidential", "hidden", "delete"]
	expected: str


class Redaction(BaseModel) :
	"""A redacted copy (PNG, base64) of one picture of evidence. file_id is its Discord attachment id."""
	staff_id: int
	file_id: int
	image: str = Field(max_length=8_000_000)


class RemovalRequest(BaseModel) :
	"""A server's request to remove its own evidence."""
	user_id: int
	guild_id: int


class BanDecision(BaseModel) :
	"""A staff decision on a pending ban. reason and inform are only used when hiding."""
	staff_id: int
	action: Literal["approve", "verify", "hide"]
	reason: str | None = Field(default=None, max_length=1000)
	inform: bool = False


# ============================================================
async def _verify(request: Request) -> None :
	if not await Auth(request).verify() :
		# the error is usually raised in the verify function, but this is just a final catch.
		raise HTTPException(status_code=403)


# ============================================================
def _require_staff(staff_id: int) -> None :
	if not AccessControl().access_all(staff_id) :
		logging.warning(f"Website decision refused: {staff_id} is not Banwatch staff.")
		raise HTTPException(status_code=403, detail="Only BanWatch staff can do this.")


# ============================================================
@router.post("/evidence/{proof_id}/review")
async def review_evidence(proof_id: int, decision: EvidenceDecision, request: Request) :
	"""Marks or deletes evidence. 409 when someone else decided first."""
	await _verify(request)
	_require_staff(decision.staff_id)
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None :
		raise HTTPException(status_code=404, detail=evidencereview.GONE)
	bot = request.app.state.bot
	staff = f"<@{decision.staff_id}> on the website"
	if decision.action == "delete" :
		if not evidencereview.delete(proof_id, decision.staff_id, decision.expected) :
			raise HTTPException(status_code=409, detail=evidencereview.CHANGED)
		# The bot runs on its own loop in another thread: Discord work goes through its queue.
		queue().add(evidencereview.after_delete(bot, evidence, staff), priority=2)
		return {"message" : "Evidence deleted."}
	if not evidencereview.mark(proof_id, decision.action, decision.staff_id, decision.expected) :
		raise HTTPException(status_code=409, detail=evidencereview.CHANGED)
	queue().add(evidencereview.after_mark(bot, proof_id, staff), priority=2)
	return {"message" : f"Evidence marked {evidencereview.LABELS[decision.action].lower()}."}


# ============================================================
@router.post("/evidence/{proof_id}/redact")
async def redact_evidence(proof_id: int, redaction: Redaction, request: Request) :
	"""Replaces a picture with its redacted copy. Answers once Discord has it, because the original is gone after that."""
	await _verify(request)
	_require_staff(redaction.staff_id)
	try :
		image = base64.b64decode(redaction.image, validate=True)
	except binascii.Error :
		image = b""
	if not image.startswith(PNG) :
		raise HTTPException(status_code=422, detail="The redacted image must be a PNG.")
	bot = request.app.state.bot
	# The bot runs on its own loop in another thread, and its Discord connection only works there.
	replacing = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
		evidenceredaction.replace_file(bot, proof_id, redaction.file_id, image, redaction.staff_id), bot.loop))
	# Not wait_for: that would cancel an upload that Discord may already have accepted.
	done, _ = await asyncio.wait({replacing}, timeout=UPLOAD_TIMEOUT)
	if not done :
		raise HTTPException(status_code=409, detail="Discord is slow. The picture may still be replaced: check it in a minute.")
	if refusal := replacing.result() :
		raise HTTPException(status_code=404 if refusal == evidencereview.GONE else 409, detail=refusal)
	queue().add(evidenceredaction.after_replace(bot, proof_id, f"<@{redaction.staff_id}> on the website"), priority=2)
	return {"message" : "Picture replaced with the redacted one."}


# ============================================================
@router.post("/evidence/{proof_id}/removal")
async def request_removal(proof_id: int, removal: RemovalRequest, request: Request) :
	"""Hides a server's own evidence from other servers and asks staff to delete it."""
	await _verify(request)
	evidence = ProofTransactions().get_one(proof_id)
	if refusal := evidencereview.removal_refusal(evidence, removal.guild_id) :
		# The code must not tell a server more than the text: other servers' evidence is always "not found".
		raise HTTPException(status_code=409 if refusal == evidencereview.ALREADY_REQUESTED else 404, detail=refusal)
	if not evidencereview.request_removal(proof_id, removal.user_id, evidence.status) :
		raise HTTPException(status_code=409, detail=evidencereview.CHANGED)
	queue().add(evidencereview.after_removal_request(request.app.state.bot, proof_id), priority=2)
	return {"message" : "Removal requested. Other servers no longer see this evidence."}


# ============================================================
@router.post("/bans/{ban_id}/review")
async def review_ban(ban_id: int, decision: BanDecision, request: Request) :
	"""Approves, verifies or hides a pending ban. The bot carries it out from its queue."""
	await _verify(request)
	_require_staff(decision.staff_id)
	bot = request.app.state.bot
	if refusal := banreview.refusal(bot, BanTransactions().get(ban_id, override=True), decision.action) :
		raise HTTPException(status_code=409, detail=refusal)
	queue().add(banreview.decide(bot, ban_id, decision.action, decision.staff_id, decision.reason, decision.inform),
	            priority=2)
	return {"message" : {"approve" : "Ban approved. It is being shared with other servers.",
	                     "verify"  : "Ban verified. It is being shared with other servers.",
	                     "hide"    : "Ban hidden."}[decision.action]}
