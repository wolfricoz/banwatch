"""The statuses of a ban (bans.status) and what each one means.

One value per ban. Every change goes through BanTransactions, which stamps bans.status_changed_at and adds a row to
ban_status_history. Whether other servers see a ban follows from its status (SHARED), together with the visibility of
its server, which is a setting of the server and not of the ban.

The website reads and writes the same column (App\\Support\\BanStatus in botdashboard): keep the two lists the same.
"""

PENDING = "pending"  # waits for BanWatch staff
AWAITING_EVIDENCE = "awaiting_evidence"  # hidden until the server adds evidence; no report behind it
DISPUTED = "disputed"  # hidden while a /appeal report about it is checked; only a report leads here
UNAUDITED = "unaudited"  # shared, from before BanWatch joined, never went through the ban checker (/staff audit_bans)
APPROVED = "approved"  # shared, evidence not reviewed
VERIFIED = "verified"  # shared, evidence reviewed by staff
HIDDEN = "hidden"  # kept private by the server, by staff or by an automatic rule
REJECTED = "rejected"  # staff reviewed it and did not share it
LIFTED = "lifted"  # the user was unbanned; bans.deleted_at starts the 30 days until it is purged

STATUSES = (PENDING, AWAITING_EVIDENCE, DISPUTED, UNAUDITED, APPROVED, VERIFIED, HIDDEN, REJECTED, LIFTED)

# Other servers see these.
SHARED = (UNAUDITED, APPROVED, VERIFIED)
# Kept from other servers by a decision or an open question, as opposed to a new ban nobody has looked at (PENDING).
CONCEALED = (HIDDEN, REJECTED, AWAITING_EVIDENCE, DISPUTED)
# What a concealed ban can go back to when it is made visible again.
RESTORABLE = (PENDING, *SHARED)
# Hidden while the server is asked for evidence: the 90 days count from status_changed_at (classes/ban/retention.py).
EVIDENCE_REQUESTED = (AWAITING_EVIDENCE, DISPUTED)

LABELS = {
	PENDING           : "Pending",
	AWAITING_EVIDENCE : "Awaiting evidence",
	DISPUTED          : "Disputed",
	UNAUDITED         : "Unaudited (pre-BanWatch)",
	APPROVED          : "Approved",
	VERIFIED          : "Verified",
	HIDDEN            : "Hidden",
	REJECTED          : "Rejected",
	LIFTED            : "Lifted",
}

# Where a change was made (ban_status_history.source).
BOT = "bot"
WEBSITE = "website"
MIGRATION = "migration"

# Why (ban_status_history.reason_code). Fixed codes only: a ban or report reason never goes into the history.
ADDED = "added"
READDED = "readded"
DECIDED = "decided"
VERIFICATION = "verification_changed"
HIDDEN_BY_SERVER = "hidden_by_server"
HIDDEN_BY_STAFF = "hidden_by_staff"
HIDDEN_BY_RULE = "hidden_by_rule"
UNHIDDEN = "unhidden"
EVIDENCE_ASKED = "evidence_requested"
REPORTED = "reported"
EVIDENCE_ADDED = "evidence_added"
REVOKED = "revoked"
UNBANNED = "unbanned"

# Who made a change when the two-hourly sweep did (changed_by and approved_by).
SWEEP = "system: ban sweep"


# ============================================================
def legacy_flags(status: str, approved: bool = False, verified: bool = False) -> dict[str, bool] :
	"""The old approved/verified/hidden columns for a status, given what they are now. Kept in step for one release, so
	a rollback behaves as before; nothing in the bot reads them. HIDDEN and LIFTED leave approved and verified alone."""
	if status in (HIDDEN, LIFTED) :
		flags = {"approved" : bool(approved), "verified" : bool(verified)}
		return {**flags, "hidden" : True} if status != LIFTED else flags
	if status in CONCEALED :
		return {"approved" : True, "verified" : bool(verified), "hidden" : True}
	return {"approved" : status != PENDING, "verified" : status == VERIFIED, "hidden" : False}
