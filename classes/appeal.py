import logging
import os

import discord
from discord_py_utilities.exceptions import NoPermissionException
from discord_py_utilities.messages import send_message

from classes.configdata import ConfigData
from data.variables.messages import contact_notice, rights_notice
from database.transactions.ServerTransactions import ServerTransactions
from resources.bans import ban_status


# ============================================================
def build_notice(guild_name: str, appeals_allowed: bool, invite: str | None) -> str :
	"""The DM a user gets when their ban is shared through BanWatch (the Art. 14 notice, DPIA risk 5.11).

	It says where the data came from and who receives it, how to dispute the ban, and how to use their data
	rights, which go to the contact email at any time and are never gated behind an appeal or a blacklist."""
	appeal = ("You can appeal your ban with `/appeal create`. If the ban is inaccurate, you can report it to the "
	          "BanWatch staff with `/appeal report` after appealing."
	          if appeals_allowed else
	          "This server doesn't accept appeals. If the ban is inaccurate, you can report it to the BanWatch staff "
	          "with `/appeal report`.")
	support = f" For help, [join our support server](<{invite}>)." if invite else ""
	return (f"You were banned in \"{guild_name}\", and this ban is now recorded in BanWatch, a service Discord "
	        f"servers use to check new members against bans in other servers.\n"
	        f"{appeal}\n"
	        f"-# Reports are for inaccurate bans; deliberately false reports can lead to a blacklist.{support}\n"
	        f"{rights_notice}\n"
	        f"{contact_notice}")


# ============================================================
def ban_visibility(ban) -> str :
	"""What other servers can see of the appealed ban; shown to the moderators on the appeal embed."""
	if ban.status == ban_status.DISPUTED :
		return "⚖️ **Disputed**: the user reported this ban to BanWatch. Other servers can't see it while it is checked."
	if ban.status == ban_status.AWAITING_EVIDENCE :
		return "🙈 **Awaiting evidence**: other servers can't see this ban until you add evidence and BanWatch staff approve it."
	if ban.status in ban_status.CONCEALED :
		return "🙈 **Hidden**: other servers can't see this ban."
	if getattr(ban.guild, "hidden", False) :
		return "🙈 **Hidden**: this server's bans are hidden from other servers."
	if ban.status == ban_status.PENDING :
		return "⏳ **Not shared yet**: this ban is waiting for review by the BanWatch staff."
	return "👁️ **Shared**: other servers can see this ban."


# ============================================================
async def inform_user(guild: discord.Guild, user: discord.User):
	appeal_status = ConfigData().get_key_or_none(guild.id, "allow_appeals")
	supguild = int(os.getenv('GUILD'))
	if not supguild:
		supguild = 1022307023527890974
	support_server = ServerTransactions().get(supguild)
	invite = support_server.invite if support_server else None
	try:
		await send_message(user, build_notice(guild.name, bool(appeal_status), invite))
	except (discord.errors.Forbidden, NoPermissionException):
		logging.warning(f"Failed to send reminder to {user.name}")
	except Exception as e:
		logging.warning(f"Failed to send reminder to {user.name} because {e}")
