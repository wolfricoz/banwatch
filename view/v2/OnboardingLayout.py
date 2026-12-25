import logging
import os

import discord
from discord_py_utilities.messages import send_response

from classes.ConfigSetup import ConfigSetup
from classes.ban import prebanwatch
from database.transactions.ServerTransactions import ServerTransactions
from project.data import DOCUMENTATION, TERMS_OF_SERVICE

BAN_GUIDELINES = f"{DOCUMENTATION}BanGuidelines"


class OnboardingLayout(discord.ui.LayoutView) :
	"""This is the 2.0 embed layout for onboarding messages."""

	def __init__(self):
		super().__init__(timeout=None, )
	custom_id = "onboarding_layout"
	try:
		support_server = ServerTransactions().get(int(os.getenv("GUILD")))
	except Exception as e:
		logging.warning(f"OnboardingLayout: could not load support server: {e}")
		support_server = None



	container = discord.ui.Container(

		discord.ui.TextDisplay(


			content="""## Thank you for inviting BanWatch! Let's get you started.
			
To get started with BanWatch, you need to configure it. There are a few ways to do this:
1. **Automatic Setup**: This will create the necessary channels and roles with default settings. This is recommended for most servers to get up and running quickly.
2. **Manual Setup**: This allows you to configure the bot manually on Discord using the `/config` command for more granular control.
3. **Dashboard Setup**: Configure the bot through our web dashboard for an easy-to-use interface.

**First: should BanWatch import the bans you made before adding it?**
They are imported and shared with other servers once a mod channel is set, unless you choose **Don't import**. You can change this later with `/config prebanwatch`.

Then select one of the setup methods below to begin.

-# By using Banwatch, your server agrees to the [Terms of Service](""" + TERMS_OF_SERVICE + """) and the [Ban Guidelines](""" + BAN_GUIDELINES + """).
"""
		),
		discord.ui.Separator(visible=True),

		accent_colour=discord.Colour.purple()
	)


	# Above the setup buttons: the import starts once setup has set a mod channel.
	existing_bans = discord.ui.ActionRow()
	actions = discord.ui.ActionRow()

	# ============================================================
	@staticmethod
	async def can_run_setup(interaction: discord.Interaction) -> bool :
		"""Setup configures a server, so it needs a server and Manage Server there.

		The welcome is DMed to the owner when the bot can't post in any channel; a button clicked
		in that DM has no guild and interaction.user is a User without guild_permissions (BANWATCH-JE).
		"""
		if interaction.guild is None :
			await send_response(interaction,
			                    "Setup has to be run inside your server. Once I can see a channel there, run `/config setup` in it.",
			                    ephemeral=True)
			return False
		if not interaction.user.guild_permissions.manage_guild :
			await send_response(interaction, "You need the **Manage Server** permission to run setup.", ephemeral=True)
			return False
		return True

	# ============================================================
	@existing_bans.button(label="Import existing bans", style=discord.ButtonStyle.secondary,
	                      custom_id="onboarding_import_prebanwatch")
	async def onboarding_import_prebanwatch(self, interaction: discord.Interaction, button: discord.ui.Button) :
		if await self.can_run_setup(interaction) :
			await prebanwatch.respond(interaction, True)

	# ============================================================
	@existing_bans.button(label="Don't import", style=discord.ButtonStyle.secondary,
	                      custom_id="onboarding_skip_prebanwatch")
	async def onboarding_skip_prebanwatch(self, interaction: discord.Interaction, button: discord.ui.Button) :
		if await self.can_run_setup(interaction) :
			await prebanwatch.respond(interaction, False)

	# ============================================================
	@actions.button(label="Automatic Setup", style=discord.ButtonStyle.primary, custom_id="onboarding_automatic_setup")
	async def onboarding_automatic_setup(self, interaction: discord.Interaction, button: discord.ui.Button) :
		if not await self.can_run_setup(interaction) :
			return
		await ConfigSetup().automated_setup(interaction)

	# ============================================================
	@actions.button(label="Manual Setup", style=discord.ButtonStyle.primary, custom_id="onboarding_manual_setup")
	async def onboarding_manual_setup(self, interaction: discord.Interaction, button: discord.ui.Button) :
		if not await self.can_run_setup(interaction) :
			return

		await ConfigSetup().manual_setup(interaction)

	links = discord.ui.ActionRow()
	links.add_item(discord.ui.Button(label="Dashboard Setup", style=discord.ButtonStyle.link, url=os.getenv("DASHBOARD_URL")))
	links.add_item(discord.ui.Button(label="Documentation", style=discord.ButtonStyle.link, url="https://wolfricoz.github.io/banwatch/"))
	# Accepted by use; existing servers are told by announcement (compliance/04-dpia.md, action 14).
	links.add_item(discord.ui.Button(label="Terms of Service", style=discord.ButtonStyle.link, url=TERMS_OF_SERVICE))
	if support_server is not None:
		links.add_item(discord.ui.Button(label="Support Server", style=discord.ButtonStyle.link, url=support_server.invite))


