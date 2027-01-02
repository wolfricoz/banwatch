from enum import StrEnum

premium_toggles = {
	'receive_all': "Are you certain you want to receive __ALL__ bans made by BanWatch? This will flood your server with ban notifications.",
	'cross_ban': 'Bans made in this server will also be applied to other servers you own, only the main server needs it enabled. Choose which servers with /premium server_group.',
	'unban_sync': 'Unbanning someone in this server also lifts the bans cross_ban made from that ban in your other servers. Their own bans stay.',
	'auto_remove_deleted': 'Once a day, deleted Discord accounts are removed from your ban list and kicked from your server. The result is posted in your mod channel.',
	'shared_warnings': 'Moderators of your other servers can see the warnings given in this server, read-only. Choose which servers with /premium server_group.',
}

premium_roles = {
	"trap_role": "Role that will be automatically banned when assigned.",
}

# Free, server-level on/off switches, exposed through /config toggles. Unset counts as enabled:
# BanWatch does not seed per-guild toggle rows the way ageverifier does, so switching one off
# writes an explicit DISABLED row.
available_toggles = {
	'log_config_changes': "Post a notice in the mod channel whenever this server's BanWatch configuration is changed, from Discord or from the dashboard.",
	'premium_tips': "Post a message about premium in the mod channel now and then, at most once a month, and before a free trial ends.",
}

# Whether bans made before BanWatch joined are imported (classes/ban/prebanwatch.py). Unset counts as enabled. Not in
# available_toggles: changing it also hides or restores bans, so it has its own command, /config prebanwatch.
IMPORT_PREBANWATCH = "import_prebanwatch"

class Channels(StrEnum):
	MOD_CHANNEL = "modchannel"
	INVITE = "INVITE_CHANNEL"
	WARNING_EVIDENCE_ARCHIVE = "WARNING_EVIDENCE_ARCHIVE" # This is where the evidence messages are stored
	WARNING_LOG = "WARNING_LOG" # this is where warnings are stored.

class WarningConfigs(StrEnum):
	TIMEOUT_WARNINGS = "TIMEOUT_WARNINGS"
	KICK_WARNINGS = "KICK_WARNINGS"
	BAN_WARNINGS = "BAN_WARNINGS"