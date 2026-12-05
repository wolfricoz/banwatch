import logging

import discord

from classes.configer import Configer
from classes.devroom import notify_audit
from classes.queue import queue


async def blacklist_check(guild: discord.Guild, bot) -> bool:
    """Leaves a blacklisted server. The notice names the server and owner, so it goes to the staff-only AUDIT channel."""

    if await Configer.is_blacklisted(guild.id):
        logging.info(f"Leaving {guild.name} because it is blacklisted")
        queue().add(notify_audit(bot, f"Leaving {guild}({guild.id}) because it is blacklisted"))
        await guild.leave()
        # await log.send(f"[DEV MODE] Leaving disabled for testing")
        return True
    if await Configer.is_user_blacklisted(guild.owner.id):
        logging.info(f"Leaving {guild.name} because the {guild.owner.name}({guild.owner.id}) is blacklisted")
        queue().add(notify_audit(bot, f"Leaving {guild}({guild.id}) because the {guild.owner.name}({guild.owner.id}) is blacklisted"))
        await Configer.add_to_blacklist(guild.id)
        # await log.send(f"[DEV MODE] Leaving disabled for testing")
        await guild.leave()
        return True
    return False
