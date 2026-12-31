import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager
from random import randint

import discord
import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from discord.ext import commands
# IMPORT LOAD_DOTENV FUNCTION FROM DOTENV MODULE.
from dotenv import load_dotenv
from fastapi import FastAPI

import api
# from api import bans_router, config_router
from api.access_log import hide_user_ids_in_access_log
from classes.bans import Bans
from classes.blacklist import blacklist_check
from classes.configdata import ConfigData
from classes.configer import Configer
from classes.devroom import notify_audit, notify_dev
from classes.onboarding import Onboarding
from classes.queue import queue
from classes.sentry_privacy import DATA_COLLECTION, scrub_breadcrumb, scrub_event
from classes.settings import number, sentry_dsn
from classes.support import leavereport
from classes.tasks import pending_bans
from database.current import create_bot_database
from database.transactions.ServerTransactions import ServerTransactions
from project.data import VERSION
from view.buttons.appealbuttons import AppealButtons
from view.buttons.baninform import BanInform
from view.buttons.communicationbuttons import CommunicationButtons
from view.buttons.evidencereview import EvidenceBanDecision, EvidenceDecision
from view.buttons.lookup import LookUp
from view.buttons.recheckbuttons import RecheckActions
from view.buttons.reportbuttons import ReportButtons
from view.buttons.serverinfo import ServerInfo
from view.v2.EvidenceSubmission import EvidenceUI
from view.v2.OnboardingLayout import OnboardingLayout

# LOADS THE .ENV FILE THAT RESIDES ON THE SAME LEVEL AS THE SCRIPT.
load_dotenv('main.env')
# GRAB THE API TOKEN FROM THE .ENV FILE.
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
PREFIX = os.getenv("PREFIX")
DBTOKEN = os.getenv("DB")
DEV = int(os.getenv("DEV"))

create_bot_database()

# Sentry Integration (sentry-sdk 3.x). Ban reasons are allegations about identifiable people and must not
# reach Sentry: see classes/sentry_privacy.py and compliance/04-dpia.md (risk 5.8) before loosening this.
sentry_sdk.init(
	dsn=sentry_dsn(),
	# 3.x collects user info, IPs and unscrubbed local variables by default; DATA_COLLECTION turns that off.
	data_collection=DATA_COLLECTION,
	before_send=scrub_event,
	before_breadcrumb=scrub_breadcrumb,
	environment="development" if os.getenv('DEBUG') == "TRUE" else "production",
	release=VERSION,
	traces_sample_rate=number("SENTRY_TRACES_SAMPLE_RATE", 0.0),
	profile_session_sample_rate=number("SENTRY_PROFILES_SAMPLE_RATE", 0.0),
	profile_lifecycle="trace",
	integrations=[
		# WARNING+ as breadcrumbs (the INFO stream names users and quotes ban reasons), ERROR+ as issues;
		# level=None keeps log records out of Sentry Logs.
		LoggingIntegration(breadcrumb_level=logging.WARNING, level=None, event_level=logging.ERROR),
	],
)

# declares the bots intent
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
shard_count = 5
if os.getenv('DEBUG') == "TRUE" :
	shard_count = 1
bot = commands.AutoShardedBot(command_prefix=PREFIX, case_insensitive=False, intents=intents, shard_id=randint,
                              shard_count=shard_count)


@asynccontextmanager
async def lifespan(app: FastAPI) :
	loop = asyncio.get_event_loop()
	thread = threading.Thread(target=lambda : asyncio.run(run()))
	thread.start()
	# Routes that need to resolve a guild (see api/config.py) reach the bot through here, the
	# same way ageverifier does. The bot runs on its own loop in `thread`, so API handlers must
	# only *read* from it - anything that awaits discord goes through the queue.
	app.state.bot = bot
	yield
	await bot.close()


app = FastAPI(lifespan=lifespan,
              docs_url=None,
              redoc_url=None,
              openapi_url=None,
              )
