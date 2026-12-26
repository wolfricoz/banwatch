import enum

from project.data import CONTACT_EMAIL, PRIVACY_POLICY

contact_notice = (
  f"-# Need to report an issue with BanWatch itself, or unable to reach us on discord? "
  f"Email us at {CONTACT_EMAIL} and we will get back to you."
)

# Data protection rights (GDPR Arts. 15-21) are owed by BanWatch directly. They are separate from appeals and
# reports, need no prior appeal, and are never blocked by a blacklist (compliance/04-dpia.md, risk 5.11).
rights_notice = (
  f"**Your data rights:** you can ask BanWatch for a copy of your record, to correct it, to delete it, or "
  f"object to it, at any time, by emailing {CONTACT_EMAIL}. This is separate from appeals and is never "
  f"blocked by a blacklist. Privacy policy: <{PRIVACY_POLICY}>"
)

# The field on a verified ban's embed. Worded so it cannot be read as Banwatch vouching for the allegation
# (compliance/04-dpia.md, action 15).
EVIDENCE_REVIEWED = {
  "name"  : "Evidence reviewed by Banwatch staff",
  "value" : "Staff checked that the evidence supports this reason. Banwatch does not establish what "
            "happened; the ban is the reporting server's decision.",
}

evidence_message_template = (
  "Please send a message with the evidence you would like to add to {user}'s record, this will be added to the ban ID {ban_id} in our support server. Other servers can see it once BanWatch staff approve it."
  "\n Type `cancel` to cancel."
  "\nPlease avoid uploading:"
  "\n* Personal information (irl information such as a persons name, date of birth, where they live, government documentation, etc)"
  "\n* We recommend you blur out any usernames or profile pictures of other users in the evidence for user safety. This free tool does it for you: <https://strykerdevelopment.com/moderator-tools/screenshot-redactor>"
  "\n* Please do not upload any illegal content such as CP. If you have evidence of this please contact the authorities and Discord Trust & Safety immediately."
  "\n* Please sufficiently black out any NSFW content in the evidence; we prefer to not broadcast NSFW content"
  "\n\n**Forwarded Messages are now officially supported.**")


evidence_warning_message_template = (
  "Please send a message with the evidence you would like to add to {user}'s record, this will be added to the warning ID {warning_id} locally (Only your server can see it!)."
  "\n Type `cancel` to cancel."
  "\nPlease avoid uploading:"
  "\n* Illegal content such as CP. If you have evidence of this please contact the authorities and Discord Trust & Safety immediately."
  "\n\n**Forwarded Messages are now officially supported.**")

class BotMessages(enum.Enum):
	BLACKISTED = (f"🚫 You are blacklisted from using this bot. If you believe this is a mistake, you can appeal by "
	              f"emailing {CONTACT_EMAIL}. Being blacklisted does not affect your data rights: requests for a copy, "
	              f"correction or deletion of your BanWatch record can always be sent to that address.")

	def __str__(self):
		return self.value