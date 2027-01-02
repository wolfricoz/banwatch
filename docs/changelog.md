---
layout: default
title: Changelog
nav_order: 18
---

# Changelog

A friendly summary of what's changed in BanWatch. The newest version is at the
top.

> This page is maintained by hand. When you ship a new build, add a short,
> plain-language entry here so server owners can see what's new.

## Next version — Ban statuses

- Every ban now has **one clear status**, such as *awaiting evidence*, *disputed*
  or *verified*, in Discord and on the website. See
  [Bans](bans.md#ban-statuses).
- When a banned user reports a ban that has no evidence, it becomes
  **disputed**: it is hidden from other servers, and your server is told and
  asked for evidence. See
  [When Banwatch asks you for evidence](evidence.md#when-banwatch-asks-you-for-evidence).
- Making a hidden ban visible gives it back the status it had before.
- You can now **keep bans from before you added BanWatch out of it**. BanWatch
  asks when it joins, and `/config prebanwatch` changes it later. Bans that were
  already imported are deleted from BanWatch without any message, and come back
  from your Discord ban list if you change your mind.
- Bans from before a server added BanWatch that were never checked against the
  ban rules now show the status *unaudited*. They are still shared.
- **Evidence is checked before it is shared.** BanWatch staff approve every new
  piece of evidence before other servers can see it, and can keep a piece
  confidential or hidden. See [Evidence](evidence.md).
- When a ban is no longer shared, its evidence also leaves the channel where
  moderators of other servers could read it. When a ban is deleted, the original
  evidence and its files are deleted too.
- **Premium in Discord.** Premium bought in the bot's Discord store counts right
  away, in all our bots. See [Premium](premium.md#getting-premium).
- **Server groups (premium).** Choose which of your servers get your cross-bans
  with `/premium server_group`, see in your mod channel where each ban worked,
  and turn on `unban_sync` to lift those bans again when you unban someone. See
  [Premium](premium.md#network-features).
- **Temporary bans (premium).** Fill in `days` with `/ban` and the ban ends by
  itself, in all your selected servers. See [Premium](premium.md#faster-moderation).
- **Shared warnings (premium).** Let the moderators of your other servers read the
  warnings a member got in this one. See [Premium](premium.md#network-features).
- **Automatic clean-up of deleted accounts (premium).** Turn on `auto_remove_deleted`
  with `/premium toggle_feature`, and BanWatch removes deleted accounts from your
  ban list and your server once a day. `/premium remove_deleted` now posts its
  result when the work is done, and says what it could not remove. See
  [Premium](premium.md#cleanup).
- **One ban preset is free**, and a premium command in a server without premium now
  says what it does and how to try it.
- BanWatch can post about premium in your mod channel, at most once a month. Turn it
  off with `/config toggles`, key `premium_tips`.
- The buttons under `/warnings manage` now need the same permission as the command.
- **Premium settings work as they should.** The bot trap role and the warning
  limits can be changed after they are first set, only members with Manage Server
  can use `/premium toggle_feature`, and the full ban feed stops when premium ends.
- Asking to **remove evidence** hides it from other servers at once; staff then
  delete it or keep it.
- New **Evidence page** on the dashboard, with the status of the evidence for
  your server's bans.
- New [screenshot redactor](https://strykerdevelopment.com/moderator-tools/screenshot-redactor)
  on the website: it finds the names and avatars in a Discord screenshot and
  blacks them out. Everyone can use it, and it also works on evidence pictures.

## 3.4 — Warning system

- Added a full **warning system**. Give members warnings with `/warnings warn`,
  review them with `/warnings manage`, and set automatic timeouts, kicks, or
  bans once someone reaches a threshold with `/warnings punishments`. See
  [Warnings](warnings.md).

## 3.2

- General improvements and fixes across bans, appeals, and evidence.

## 3.0 — Evidence & verification

- Introduced the **evidence management system** for attaching proof to bans. See
  [Evidence](evidence.md).
- Added **verified bans** — bans reviewed and confirmed by the BanWatch team.
- New sharing choices when you ban someone: *share*, *share with proof*,
  *silent*, and *hide*. See [Bans](bans.md).

## Earlier

- The core of BanWatch: ban monitoring, cross-network lookups, join-time
  warnings, real-time ban updates, and invites back to a banned user's origin
  server.

---

*Looking for what a specific command does? See the
[command reference](commands.md).*
