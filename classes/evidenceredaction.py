"""Replacing a picture of stored evidence with a redacted copy that staff made on the website.

Banwatch keeps an evidence picture in up to three places, and the original has to leave all of them:

  - the evidence channel, which holds the file that proof.attachments links to (replace_file);
  - posts in the review queue: they carry their own copy, also after a decision (after_replace);
  - the ban's thread: it holds the link, and Discord's preview of it (after_replace).

The mark of the evidence does not change. What a server's moderators saved themselves can't be taken back.
"""
import asyncio
import io
import logging
import re
from pathlib import PurePosixPath

import discord
from discord_py_utilities.messages import send_message

from classes import evidencereview, staffcopies
from database.current import Proof
from database.transactions.ProofTransactions import WAITING, ProofTransactions
from database.transactions.StaffChannelMessageTransactions import StaffChannelMessageTransactions

NOT_FOUND = "This picture could not be found in the evidence channel, so it can't be replaced."
FAILED = "Discord did not accept the redacted picture. Nothing was changed."
# Two edits of one message at the same time would each put back what the other replaced. evidencereview.repost() holds it
# too: it must not post a picture it read before the original was replaced.
file_lock = asyncio.Lock()


# ============================================================
def has_file(evidence: Proof, file_id: int) -> bool :
	return any(_file_id(link) == file_id for link in evidence.get_attachments())


# ============================================================
def _file_id(link: str) -> int | None :
	match = re.search(r"/attachments/\d+/(\d+)/", link)
	return int(match.group(1)) if match else None


# ============================================================
async def replace_file(bot, proof_id: int, file_id: int, image: bytes, staff_id: int) -> str | None :
	"""Puts the redacted picture in the place of the original, in the evidence channel and in the database. Returns why it
	could not, or None when it is done. Runs on the bot's own loop."""
	async with file_lock :
		evidence = ProofTransactions().get_one(proof_id)
		if evidence is None :
			return evidencereview.GONE
		if not has_file(evidence, file_id) :
			return evidencereview.CHANGED
		try :
			message = await _find_message(bot, evidence, file_id)
			if message is None :
				return NOT_FOUND
			original = next(file for file in message.attachments if file.id == file_id)
			name = f"{PurePosixPath(original.filename).stem.removesuffix('-redacted')}-redacted.png"
			redacted = discord.File(io.BytesIO(image), filename=name)
			before = {file.id for file in message.attachments}
			edited = await message.edit(attachments=[redacted if file is original else file for file in message.attachments])
		except discord.HTTPException as e :
			logging.warning(f"Could not replace file {file_id} of evidence {proof_id}: {e}")
			return FAILED
		link = next(file.url for file in edited.attachments if file.id not in before)
		if not ProofTransactions().replace_attachment(proof_id, f"/{file_id}/", link) :
			return evidencereview.GONE
	logging.info(f"File {file_id} of evidence {proof_id} replaced with a redacted copy by {staff_id}")
	return None


# ============================================================
async def _find_message(bot, evidence: Proof, file_id: int) -> discord.Message | None :
	"""Banwatch's own message in the evidence channel that holds the file."""
	channel = await staffcopies.find_channel(bot, staffcopies.evidence_channel_id())
	if channel is None :
		return None
	for message_id in await staffcopies.find_stored_evidence(bot, channel, evidence) :
		try :
			message = await channel.fetch_message(message_id)
		except discord.NotFound :
			continue
		if message.author.id == bot.user.id and any(file.id == file_id for file in message.attachments) :
			return message
	return None


# ============================================================
async def after_replace(bot, proof_id: int, staff: str) -> None :
	"""Removes the other copies of the original, and posts the evidence again where it still belongs."""
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None :
		return
	left = await _delete_review_posts(bot, evidence)
	# Evidence from before thread copies were recorded: its copy can't be found.
	untracked = evidence.thread_messages is None and evidence.submitted_by is None and evidence.ban.message
	if evidence.get_thread_messages() and await evidencereview.delete_recorded(bot, evidence) or untracked :
		left.append(f"the ban's thread: <#{evidence.ban.message}>")
	evidence = ProofTransactions().get_one(proof_id)
	if evidence is None :
		return
	if evidence.status in WAITING :
		await evidencereview.post(bot, evidence)
	await evidencereview.share_in_thread(bot, evidence)
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return
	note = f" The original may still be in {' and in '.join(left)}. Please check it and delete it by hand." if left else ""
	await staffcopies.track(evidence.ban_id, await send_message(
		channel, f"A picture of evidence `{evidence.id}` of ban `{evidence.ban_id}` was replaced with a redacted copy by "
		         f"{staff}.{note}"))


# ============================================================
async def _delete_review_posts(bot, evidence: Proof) -> list[str] :
	"""Deletes the open and the closed review posts of this evidence. Returns the places that could not be checked."""
	channel = bot.get_channel(bot.BANCHANNEL)
	if channel is None :
		return ["the review channel"]
	left = []
	for row in StaffChannelMessageTransactions().get_by_ban_id(evidence.ban_id) :
		if row.channel_id != channel.id :
			continue
		try :
			message = await channel.fetch_message(row.message_id)
		except discord.NotFound :
			continue
		except discord.HTTPException as e :
			logging.warning(f"Could not check staff message {row.message_id}: {e}")
			left.append(f"message `{row.message_id}` in this channel")
			continue
		# The footer names the evidence: evidencereview.review_embed and close_post.
		footer = (message.embeds[0].footer.text or "") if message.embeds else ""
		if footer.startswith(f"Evidence {evidence.id} |") and not await staffcopies.delete_message(channel, message.id) :
			left.append(f"message `{message.id}` in this channel")
	ProofTransactions().set_messages(evidence.id, review_message_id=None)
	return left
