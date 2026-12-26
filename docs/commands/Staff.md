---
layout: default
title: Staff
parent: Commands
nav_order: 8
---

<h1>Staff</h1>
<h6>version: 3.4: Now with a warning system!</h6>
<h6>Documentation automatically generated from docstrings.</h6>

Commands for BanWatch staff members. These commands provide tools for managing and overseeing the bot's operations across servers.
Access to these commands is restricted to authorized staff only.


### `servers`

**Usage:** `/staff servers`

> Fetches and lists all servers the bot is currently in. This command is for internal staff use to get an overview of the bot's reach.

**Permissions:**
- Requires BanWatch Staff access.

---

### `serverinfo`

**Usage:** `/staff serverinfo <server>`

> Retrieves and displays detailed information about a specific server the bot is in. This includes owner, member counts, and bot-specific data.

**Permissions:**
- Requires BanWatch Staff access.

---

### `userinfo`

**Usage:** `/staff userinfo <user>`

> Displays detailed information about a specific user across all servers the bot shares with them. Includes ban history and server presence.

**Permissions:**
- Requires BanWatch Staff access.

---

### `verifyban`

**Usage:** `/staff verifyban <ban_id> <status> <provide_proof>`

> Changes the verification status of a ban. Verified bans are considered confirmed and may be treated with higher priority. Proof is required to verify, and the ban must be shared (approved) first.

**Permissions:**
- Requires BanWatch Staff access.

---

### `banvisibility`

**Usage:** `/staff banvisibility <ban_id> <hide>`

> Changes the visibility of a specific ban. Hidden bans will not appear in public logs or commands, making them visible only to staff. Making a ban visible again restores the status it had before.

**Permissions:**
- Requires BanWatch Staff access.

---

### `revokeban`

**Usage:** `/staff revokeban <banid> <reason>`

> Revokes a ban's log message from all servers. This action does not unban the user but removes the public announcement of the ban.

**Permissions:**
- Requires BanWatch Staff access.

---

### `amistaff`

**Usage:** `/staff amistaff`

> Checks if you are recognized as a BanWatch staff member. This is a simple way to verify your access level within the bot's permission system.

**Permissions:**
- None required for the user.

---

### `calc_banid`

**Usage:** `/staff calc_banid <user> <guild>`

> Calculates the unique ban ID that would be generated for a specific user in a specific guild. This is a utility for debugging and manual lookups.

**Permissions:**
- Requires BanWatch Staff access.

---

### `staff_visibility`

**Usage:** `/staff staff_visibility <server> <hide>`

> Sets the visibility of a server's bans within the BanWatch network. Hiding a server prevents its bans from being shared or viewed by other servers.

**Permissions:**
- Requires BanWatch Staff access.

---

### `audit_bans`

**Usage:** `/staff audit_bans <all_bans> <maximum>`

> Audits all bans or just unsent bans to ensure they meet BanWatch's guidelines and standards. This is a maintenance command for staff to keep the ban database clean and accurate.

**Permissions:**
- Requires BanWatch Staff access.

---

### `renew_ban`

**Usage:** `/staff renew_ban <ban_id> <reason>`

> Renews a verified ban's retention period once, by 5 years, for cases of harm to people. Verified bans otherwise expire 5 years after Banwatch recorded them; the weekly report lists those expiring within 30 days. The reason is recorded with your name.

**Permissions:**
- Requires BanWatch Staff access.

---

### `audit_evidence`

**Usage:** `/staff audit_evidence <sample>`

> Checks every evidence text against the flagged terms and the PII heuristics, and picks a random sample of evidence entries, preferring ones with screenshots, for you to review by hand. Read-only. The report quotes evidence, so only you see it.

**Permissions:**
- Requires BanWatch Staff access.

---

### `reports`

**Usage:** `/staff reports`

> Lists every open ban report: first the ones that need staff, then the ones where the ban is disputed and the server was asked for evidence. Those need nothing from staff until the server answers.

**Permissions:**
- Requires BanWatch Staff access.

---

