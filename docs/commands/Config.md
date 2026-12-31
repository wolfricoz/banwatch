---
layout: default
title: Config
parent: Commands
nav_order: 2
---

<h1>Config</h1>
<h6>version: 3.4: Now with a warning system!</h6>
<h6>Documentation automatically generated from docstrings.</h6>

Configure BanWatch for your server. Set channels, toggle features, and check permissions.


### `help`

**Usage:** `/config help`

> If you're feeling stuck or need assistance with configuring the bot, this command will provide you with helpful information and guidance.

---

### `change`

**Usage:** `/config change <option> <channel>`

> Changes server-specific settings for BanWatch.

**Permissions:**
- `Manage Server`

---

### `appeals`

**Usage:** `/config appeals <allow>`

> Enables or disables the ban appeal system for this server.

**Permissions:**
- `Manage Server`

---

### `visibility`

**Usage:** `/config visibility <hide>`

> Toggles whether this server's bans are visible in public lookups.

**Permissions:**
- `Manage Server`

---

### `prebanwatch`

**Usage:** `/config prebanwatch <bans>`

> Chooses whether bans made before BanWatch joined your server are added to BanWatch. If you opt out, they are not imported, and the ones that were already imported are permanently deleted from BanWatch with their evidence and appeals, without any message. New bans are not affected. Opting back in imports the bans from Discord again with their original date, but without the old evidence.

**Permissions:**
- `Manage Server`

---

### `permissioncheck`

**Usage:** `/config permissioncheck`

> Checks if the bot has the required permissions in the current channel and server. This is the first step in troubleshooting if the bot is not functioning as expected. Please run this command before contacting support.

**Permissions:**
- None required for the user.

---

