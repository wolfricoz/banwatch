import logging
import os

import discord
from discord import app_commands

from classes.configer import Configer
from classes.dashboard import StorePurchases
from classes.singleton import Singleton
from database.transactions.ServerTransactions import ServerTransactions
from database.transactions.StaffTransactions import StaffTransactions


class BlacklistedUser(app_commands.CheckFailure) :
	"""Raised by check_blacklist; the error handler replies with the blacklist message."""


class AccessControl(metaclass=Singleton) :
	"""Staff, developer and premium checks. Lists are read from the database on first use."""
	# Loaded on first use, not in __init__: command decorators create the singleton when a module is imported,
	# which must not need the database (tests import modules before any table exists).
	_staff: dict | None = None
	_premium: list | None = None

	# ============================================================
	@property
	def staff(self) -> dict :
		if self._staff is None :
			self.add_staff_to_dict()
		return self._staff

	# ============================================================
	@property
	def premium(self) -> list :
		if self._premium is None :
			self.add_premium_to_dict()
		return self._premium

	# ============================================================
	def reload(self) :
		self.add_staff_to_dict()
		self.add_premium_to_dict()

	# ============================================================
	def add_staff_to_dict(self) :
		staff_by_role = {}
		for staff in StaffTransactions().get_all() :
			staff_by_role.setdefault(staff.role.lower(), []).append(staff.uid)
		self._staff = staff_by_role
		logging.info("Staff information has been reloaded:")
		logging.info(self._staff)

	# ============================================================
	def add_premium_to_dict(self) :
		self._premium = ServerTransactions().get_premium_ids()

	# ============================================================
	def reload_premium(self) :
		self.add_premium_to_dict()

	# ============================================================
	def access_owner(self, user_id: int) -> bool :
		return True if user_id == int(os.getenv('OWNER')) else False

	# ============================================================
	def access_all(self, user_id: int) -> bool :
		return True if user_id in self.staff.get('dev', []) or user_id in self.staff.get('rep', []) else False

	# ============================================================
	def sees_all_evidence(self, interaction: discord.Interaction) -> bool :
		"""True for staff in the support server or in DMs. Evidence is posted in the channel where it was asked for, so
		in any other server staff get what that server's moderators may see."""
		if not self.access_all(interaction.user.id) :
			return False
		return interaction.guild is None or interaction.guild.id == int(os.getenv('GUILD') or 0)

	# ============================================================
	def access_dev(self, user_id: int) -> bool :
		return True if user_id in self.staff.get('dev', []) else False

	# ============================================================
	def check_access(self, role="") :
		def pred(interaction: discord.Interaction) -> bool:
			match role.lower() :
				case "owner" :
					return self.access_owner(interaction.user.id)
				case "dev" :
					return self.access_dev(interaction.user.id)
				case _ :
					return self.access_all(interaction.user.id)
		return app_commands.check(pred)

	# ============================================================
	def check_blacklist(self):
		async def pred(interaction: discord.Interaction) -> bool:
			if await Configer.is_user_blacklisted(interaction.user.id):
				# A distinct failure, not a bare False: the user must be told where data protection requests
				# still go (the contact email), not just that they lack permission (DPIA risk 5.11).
				raise BlacklistedUser()
			return True

		return app_commands.check(pred)

	# ============================================================
	def check_premium(self):
		async def pred(interaction: discord.Interaction) -> bool:
			result = self.is_premium(interaction.guild.id)
			if not result :
				await self.offer_premium(interaction)
			return result

		return app_commands.check(pred)

	# ============================================================
	@staticmethod
	async def offer_premium(interaction: discord.Interaction) -> None :
		"""Tells someone in a server without premium what the command they tried does, and how to get it."""
		await interaction.response.send_message(
			embed=StorePurchases.premium_embed(interaction.command.qualified_name if interaction.command else None),
			view=StorePurchases.premium_buttons(interaction.guild.id),
			ephemeral=True
		)

	# ============================================================
	def is_premium(self, guild_id: int) -> bool :
		"""Check if a guild has premium access."""
		return guild_id in self.premium