# uvicorn sets up its loggers before it imports this file, so the filter goes on top of that.
hide_user_ids_in_access_log()
routers = []
for router in api.__all__ :
	try :
		app.include_router(getattr(api, router))
		routers.append(router)
	except Exception as e :
		logging.error(f"Failed to load {router}: {e}")

bot.SUPPORTGUILD = int(os.getenv('GUILD'))
bot.BANCHANNEL = int(os.getenv('BANS'))
bot.DENIALCHANNEL = int(os.getenv('DENIED'))
bot.APPROVALCHANNEL = int(os.getenv('APPROVED'))
bot.DEV = DEV
# Staff-only channel for notices that name users, servers or owners (classes/devroom.py).
bot.AUDIT = number("AUDIT", 0)
bot.STATSCHANNEL = number("STATS_CHANNEL", 1561375724965728408)

# The guild list holds server and owner names, so it goes to a debug file instead of the logs.
GUILD_LIST_FILE = os.path.join("debug", "guilds.txt")


# EVENT LISTENER FOR WHEN THE BOT HAS SWITCHED FROM OFFLINE TO ONLINE.

# ============================================================
@bot.event
async def on_ready() :
	logging.info("Bot is starting")
	# CREATES A COUNTER TO KEEP TRACK OF HOW MANY GUILDS / SERVERS THE BOT IS CONNECTED TO.
	guild_count = 0
	guilds = []
	# LOOPS THROUGH ALL THE GUILD / SERVERS THAT THE BOT IS ASSOCIATED WITH.
	await Configer.create_bot_config()
	logging.info("Finished creating configs")
	# await ConfigData().migrate()
	logging.info("Configs and cache created")
	for guild in bot.guilds :
		# add invites
		# logging.info THE SERVER'S ID AND NAME.
		guilds.append(f"- {guild.id} (name: {guild.name}, owner: {guild.owner}({guild.owner.id}))")
		if await blacklist_check(guild, bot) :
			continue
		# The support guild keeps its guild-only commands (/dev).
		if guild.id != bot.SUPPORTGUILD :
			bot.tree.clear_commands(guild=guild)

		# INCREMENTS THE GUILD COUNTER.
		guild_count += 1

	try :
		os.makedirs(os.path.dirname(GUILD_LIST_FILE), exist_ok=True)
		with open(GUILD_LIST_FILE, "w", encoding="utf-8") as file :
			file.write("\n".join(guilds) + "\n")
		logging.info(f"Bot is in {guild_count} guilds, guild list written to {GUILD_LIST_FILE}")
	except OSError as e :
		logging.warning(f"Bot is in {guild_count} guilds, failed to write the guild list to {GUILD_LIST_FILE}: {e}")
	queue().add(notify_dev(bot, f"Banwatch is in {guild_count} guilds. Version {VERSION}"), priority=2)
	# Adding views
	try :
		bot.add_view(ServerInfo())
		bot.add_view(LookUp())
		bot.add_view(AppealButtons())
		bot.add_view(CommunicationButtons())
		bot.add_view(ReportButtons())
		bot.add_view(BanInform(Bans()))
		bot.add_view(OnboardingLayout())
		bot.add_view(EvidenceUI(None, None, None, None))
		bot.add_view(RecheckActions())
		bot.add_dynamic_items(EvidenceDecision, EvidenceBanDecision)
	except Exception as e :
		logging.error(f"Failed to load views: {e}")
	# Syncing commands
	queue().add(bot.tree.sync())
	queue().add(bot.tree.sync(guild=discord.Object(bot.SUPPORTGUILD)))
	logging.info(f"Commands synced, start up done! Connected to {guild_count} guilds and {bot.shard_count} shards.")
	# Checking if theres bans that aren't approved yet.
	queue().add(pending_bans(bot, limit=50), priority=0)
	logging.info("Loaded routers: " + ", ".join(routers))


