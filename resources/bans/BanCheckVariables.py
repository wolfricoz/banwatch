# Every entry here is compared against a NORMALISED reason (see BanChecker.normalise_reason): lower
# case, leading [silent]/[hidden] tags removed and surrounding punctuation stripped. Keep entries
# lower case and unpadded, or they will never match.
IGNORED_REASONS = (
	"",
	"none",
	"account has no avatar",
	"no reason",
	"no reason given",
	"no reason provided",
	"breaking server rules",
	"n/a",
	"test"
)

BAN_STARTS_WITH = (
	"[hidden]",
	"no pfp",
	"account has no avatar"
)

# Tags that moderators (or /ban, /reban) put in front of a reason. They say how the ban should be
# shared, not why the user was banned, so the rules look past them.
REASON_TAGS = (
	"silent",
	"hidden",
)

# Conviction-type language, seeded into flagged_terms with action "redact" by migration d7e2b4c9a1f3
# (compliance/04-dpia.md, action 6). A match sends a new ban to staff review before it is shared, and the
# daily clean_convict_bans task rewrites stored reasons that match. Word boundaries replace the old
# ILIKE '%pedo%' / '%groom%' / '%convicted%', which also matched "torpedo" and "bridegroom".
# The live list is the flagged_terms table: staff add or retire terms with /checklist, not here.
CONVICTION_TERMS = (
	r"\bpa?edo(?:s|philes?|philia)?\b",
	r"\bgroom(?:ed|er|ers|ing)?\b",
	r"\bconvict(?:ed|ion|ions)?\b",
)

# What clean_convict_bans writes in place of a reason that matches a "redact" term.
REDACTED_REASON = ("This account was removed due to a significant breach of Discord’s Terms of Service. Details "
                   "are not retained or disclosed, please reach out to the server for more information.")

# The catalogue's age reason (view/multiselect/selectreason.py). A ban with exactly this reason is an "age ban"
# under the minors policy (compliance/04-dpia.md, risk 5.6): marked minor_status="age", kept 2 years, evidence
# staff-only. Staff converting a minor's lesser-conduct ban use the same text, so other servers see one wording
# that says the user misrepresented their age without stating it.
AGE_REASON = ("Member provided inaccurate or false information regarding their age, violating server or platform "
              "policies.")
# Bans.minor_status values.
MINOR_AGE = "age"
MINOR_SERIOUS = "serious"
