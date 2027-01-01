---
layout: default
title: Premium
nav_order: 8
---

# Premium features

Premium unlocks a handful of extra tools for servers that want more automation
and network reach. Everything below is optional and off until you turn it on.

## Cleanup

**Remove deleted accounts** — `/premium remove_deleted`

Discord accounts that get deleted leave behind "ghost" members and stale ban
entries. This command tidies them up, removing deleted users from your server
and your ban list in one go. BanWatch posts how many accounts it removed, with a
list, in the channel where you used the command.

**Remove deleted accounts every day** — `/premium toggle_feature`

Turn on `auto_remove_deleted`, and BanWatch does the same clean-up by itself once
a day, at 17:00 UTC. It posts a short summary in your mod channel, and only when
it removed something. It is off until you turn it on, and stops when your premium
ends.

Both need the **Ban Members** permission for the ban list and **Kick Members** for
your members. A removed ban counts as a normal unban: its BanWatch record is
deleted after 30 days, and with `unban_sync` on, the bans that cross-ban made from
it are lifted too.

## Bot-traps

Bot-traps are designed to automatically catch bad actors and self-bots. This is
the one place BanWatch will ban someone without asking first — because you
deliberately set the trap.

**Trap button** — `/premium bot_trap_button`

Creates a button that instantly bans anyone who clicks it. Genuine members have
no reason to press it, so it's a simple way to catch curious self-bots and
rule-breakers.

**Trap role** — `/premium bot_trap_role`

Designates a role that bans anyone it's assigned to. Useful against bots that
automatically grab every role they can.

## Network features

**Receive all bans** — `/premium toggle_feature`

Turns on a firehose of *every* ban made across the entire BanWatch network. This
is a lot of notifications — BanWatch will ask you to confirm before enabling it.
Most servers don't need this; the normal join-time warnings are usually enough.

**Cross-ban** — `/premium toggle_feature`

If you run more than one server, a ban made in your main server is automatically
applied to the others you own. You only need to enable it on the main server.
Afterwards BanWatch posts in your mod channel where the user was banned, where
they already were, and where it failed and why. A ban without a real reason is
not copied.

**Choose your servers** — `/premium server_group`

All your servers take part until you leave one out in this menu. Only the server
owner can use it, and only servers with the same owner are listed.

**Unban sync** — `/premium toggle_feature`

With `unban_sync` on, unbanning someone in your main server also lifts the bans
that cross-ban made from that ban. A ban that your other server made itself
stays, also when a moderator there used the Cross-Ban button. Cross-bans from
before this feature existed stay too.

**Shared warnings** — `/premium toggle_feature`

Turn on `shared_warnings` in a server, and the moderators of your other servers
see its warnings in `/warnings manage`. They can only read them, and the warnings
don't count towards punishments there. When a member is warned, your warning log
also says how many warnings they have in your other servers. Leave servers out
with `/premium server_group`.

## Faster moderation

**Temporary bans** — `/ban` with `days`

Fill in a number of days (1 to 365), and BanWatch lifts the ban when they are over.
With `cross_ban` on, the ban also counts in your selected servers, and ends there at
the same time. Temporary bans are always hidden from other communities. A ban that
was already running is still lifted if your premium ends.

**Ban presets** — `/premium ban_presets`

Your first preset is free. Save common ban reasons as presets so your team can apply consistent, ready-made
reasons in a couple of clicks instead of retyping them each time.

## Turning features on and off

Most toggles live under `/premium toggle_feature`, which walks you through
enabling or disabling each one. Bot-traps and ban presets have their own
commands listed above.

## Getting premium

Premium belongs to a server and works in all our bots. You can buy it on the
[dashboard](https://strykerdevelopment.com).

You can also buy it in the bot's Discord store, when the bot shows a buy button for it: use a premium command on a server
without premium, and pick the button under the answer. Both ways give the same premium.

Whoever bought premium in Discord manages it there, under **User Settings > Subscriptions**.

Your first subscription on the dashboard starts with a 30-day free trial.

## Messages about premium

BanWatch sometimes posts about premium in your mod channel: a week after it joins,
after a ban when you own more servers (at most once a month), and before a free trial
ends. Turn these off with `/config toggles`, key `premium_tips`.

## Related pages

- [Full command reference](commands/Premium.md)
- [Bans](bans.md) — how sharing and verification work.
