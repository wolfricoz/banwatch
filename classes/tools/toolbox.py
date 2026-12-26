# This class is a collection of multiple tools, which can be called by the 'run' function.
import io
import logging

import discord

from classes import staffcopies
from view.buttons.confirm import Confirm


class Toolbox():

	TOOLS_LIST = {
		"View guilds without ban permissions": "ListGuildsWithoutBanPerms",
		"Delete forgotten posts in the approved channel": "DeleteForgottenPosts"
	}

	async def run(self, interaction: discord.Interaction, tool: str, *args, **kwargs):
		# We get the function
		f = getattr(self, tool)
		if not f:
			raise AttributeError("Tool doesn't exist")
		# We fill in potential arguments, run the function and return the output. All functions must be async.
		return await f(interaction, *args, **kwargs)

	async def ListGuildsWithoutBanPerms(self, interaction: discord.Interaction, *args, **kwargs):
		"""
		"""
		missing = []
		# test for permission
		for guild in interaction.client.guilds:
			if guild.me.guild_permissions.ban_members:
				continue
			missing.append(guild)
		result = "Missing ban permissions: \n" + "\n".join([f"{g.name} ({g.id})" for g in missing])
		return result

	async def DeleteForgottenPosts(self, interaction: discord.Interaction, *args, **kwargs):
		"""Clean-up of posts from before a ban kept one post: lists the posts in the approved channel that belong to no ban
		record, or to a ban with a newer post, and deletes them with their threads after confirmation."""
		await interaction.response.defer(ephemeral=True, thinking=True)
		posts = await staffcopies.find_forgotten_posts(interaction.client)
		if not posts:
			return "No forgotten posts found in the approved channel."
		channel_id = interaction.client.APPROVALCHANNEL
		lines = "\n".join(f"ban {ban_id}: https://discord.com/channels/{interaction.guild_id}/{channel_id}/{message_id}"
		                  for message_id, ban_id in posts)
		view = Confirm(timeout=300)
		await interaction.followup.send(
			f"Found **{len(posts)}** posts in <#{channel_id}> that belong to a removed ban or to a ban with a newer post; "
			f"the attached file lists them. Nothing is deleted yet. Delete them with their threads, including what staff "
			f"wrote there? This can't be undone.",
			view=view, ephemeral=True, file=discord.File(io.BytesIO(lines.encode("utf-8")), "forgotten-posts.txt"))
		await view.wait()
		if not view.value:
			return "Nothing was deleted."
		deleted, left = await staffcopies.delete_forgotten_posts(interaction.client, posts)
		logging.info(f"[toolbox] {interaction.user.id} deleted {deleted} forgotten posts; {len(left)} items are left")
		return f"Deleted {deleted} forgotten posts." + (f" {len(left)} could not be deleted; run this again later." if left else "")
