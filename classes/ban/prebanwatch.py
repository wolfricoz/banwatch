"""A server's choice about its pre-BanWatch bans: the bans made before BanWatch was added.

By default the sweep (classes.bans.Bans.check_guild_bans) imports a server's whole ban list. A server can opt out, in
the welcome message or with /config prebanwatch. Then:
  - the sweep does not add them: no record, no evidence request, no broadcast and no notice DM;
  - the ones it added before are permanently deleted, with their evidence, appeals and posted copies, without telling
    anyone. Each leaves a ban_suppressions row with the code OPT_OUT and the ban's created_at.
Opting back in marks those rows as RETURNING, and the next sweep imports the bans from Discord again. They are checked as
new ones but get their old created_at back (BanTransactions.add), so the lookup shows the original date and opting out and
in does not restart the retention period. Rows with another code (expiry, erasure) stay, so those bans don't come back.

Bans that are hidden, rejected, disputed or awaiting evidence are not deleted: other servers don't see them, and a new
import would undo a staff decision or drop a user's report. They follow the normal retention period.

Discord's ban list has no dates. Only the audit log (kept 45 days) can show that a ban was made after BanWatch joined.
While a server is opted out, the sweep therefore skips every ban it can't date to after the join; bans made while BanWatch
is there are handled by listeners/on_member_ban.py as always. Which stored bans count as pre-BanWatch:
see BanTransactions.get_prebanwatch().
"""
import asyncio
import logging

import discord

from classes.ban import retention
from classes.config.utils import ConfigUtils
from classes.configdata import ConfigData
from classes.queue import queue
from data.config.mappings import IMPORT_PREBANWATCH
from database.transactions.BanTransactions import BanTransactions
from database.transactions.SuppressionTransactions import SuppressionTransactions

# The flag: ban_suppressions.reason_code of a ban deleted because its server opted out.
OPT_OUT = "prebanwatch_opt_out"


# ============================================================
def opted_out(guild_id: int) -> bool :
	"""True when the server does not want its pre-BanWatch bans in BanWatch. Unset means they are imported."""
	return not ConfigData().get_toggle(guild_id, IMPORT_PREBANWATCH, default="ENABLED")


# ============================================================
async def banned_since_join(guild: discord.Guild) -> set[int] :
	"""Ids of the users the audit log shows were banned after BanWatch joined: these are not pre-BanWatch."""
	from classes.bans import recently_banned_ids
	joined_at = getattr(guild.me, "joined_at", None)
	if joined_at is None :
		return set()
	return await recently_banned_ids(guild, since=joined_at)


# ============================================================
async def _remove_flagged(bot, guild_id: int, ban_id: int) -> None :
	"""Removes one flagged ban with its posted copies, unless the server opted back in or the ban changed since."""
	if ban_id in await asyncio.to_thread(BanTransactions().get_flagged, guild_id, OPT_OUT) :
		await retention.remove_ban(bot, ban_id, OPT_OUT, silent=True)


# ============================================================
async def _queue_flagged(bot, guild_id: int) -> None :
	for ban_id in await asyncio.to_thread(BanTransactions().get_flagged, guild_id, OPT_OUT) :
		queue().add(_remove_flagged(bot, guild_id, ban_id), priority=0)


# ============================================================
async def remove(bot, guild: discord.Guild) -> int :
	"""Permanently deletes the server's stored pre-BanWatch bans, without a message to anyone. Returns how many.

	Every ban is flagged first, so one that is not deleted yet when the bot restarts is picked up by sync(). Bans without
	posted copies go at once; the others through the queue, because each copy is a call to Discord."""
	newer = await banned_since_join(guild)
	rows = [row for row in await asyncio.to_thread(BanTransactions().get_prebanwatch, guild.id) if row.uid not in newer]
	await asyncio.to_thread(SuppressionTransactions().add_bulk, {row.ban_id : row.created_at for row in rows},
	                        guild.id, OPT_OUT)
	plain = [row for row in rows if not row.has_copies]
	await asyncio.to_thread(BanTransactions().delete_permanent_bulk, [row.ban_id for row in plain],
	                        f"removed from BanWatch: {OPT_OUT}")
	for row in plain :
		BanTransactions().drop_from_cache(row)
	await _queue_flagged(bot, guild.id)
	logging.info(f"[prebanwatch] removing {len(rows)} bans of {guild.id}")
	return len(rows)


# ============================================================
async def sync(bot, guild_id: int) -> None :
	"""Run by the sweep before it reads the suppressions. Opted out: finishes removals that a restart cut short.
	Otherwise: marks flags that are left as returning, so the sweep imports those bans again."""
	if opted_out(guild_id) :
		await _queue_flagged(bot, guild_id)
	else :
		await asyncio.to_thread(SuppressionTransactions().mark_returning, guild_id, OPT_OUT)


# ============================================================
async def set_choice(bot, guild: discord.Guild, user, import_bans: bool) -> str :
	"""Saves the choice, applies it to the bans already stored and returns the reply for the person who made it."""
	# Saved first: a sweep that is importing right now checks it for every ban.
	ConfigData().add_key(guild.id, IMPORT_PREBANWATCH, "ENABLED" if import_bans else "DISABLED", overwrite=True)
	queue().add(ConfigUtils.log_change(guild, {IMPORT_PREBANWATCH : "imported" if import_bans else "not imported"},
	                                   user_name=user.mention))
	if import_bans :
		returning = await asyncio.to_thread(SuppressionTransactions().mark_returning, guild.id, OPT_OUT)
		message = ("✅ Bans made before BanWatch joined will be **imported** by the next scan, once a mod channel is set. "
		           "Scans run every two hours.")
		if returning :
			message += (f"\nThat includes {returning} removed by your earlier choice, if they are still on your ban list. "
			            "They keep their original date and are checked again, without their old evidence.")
		return message
	removed = await remove(bot, guild)
	message = "✅ Bans made before BanWatch joined will **not be imported**. Your bans on Discord don't change."
	if removed :
		message += (f"\n{removed} that were already imported are being **deleted from BanWatch**, with their evidence and "
		            "appeals. If you change this back with `/config prebanwatch`, BanWatch fetches the bans from Discord "
		            "again with their original date, but not the evidence.")
	return message


# ============================================================
async def respond(interaction: discord.Interaction, import_bans: bool) -> None :
	"""Handles the button or command: a long ban list takes longer than Discord's 3 seconds, so this defers."""
	await interaction.response.defer(ephemeral=True, thinking=True)
	message = await set_choice(interaction.client, interaction.guild, interaction.user, import_bans)
	await interaction.followup.send(message, ephemeral=True)
