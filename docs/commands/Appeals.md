---
layout: default
title: Appeals
parent: Commands
nav_order: 1
---

<h1>Appeals</h1>
<h6>version: 3.4: Now with a warning system!</h6>
<h6>Documentation automatically generated from docstrings.</h6>

Commands for users to appeal their bans or report unjust bans.


### `create`

**Usage:** `/appeals create <guild>`

> Allows a user to appeal a ban from a server they are banned from.
The user must not be on the bot's global blacklist.

**Permissions:**
- None required for the user.

---

### `report`

**Usage:** `/appeals report <guild>`

> Reports a ban to the BanWatch staff for review.
This is for bans that may be unjust or harmful.
If the ban has no evidence and staff never checked it, it is marked as disputed and hidden from other servers, and the server that made it is told that you dispute the ban and is asked for evidence. The server does not get the text of your report. It stays hidden unless that evidence arrives and staff approve it. Other reports go to the staff first.
You get the outcome in a direct message.
The user must not be on the bot's global blacklist.
The report is stored with the ban record, with how staff handled it, and is deleted together with that record.

**Permissions:**
- None required for the user.

---

