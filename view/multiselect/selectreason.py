import logging

import discord.ui

from database.transactions.BanReasonTransactions import BanReasonsTransactions
from database.transactions.ConfigTransactions import ConfigTransactions
from view.base.secureview import SecureView

# Config key of the presets managed with /premium ban_presets, one row per preset.
BAN_PRESET_KEY = "BAN_PRESET"


class ReasonSelect(discord.ui.Select) :
	def __init__(self, reasons) :
		options = [
			discord.SelectOption(
				label=reason.get('reason', "Custom")[:99],
				value=reason.get('reason', "custom")[:99],
				description=reason.get('description', "")[:99],
				emoji=reason.get('emote')
			)
			for reason in reasons
		]

		super().__init__(
			placeholder="Select your reason here!",
			options=options,
			min_values=1,
			max_values=1
		)

	# ============================================================
	async def callback(self, interaction: discord.Interaction) :
		selected_value = self.values[0]
		self.view.reason = selected_value
		self.view.interaction = interaction
		self.view.stop()


class SelectReason(SecureView) :
	def __init__(self, reason_type = "ban", guild_id: int | None = None, include_custom: bool = True,
	             timeout: float | None = None, include_presets: bool = False) :
		"""guild_id: the server whose own active reasons (the ⚙️ entries) are listed. Without it, only the built-in
		reasons are. It used to load every server's reasons, inactive ones included, for everyone.
		include_custom: False drops the "write your own" option (the review prompt's standard-reason list).
		include_presets: True lists the server's own presets first (the ban commands)."""
		super().__init__(timeout=timeout)
		self.include_custom = include_custom
		self.reason = None
		self.interaction = None
		self.current_page = 0
		banreasons = BanReasonsTransactions().get_by_server(guild_id, active_only=True) if guild_id else []

		if reason_type == "warning" :
			self.reasons = [
				{
					"reason"         : "Custom",
					"description"    : "Select this to input a custom reason",
					"ban_reason" : "custom",
					"emote"          : "📝"
				},
				{
					"reason"         : "General Disruptive Behavior",
					"description"    : "Intentionally derailing conversations or causing minor chaos",
					"ban_reason" : "Member engaged in behavior intended to provoke others, derail active discussions, or disrupt the peaceful flow of server text or voice channels.",
					"emote"          : "🎭"
				},
				{
					"reason"         : "Spamming / Flooding",
					"description"    : "Sending excessive messages, emojis, images, or mass mentions",
					"ban_reason" : "Member repeatedly sent rapid messages, emojis, images, or unnecessary pings/mentions, flooding the chat and disrupting communication.",
					"emote"          : "📨"
				},
				{
					"reason"         : "Off-Topic Chatting",
					"description"    : "Refusing to use the correct channels for specific discussions",
					"ban_reason" : "Member persistently posted content, media, or topics in a channel not designated for them, ignoring channel guidelines and verbal reminders.",
					"emote"          : "🌐"
				},
				{
					"reason"         : "Inappropriate Language / Profanity",
					"description"    : "Using excessive vulgarity or bypassing mild word filters",
					"ban_reason" : "Member used excessive profanity, crude language, or attempted to subtly circumvent the automated chat filters.",
					"emote"          : "🤬"
				},
				{
					"reason"         : "Micro-aggressions / Hostility",
					"description"    : "Being overly argumentative, rude, or passive-aggressive to others",
					"ban_reason" : "Member displayed a hostile, passive-aggressive, or unwelcoming attitude toward other community members, creating an uncomfortable environment.",
					"emote"          : "🔥"
				},
				{
					"reason"         : "Disrespecting Staff Instructions",
					"description"    : "Ignoring direct verbal or written guidance from moderators",
					"ban_reason" : "Member failed to comply with direct instructions or warnings provided by server staff, showing noncompliance with community moderation.",
					"emote"          : "🛡️"
				},
				{
					"reason"         : "Backseat Moderating",
					"description"    : "Attempting to enforce rules or mini-mod instead of pinging staff",
					"ban_reason" : "Member attempted to enforce server rules, lecture other users on behavior, or act as an unauthorized moderator rather than using the report system.",
					"emote"          : "🪑"
				},
				{
					"reason"         : "NSFW / Borderline Content",
					"description"    : "Posting suggestive, gory, or highly inappropriate media in safe channels",
					"ban_reason" : "Member shared suggestive, overly graphic, or inappropriate content outside of designated adult/NSFW zones.",
					"emote"          : "🔞"
				},
				{
					"reason"         : "Mini-Drama / Gossiping",
					"description"    : "Stirring up public arguments, rumors, or user call-outs",
					"ban_reason" : "Member attempted to stir up public drama, spread rumors, or instigate personal conflicts openly in public text channels.",
					"emote"          : "🍿"
				},
				{
					"reason"         : "Unsolicited DMs / Self-Promotion",
					"description"    : "Advertising social links, servers, or DMing users without consent",
					"ban_reason" : "Member shared unauthorized self-promotional links, server invites, or messaged community members privately without prior permission.",
					"emote"          : "📢"
				},
				{
					"reason"         : "Misusing Server Systems",
					"description"    : "Abusing support tickets, report commands, or bot features",
					"ban_reason" : "Member misused server utilities, such as spamming bot commands, opening false support tickets, or filing bogus reports.",
					"emote"          : "🔧"
				},
				{
					"reason"         : "Plagiarism / Uncredited Art",
					"description"    : "Posting artistic or intellectual work without giving proper credit",
					"ban_reason" : "Member shared creative works, artwork, or intellectual property belonging to others without providing adequate credit or verification of authorization.",
					"emote"          : "📋"
				},
				{
					"reason"         : "Inappropriate Profile Content",
					"description"    : "Mildly offensive status, bio, nickname, or avatar",
					"ban_reason" : "Member utilized an unapproved username, nickname, status, or avatar that is borderline offensive, misleading, or visually disruptive.",
					"emote"          : "👤"
				},
				{
					"reason"         : "Spreading Misinformation / Fake News",
					"description"    : "Spreading rumors, hoaxes, or dangerous malicious claims",
					"ban_reason" : "Member knowingly or persistently shared false information, hoaxes, or panic-inducing rumors that caused unnecessary concern or confusion.",
					"emote"          : "🧠"
				}
			]

		else:
			# as fall back, we always return bans; this way we never break other functions.
			self.reasons = [
				{
					"reason"      : "Custom",
					"description" : "Select this to input a custom reason",
					"ban_reason"  : "custom",
					"emote"       : "📝"
				},
				{
					"reason"      : "Compromised Account / Bot",
					"description" : "Compromised or hacked account activity",
					"ban_reason"  : "Member's account has been compromised or hacked and is actively dming users or spamming chats with phishing links or malicious content.",
					"emote"       : "🤖"
				},
				{
					"reason"      : "Plagiarism",
					"description" : "Copying or stealing others' content without permission",
					"ban_reason"  : "Member posted content copied from others without proper credit, authorization, or attribution, violating community rules and intellectual property standards.",
					"emote"       : "📋"
				},
				{
					"reason"      : "Lying About Age",
					"description" : "[Evidence required] Member lied about their age (e.g. their own statement; never IDs)",
					"ban_reason"  : "Member provided inaccurate or false information regarding their age, violating server or platform policies.",
					"emote"       : "🎂"
				},
				{
					"reason"      : "Inappropriate Username or Profile",
					"description" : "Member used an offensive or misleading name, avatar, or status",
					"ban_reason"  : "Member’s profile, including username, avatar, or status, contained offensive, inappropriate, or misleading content such as slurs, explicit material, or impersonation.",
					"emote"       : "👤"
				},
				{
					"reason"      : "Disrespecting Staff",
					"description" : "Member repeatedly ignored or disrespected server staff instructions or authority",
					"ban_reason"  : "Member displayed hostility, dismissiveness, or noncompliance toward server staff, repeatedly ignoring instructions or attempting to undermine authority.",
					"emote"       : "🛡️"
				},
				{
					"reason"      : "Excessive Drama",
					"description" : "Member continuously stirred conflict or created division within the community",
					"ban_reason"  : "Member repeatedly instigated interpersonal conflicts, gossip, or disruptive behavior, creating division and tension within the community.",
					"emote"       : "🔥"
				},
				{
					"reason"      : "Trolling",
					"description" : "Member intentionally provoked or disrupted conversations for attention or chaos",
					"ban_reason"  : "Member engaged in disruptive behavior intended to provoke, derail discussions, or incite conflict among members.",
					"emote"       : "🎭"
				},
				{
					"reason"      : "Unauthorized Advertising",
					"description" : "Member promoted external servers, products, or services without permission",
					"ban_reason"  : "Member promoted external content, services, or communities without explicit authorization, violating server rules.",
					"emote"       : "📢"
				},
				{
					"reason"      : "Spam",
					"description" : "Flooding chat or DMing users with unwanted content",
					"ban_reason"  : "Member repeatedly sent unsolicited messages, links, or content in server chats or direct messages, causing disruption and violating community guidelines. This includes mass mentions, excessive posting, or irrelevant content.",
					"emote"       : "📨"
				},
				{
					"reason"      : "Bypassing Filters",
					"description" : "Member attempted to evade word filters, mutes, or moderation systems",
					"ban_reason"  : "Member intentionally circumvented content filters, mutes, or moderation systems to post restricted or prohibited content.",
					"emote"       : "🔧"
				},
				{
					"reason"      : "Alt Evasion",
					"description" : "Using alternate accounts to evade bans or restrictions",
					"ban_reason"  : "Member attempted to bypass existing bans, mutes, or restrictions by using alternate accounts, breaking Discord guidelines.",
					"emote"       : "👥"
				},
				{
					"reason"      : "Ban Evasion",
					"description" : "Member returned after being banned using an alternate account",
					"ban_reason"  : "Member rejoined the server using a different account to avoid an existing ban, circumventing moderation and ignoring prior disciplinary actions. ",
					"emote"       : "🚷"
				},
				{
					"reason"      : "Repeated Rule Violations",
					"description" : "Member consistently broke server rules over time, despite receiving multiple warnings, mutes, or temporary bans",
					"ban_reason"  : "Member demonstrated a persistent disregard for server rules by repeatedly violating guidelines despite prior warnings or disciplinary actions. Their ongoing behavior disrupted the community, interfered with normal interactions, and showed no signs of compliance or improvement.",
					"emote"       : "📜"
				},
				{
					"reason"      : "Harassment",
					"description" : "[Evidence required] Targeted bullying or repeated unwanted contact",
					"ban_reason"  : "Member engaged in harassment, including repeated unwanted messages, interactions, or behavior directed at another member that caused discomfort or distress, violating community guidelines and expectations for respectful conduct.",
					"emote"       : "🚫"
				},
				{
					"reason"      : "Impersonation",
					"description" : "Pretending to be staff or another user",
					"ban_reason"  : "Member impersonated a staff member or another member with the intent to deceive, mislead, or manipulate others. This behavior undermines trust in the community, violates server rules, and is considered a serious breach of conduct.",
					"emote"       : "🕵️"
				},
				{
					"reason"      : "NSFW Content",
					"description" : "Posting or linking sexually explicit, graphic, or disturbing material",
					"ban_reason"  : "Member posted or shared sexually explicit, graphic, or otherwise disturbing content outside of designated NSFW channels, violating server guidelines.",
					"emote"       : "🔞"
				},
				{
					"reason"      : "Raid",
					"description" : "Participating in or organizing mass disruption",
					"ban_reason"  : "Member participated in or coordinated a raid, including mass messaging, flooding, or targeted disruption, intended to disturb or damage the community.",
					"emote"       : "🎯"
				},

				{
					"reason"      : "Malicious Links",
					"description" : "Posting harmful or misleading URLs",
					"ban_reason"  : "Member shared links that were harmful, deceptive, or potentially contained malware or exploits, putting members' devices and data at risk. ",
					"emote"       : "🔗"
				},
				{
					"reason"      : "Scam or Phishing",
					"description" : "Attempting to steal information or promote scams",
					"ban_reason"  : "Member attempted to defraud or deceive members through scams, phishing links, or malicious requests for sensitive information. ",
					"emote"       : "🎣"
				},
				{
					"reason"      : "Hate Speech",
					"description" : "[Evidence required] Racist, sexist, homophobic, or otherwise discriminatory language",
					"ban_reason"  : "Member engaged in hate speech or used discriminatory language targeting individuals or groups based on race, ethnicity, gender, sexual orientation, religion, or other protected characteristics.",
					"emote"       : "❌"
				},
				{
					"reason"      : "Doxxing",
					"description" : "[Evidence required] Member shared or threatened to share private or identifying information",
					"ban_reason"  : "Member attempted to expose or share private, sensitive, or personally identifying information of others without consent. This includes sharing addresses, phone numbers, or other data that could compromise an individual's privacy or safety.",
					"emote"       : "🕵️‍♂️"
				},
				{
					"reason"      : "Threats / Violence",
					"description" : "[Evidence required] Direct threats, intimidation, or indications of potential physical harm",
					"ban_reason"  : "Member made threats, exhibited intimidating behavior, or suggested potential physical or psychological harm toward others, creating a risk to the safety and well-being of the community. ",
					"emote"       : "⚠️"
				},
				{
					"reason"      : "Severe TOS Violation",
					"description" : "This account was removed due to a significant breach of Discord\’s Terms of Service. Details are not retained or disclosed. ",
					"ban_reason"  : "This account was removed due to a significant breach of Discord’s Terms of Service. Details are not retained or disclosed, please reach out to the server for more information.",
					"emote"       : "🚨"
				}
			]


		self.custom_reasons = [{
			"reason"      : reason.name,
			"description" : reason.description,
			"ban_reason"  : reason.reason,
			"emote"       : '⚙️'
		} for reason in banreasons]
		presets = ConfigTransactions().config_key_get(guild_id, BAN_PRESET_KEY) if include_presets and guild_id else []
		self.presets = [{
			"reason"      : preset,
			"description" : "Server preset",
			"ban_reason"  : preset,
			"emote"       : '⭐'
		} for preset in presets]

		self._remove_duplicates()
		if not self.include_custom :
			self.reasons = [reason for reason in self.reasons if reason.get("ban_reason") != "custom"]

		self.all_reasons = self.presets + self.custom_reasons + self.reasons

		self.items_per_page = 25
		self.total_pages = (len(self.all_reasons) + self.items_per_page - 1) // self.items_per_page

		self._update_page()

	# ============================================================
	def _update_page(self) :
		# Clear existing items
		self.clear_items()

		# Calculate slice for current page
		start = self.current_page * self.items_per_page
		end = start + self.items_per_page
		page_reasons = self.all_reasons[start :end]

		# Add select menu (row 0)
		select = ReasonSelect(page_reasons)
		self.add_item(select)

		# Add navigation buttons if multiple pages (row 1)

		logging.info(f"Total pages: {self.total_pages}, Current page: {self.current_page}")

		if self.total_pages > 1 :


			# Previous button
			prev_button = discord.ui.Button(
				label="◀ Previous",
				style=discord.ButtonStyle.primary,
				disabled=(self.current_page == 0),
				row=1  # Add this
			)
			prev_button.callback = self._previous_page
			self.add_item(prev_button)

			# Page indicator
			page_button = discord.ui.Button(
				label=f"Page {self.current_page + 1}/{self.total_pages}",
				style=discord.ButtonStyle.secondary,
				disabled=True,
				row=1  # Add this
			)
			self.add_item(page_button)

			# Next button
			next_button = discord.ui.Button(
				label="Next ▶",
				style=discord.ButtonStyle.primary,
				disabled=(self.current_page >= self.total_pages - 1),
				row=1  # Add this
			)
			next_button.callback = self._next_page
			self.add_item(next_button)

	# ============================================================
	async def _previous_page(self, interaction: discord.Interaction) :
		self.current_page = max(0, self.current_page - 1)
		self._update_page()
		await interaction.response.edit_message(view=self)

	# ============================================================
	async def _next_page(self, interaction: discord.Interaction) :
		self.current_page = min(self.total_pages - 1, self.current_page + 1)
		self._update_page()
		await interaction.response.edit_message(view=self)

	# ============================================================
	def _remove_duplicates(self):
		"""Presets win over the server's reasons, and those over the built-in ones. Discord refuses a menu that lists
		the same value twice."""
		preset_names = {reason['reason'].lower() for reason in self.presets}
		self.custom_reasons = [reason for reason in self.custom_reasons if reason['reason'].lower() not in preset_names]
		taken = preset_names | {reason['reason'].lower() for reason in self.custom_reasons}
		self.reasons = [reason for reason in self.reasons if reason['reason'].lower() not in taken]

	# ============================================================
	def get_reason(self) :
		if not self.reason :
			return "custom"
		for reason in self.all_reasons :
			if reason.get('reason', "custom").lower() == self.reason.lower() :
				return reason.get('ban_reason')

		return "custom"

	# ============================================================
	def requires_evidence(self) -> bool :
		"""True when the picked reason is marked "[Evidence required]" in its description."""
		if not self.reason :
			return False
		for reason in self.all_reasons :
			if reason.get('reason', "").lower() == self.reason.lower() :
				return reason.get('description', "").startswith("[Evidence required]")
		return False



