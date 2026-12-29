import logging

import discord
from discord.ext import commands

from classes.access import AccessControl
from classes.ban import server_group
from classes.bans import Bans
from classes.configdata import ConfigData
from classes.queue import queue
from database.transactions.SuppressionTransactions import SuppressionTransactions
from database.transactions.TempBanTransactions import TempBanTransactions


class UnBanEvents(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    # ============================================================
    @commands.Cog.listener("on_member_unban")
    async def on_member_unban(self, guild, user):
        """Updates banlist when user is unbanned"""
        logging.info(f"{guild}: unbanned {user}, refreshing banlist")
        # PREMIUM: lift the copies of this ban in the owner's other servers. Queued before the record is updated
        # below, so a failure there cannot stop it.
        # The copies of a temporary ban always go with it: nothing else would ever lift them.
        was_temporary = TempBanTransactions().remove(user.id, guild.id)
        if was_temporary or (ConfigData().get_toggle(guild.id, "unban_sync") and AccessControl().is_premium(guild.id)):
            queue().add(server_group.share_unban(self.bot, guild, user))
        unique_id = user.id + guild.id
        try:
            async for entry in guild.audit_logs(action=discord.AuditLogAction.unban, limit=1):
                if entry.target.id == user.id:
                    reason = entry.reason
                    break
            else:
                reason = "Member was unbanned by the server with no reason provided"
        except discord.Forbidden:
            reason = "Member was unbanned by the server with no reason provided"
            logging.warning(f"{guild.name} ({guild.id}): missing audit-log permission, cannot determine unban reason for {user}")
            await guild.owner.send(f"Please give me the permission to view audit logs to get the reason for the unban of {user}")
        await Bans().revoke_bans(self.bot, unique_id, reason)
        await Bans().delete_ban(user.id, guild.id)
        # A ban removed by expiry or erasure stays suppressed only while it stands (DPIA action 12).
        SuppressionTransactions().clear(unique_id)
        # await Bans().update(self.bot)
        logging.info("List updated")


async def setup(bot):
    await bot.add_cog(UnBanEvents(bot))
