---
layout: default
title: Evidence
parent: Commands
nav_order: 3
---

<h1>Evidence</h1>
<h6>version: 3.4: Now with a warning system!</h6>
<h6>Documentation automatically generated from docstrings.</h6>

Commands to add, retrieve, and manage evidence for user bans.


### `add`

**Usage:** `/evidence add <user> <ban_id> <info> <attachment1> <attachment2> <attachment3>`

> Adds evidence to a user's ban record.
Can be text, attachments, or both. Only the server that made the ban and BanWatch staff can add
evidence to it, and `user` must be the user of that ban. Other servers see it once BanWatch staff
approve it.

**Permissions:**
- `Moderate Members`

---

### `get`

**Usage:** `/evidence get <user> <ban_id>`

> Retrieves and displays all evidence for a given user or ban ID.

**Permissions:**
- `Moderate Members`

---

### `manage`

**Usage:** `/evidence manage <user> <ban_id>`

> Displays evidence in a paginated view for management.
The server that made the ban can request removal of an entry, which hides it from other servers until
BanWatch staff decide. BanWatch staff can change who sees an entry, or delete it.

**Permissions:**
- `Moderate Members`

---

