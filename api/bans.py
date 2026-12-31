# my_discord_bot/routes/example_routes.py
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from api.auth.auth import Auth
from database.transactions.BanTransactions import BanTransactions

router = APIRouter()


class BanRequest(BaseModel) :
	id: int
	token: str


@router.get("/example")
async def example_route() :
	return {"message" : "Hello from the example route!"}


# ============================================================
@router.post("/bans/get/", )
async def bans_get(ban_request: BanRequest, request: Request) :
	if not await Auth(request).verify() :
		# the error is usually raised in the verify function, but this is just a final catch.
		raise HTTPException(status_code=403)
	# The log lines below leave out the token, the user ID and the bans (the messages hold the ban reasons).
	bans = BanTransactions().get_all_user(ban_request.id)
	bans = {ban.ban_id : ban.message for ban in bans if ban.message is not None}
	if bans is None or len(bans) < 1:
		# INFO, not WARNING: no bans is a normal answer, and warnings are sent along to Sentry as breadcrumbs.
		logging.info(f"{request.client.host} requested a user's bans: none found")
		raise HTTPException(404, detail="No bans found for this user id")
	logging.info(f"{request.client.host} requested a user's bans: returned {len(bans)}")
	return bans


# ============================================================
@router.get("/bans/count/{user_id}", )
async def bans_count(user_id: int, request: Request) :
	# Only for the operator's own bots, AgeVerifier and Community Weaver. If this goes public it needs rate limiting.
	if not await Auth(request).verify() :
		# the error is usually raised in the verify function, but this is just a final catch.
		raise HTTPException(status_code=403)
	# Discord IDs are 17 to 20 digits (a snowflake is a 64-bit number); anything else can't be a user.
	if user_id <= 0 or not 17 <= len(str(user_id)) <= 20 :
		raise HTTPException(404)
	ban_count = BanTransactions().count_all_user(user_id)
	return {"bans" : ban_count}