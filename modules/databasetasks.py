import asyncio
import logging
from datetime import UTC, datetime, timedelta

from discord.ext import commands, tasks

from classes import staffcopies
from database.transactions.BanTransactions import BanTransactions
from database.transactions.ServerTransactions import ServerTransactions


class DatabaseTasks(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.delete_old_bans.start()

    # ============================================================
    def cog_unload(self):
        self.delete_old_bans.cancel()

    # ============================================================
    @tasks.loop(hours=2)
    async def delete_old_bans(self):
        bans = BanTransactions().get_deleted_bans()
        servers = ServerTransactions().get_deleted()
        logging.info(f"Checking soft-deleted entries for removal")
        for ban in bans:
            await asyncio.sleep(0.1)
            if ban.deleted_at is None:
                continue
            if ban.deleted_at.replace(tzinfo=UTC)  < datetime.now(tz=UTC) - timedelta(days=30):
                # Banwatch's own Discord copies go with the record (DPIA action 8). First, while the row still
                # holds the approved-message id; a Discord failure is logged and must not block the deletion.
                try:
                    await staffcopies.delete_copies(self.bot, ban.ban_id, ban.message)
                except Exception as e:
                    logging.error(f"Could not delete the staff copies of ban {ban.ban_id}: {e}", exc_info=True)
                BanTransactions().delete_permanent(
                    ban, reason=f"30 days after the unban; soft-deleted {ban.deleted_at:%Y-%m-%d %H:%M %z}")
        for server in servers:
            if server.deleted_at.replace(tzinfo=UTC) < datetime.now(tz=UTC) - timedelta(days=30):
                # The server's ban records go with it, so their Discord copies and evidence have to go first.
                for ban_id, message in BanTransactions().get_approved_messages(server.id):
                    await asyncio.sleep(0.1)
                    try:
                        await staffcopies.delete_copies(self.bot, ban_id, message)
                    except Exception as e:
                        logging.error(f"Could not delete the staff copies of ban {ban_id}: {e}", exc_info=True)
                try:
                    ServerTransactions().delete_permanent(server)
                except Exception as e:
                    logging.error(f"Failed to delete permanent for {server}", exc_info=True)

    # ============================================================
    @delete_old_bans.before_loop
    async def before_queue(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(DatabaseTasks(bot))
