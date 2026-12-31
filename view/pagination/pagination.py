import discord
from discord.ui import button
from discord_py_utilities.messages import send_response

from classes import evidencereview
from classes.access import AccessControl
from classes.queue import queue
from database.current import Proof
from database.transactions.ProofTransactions import ProofTransactions
from view.base.secureview import SecureView
from view.buttons.evidencereview import review_view


class Pagination(SecureView):
    pages = 0
    current_page = 0
    data: list[Proof] = []
    message = None
    interaction: discord.Interaction

    def __init__(self, data: list):
        super().__init__(timeout=None)
        self.data = data
        self.pages = len(data)

    # ============================================================
    async def send_view(self):
        if self.pages <= 0:
            return await send_response(self.interaction, f"This user does not have any evidence")
        embed = await self.create_embed()
        self.update_buttons()
        self.message = await self.interaction.channel.send(embed=embed, view=self)
        await send_response(self.interaction, "Success!")

    # ============================================================
    async def create_embed(self) -> discord.Embed:
        data: Proof = self.data[self.current_page]
        embed = discord.Embed(title=f"Evidence for ban entry: {data.ban_id}",
                              description=f"{data.proof}")
        for attachment in data.get_attachments():
            embed.add_field(name="", value=attachment)
        embed.set_footer(text=f"{evidencereview.LABELS[data.status]}: {evidencereview.EXPLANATIONS[data.status]}")
        return embed

    # ============================================================
    async def load_page(self, page_number: int):
        if page_number + 1 > self.pages:
            page_number = 0
        self.current_page = page_number
        embed = await self.create_embed()
        self.update_buttons()
        await self.message.edit(embed=embed, view=self)

    # ============================================================
    @button(label="Previous", custom_id="Previous", style=discord.ButtonStyle.success)
    async def previous(self, interaction: discord.Interaction, button: button):
        await interaction.response.defer()
        self.interaction = interaction
        await self.load_page(self.current_page - 1)

    # ============================================================
    @button(label="Review or remove", custom_id="Delete", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def delete(self, interaction: discord.Interaction, button: button):
        """Staff get the decision buttons. The server that made the ban requests removal, which staff confirm."""
        # Read again: the page may have been open since before a decision.
        evidence = ProofTransactions().get_one(self.data[self.current_page].id)
        if AccessControl().sees_all_evidence(interaction):
            if evidence is None:
                return await interaction.response.send_message(evidencereview.GONE, ephemeral=True)
            return await interaction.response.send_message(embed=evidencereview.review_embed(interaction.client, evidence),
                                                           view=review_view(evidence), ephemeral=True)

        guild_id = interaction.guild.id if interaction.guild else None
        if refusal := evidencereview.removal_refusal(evidence, guild_id):
            return await interaction.response.send_message(refusal, ephemeral=True)
        await interaction.response.defer()
        if not evidencereview.request_removal(evidence.id, interaction.user.id, evidence.status):
            return await interaction.followup.send(evidencereview.CHANGED, ephemeral=True)
        queue().add(evidencereview.after_removal_request(interaction.client, evidence.id), priority=2)
        await interaction.followup.send("Removal requested. Other servers no longer see this evidence; BanWatch staff "
                                        "decide whether it is deleted.", ephemeral=True)
        self.data[self.current_page] = ProofTransactions().get_one(evidence.id)
        await self.load_page(self.current_page)

    # ============================================================
    @button(label="Next", custom_id="Next", style=discord.ButtonStyle.success)
    async def next(self, interaction: discord.Interaction, button: button):
        await interaction.response.defer()
        self.interaction = interaction
        await self.load_page(self.current_page + 1)

    # ============================================================
    def update_buttons(self):
        if self.current_page == 0:
            self.previous.disabled = True
            self.previous.style = discord.ButtonStyle.gray
        else:
            self.previous.disabled = False
            self.previous.style = discord.ButtonStyle.success

        if self.current_page == self.pages - 1:
            self.next.disabled = True
            self.next.style = discord.ButtonStyle.gray
        else:
            self.next.disabled = False
            self.next.style = discord.ButtonStyle.primary