# ============================================================
@bot.event
async def on_guild_join(guild: discord.Guild) -> None :
	"""When the bot it creates a Config and sends a DM to the owner with instructions."""
	# adds user to database
	membercount = len([m for m in guild.members if not m.bot])
	logging.info(
		f"Server Info: {guild}({guild.id}) has {membercount} members, it's owner is {guild.owner}({guild.owner.id}) and it was created at {guild.created_at}. This server has {len(guild.channels)} channels and {len(guild.roles)} roles.")

	if await blacklist_check(guild, bot) :
		return
	# if membercount < 25 and guild.id != bot.SUPPORTGUILD:
	#     await guild.owner.send(
	#         "[SECURITY ALERT] BanWatch has left your server due to low member count. Please ensure your server has at least 25 members to use the bot. When you have reached this number, [you can reinvite the bot.](https://discord.com/oauth2/authorize?client_id=1047697525349564436)")
	#     await log.send(f"BanWatch is now in {len(bot.guilds)}! It just joined:"
	#                    f"\nGuild: {guild}({guild.id})"
	#                    f"\nOwner: {guild.owner}({guild.owner.id})"
	#                    f"\nMember count: {membercount}"
	#                    f"\n**__Leaving due to low user count__**")
	#     await guild.leave()
	#     return
	await Onboarding().join_message(guild)
	# #status is public, so it gets the count only. Server and owner details go to the staff-only AUDIT channel.
	await notify_dev(bot, f"Ban watch is now in {len(bot.guilds)} servers! Welcome to the Banwatch collective!")
	await notify_audit(bot, f"Ban watch is now in {len(bot.guilds)}! It just joined:"
	                        f"\nGuild: `{guild}({guild.id})`"
	                        f"\nOwner: `{guild.owner}({guild.owner.id})`"
	                        f"\nMember count: {membercount}")
	# Updates ban list
	logging.info(f"{guild} joined, refreshing ban list")
	ServerTransactions().add(guild.id, guild.owner.name, guild.name, len(guild.members), "")
	ServerTransactions().update(guild.id, active=True)
	await Bans().check_guild_invites(bot, guild)
	await Bans().check_guild_bans(bot, guild)
	approval_channel = bot.get_guild(int(os.getenv("GUILD"))).get_channel(int(os.getenv("BANS")))
	queue().add(ServerInfo().send(approval_channel, guild, new=True), priority=2)


# ============================================================
@bot.event
async def on_guild_remove(guild) :
	await notify_dev(bot, f"Ban watch left a server :(. It is now in {len(bot.guilds)} servers.")
	await notify_audit(bot, f"left `{guild}({guild.id})` :(. Ban watch is now in {len(bot.guilds)}")
	logging.info(f"{guild} left, refreshing ban list")
	ServerTransactions().update(guild.id, active=False)
	# Saves the join-leaver file (waiting for the log buffer to flush) and posts the leave summary to the ban
	# approval channel, so it runs apart from this event.
	bot.loop.create_task(leavereport.send(bot, guild))


# cogloader


# ============================================================
@bot.event
async def setup_hook() :
	loaded = []
	dirs = ["commands", "modules", "listeners"]
	for dir in dirs :
		try :
			for filename in os.listdir(dir) :
				if filename.endswith('.py') :
					await bot.load_extension(f"{dir}.{filename[:-3]}")
					loaded.append(filename[:-3])
				else :
					logging.info(f'Unable to load {filename[:-3]}')
		except FileNotFoundError :
			pass

	loaded = ", ".join(loaded)
	logging.info(f"Loaded Modules: {loaded}")


# ============================================================
@bot.command(aliases=["cr", "reload"])
@commands.is_owner()
async def cogreload(ctx) :
	filesloaded = []
	for filename in os.listdir("modules") :
		if filename.endswith('.py') :
			await bot.reload_extension(f"modules.{filename[:-3]}")
			filesloaded.append(filename[:-3])
	fp = ', '.join(filesloaded)
	await ctx.send(f"Modules loaded: {fp}")


# ============================================================
# EXECUTES THE BOT WITH THE SPECIFIED TOKEN.
async def run() :
	try :
		await bot.start(DISCORD_TOKEN)
	except KeyboardInterrupt :
		quit(0)
# bot.run(DISCORD_TOKEN)
