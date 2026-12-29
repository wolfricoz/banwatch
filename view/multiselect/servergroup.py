"""The menu behind /premium server_group: which of the owner's servers get this server's bans."""
import discord.ui
from discord_py_utilities.messages import send_response

from classes.ban import server_group
from classes.config.utils import ConfigUtils
from classes.queue import queue
from view.base.secureview import SecureView

# Discord's limit for one menu. Three menus also keep the stored list within its column.
PER_MENU = 25
MAX_MENUS = 3


class ServerGroupSelect(discord.ui.Select) :
	def __init__(self, servers: list[discord.Guild], excluded: set[int]) :
		super().__init__(
			placeholder="No servers selected",
			options=[discord.SelectOption(label=server.name[:100], value=str(server.id), default=server.id not in excluded)
			         for server in servers],
			min_values=0,
			max_values=len(servers),
		)

	# ============================================================
	async def callback(self, interaction: discord.Interaction) :
		await self.view.save(interaction, {int(option.value) for option in self.options}, {int(v) for v in self.values})


class ServerGroupView(SecureView) :
	"""Every server is selected unless the owner left it out; a change is saved at once."""

	def __init__(self, bot, guild: discord.Guild) :
		super().__init__(timeout=600)
		self.bot, self.guild = bot, guild
		self.servers = server_group.owned_servers(bot, guild)
		self.excluded = server_group.excluded_ids(guild.id)
		shown = self.servers[:PER_MENU * MAX_MENUS]
		for start in range(0, len(shown), PER_MENU) :
			self.add_item(ServerGroupSelect(shown[start :start + PER_MENU], self.excluded))

	# ============================================================
	def included_count(self) -> int :
		return sum(server.id not in self.excluded for server in self.servers)

	# ============================================================
	def text(self) -> str :
		lines = [
			f"**Server group of {discord.utils.escape_markdown(self.guild.name)}**",
			f"{self.included_count()} of your {len(self.servers)} other servers are selected. "
			"Your choice is saved right away.",
			"Selected servers get this server's bans when `cross_ban` is on and its unbans when `unban_sync` is on, and can "
			"see its warnings when `shared_warnings` is on. "
			"Turn those on with `/premium toggle_feature`.",
		]
		if len(self.servers) > PER_MENU * MAX_MENUS :
			lines.append(f"Only the first {PER_MENU * MAX_MENUS} servers fit in the menu; the rest are selected.")
		return "\n".join(lines)

	# ============================================================
	async def interaction_check(self, interaction: discord.Interaction) -> bool :
		if not await super().interaction_check(interaction) :
			return False
		# Checked again here: the server can change hands while the menu is open.
		if interaction.user.id != self.guild.owner_id :
			await send_response(interaction, "Only the server owner can change the server group.", ephemeral=True)
			return False
		return True

	# ============================================================
	async def save(self, interaction: discord.Interaction, shown: set[int], included: set[int]) -> None :
		server_group.set_included(self.guild.id, shown, included)
		updated = ServerGroupView(self.bot, self.guild)
		await interaction.response.edit_message(content=updated.text(), view=updated)
		self.stop()
		queue().add(ConfigUtils.log_change(
			self.guild, {"server_group" : f"{updated.included_count()} of {len(updated.servers)} servers selected"},
			user_name=interaction.user.mention))
