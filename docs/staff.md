---
layout: default
title: Staff Guidelines
nav_order: 16
---

<h1 style="text-align: center">Staff Guidelines</h1>
<h6 style="text-align: center">This part of the documents is only relevant to BanWatch staff, but is available to the public for transparency.</h6>

## What is expected of a BanWatch staff member?

A BanWatch staff member is often an influential member in the community or a server owner who has volunteered their
time to help ensure that the bans we verify are legitimate and without bias.

We expect:

* A BanWatch staff member may not handle bans from their own servers, or when there is a conflict of interest.
* A BanWatch staff member should handle evidence with care to ensure no other users are targeted.
* A BanWatch staff member may investigate claims; even if these are not awaiting verification.
* A BanWatch staff member must ensure that ToS is followed in the servers they visit; as well as ensuring that banwatch
  follows discord ToS

## Approving bans

![staff_approval.png](images/staff_approval.png)

As you can see there are four buttons, each button has its own unique function which affects how bans are stored and/or broadcasted. By pressing one of the buttons you disable the rest.
* Approve with Proof (Verify): By verifying a ban, you confirm that the evidence supports the reason as written. Servers see it as "evidence reviewed by Banwatch staff". It does not mean Banwatch endorses the ban or has established what happened; the ban remains the reporting server's decision.
* Approve without proof: This is for bans which do not need proof, but are accidentally flagged by the filter.
* Inform Server: This hides the ban, withdraws any copies other servers have, and asks the server that made the ban for evidence with the message you pick. When the server adds evidence, the ban comes back to this queue.
* Hide Ban: If no proof is provided or the proof is insufficient, we will hide the ban; this means the ban wont be broadcasted and can not be viewed by regular users.

**Bans awaiting evidence:** the daily post of pending bans also lists the bans that still wait for evidence from their
server, disputed ones included, the longest waiting first. You don't have to act on them, but you can decide without the server:
* **Verify** makes the ban *verified* and shares it. When there is no evidence on record, you are asked to add it first.
  When there already is, review it before you verify.
* **Hide** makes the ban *rejected*, so it stays hidden and no longer waits.

If the banned user reported the ban, either decision closes the report and tells the reporter the outcome.

**Criminal allegations:** Banwatch does not carry them. When a reason accuses the user of a crime (grooming,
paedophilia, a conviction, ...), use Change Reason to describe the behaviour that was observed, or replace it with the
neutral ToS statement. The daily redaction does the latter automatically for the redact terms (`/checklist`).

**Minors:** when there is a credible indication that the banned user is under 18, run `/staff mark_minor`:
* **Age ban** for lesser conduct, or when the user was banned for their age: the reason becomes the standard age
  reason, in every server that received the ban, and the origin server is told the sharing changed (not why).
* **Serious harm** (threats, doxxing, targeted harassment, scams) keeps the reason, but only for a verified ban: review
  the evidence first. Never keep a minor's serious-harm record without reviewed evidence.

Either way the record is kept for 2 years and its evidence is shown to Banwatch staff only. Bans with the standard age
reason are marked as age bans automatically. A record that should not be kept at all goes to the operator, who erases it
with `/dev erase_ban` (reason "The user is under 18"); the origin server is then told it was removed, without a reason.

**Retention:** a ban record is kept for at most 3 years after Banwatch recorded it, a verified ban for 5 years, a record
about a minor for 2 years, and a hidden or rejected one for 90 days (for a ban that
is awaiting evidence or disputed: 90 days from the request or the dispute, but never longer than if it had stayed shared); then it is removed automatically and the origin server is told. A
verified ban about harm to people can be renewed once with `/staff renew_ban` and a reason: by 5 years, or by 2 for a
minor's serious-harm record. Age bans cannot be renewed. The weekly stats report lists the renewable bans that expire
within 30 days.

## Ban statuses

Every ban has one status: pending, awaiting evidence, disputed, unaudited, approved, verified, hidden, rejected or lifted. What they
mean is explained in [Bans](bans.md#ban-statuses). Only unaudited, approved and verified bans are shared. For staff:
* **Hide Ban** in the review queue makes a ban *rejected*. *Hidden* is for bans that the server or an automatic rule keeps
  private, and for `/staff banvisibility`.
* *Unaudited* bans are from before a server added BanWatch and never went through the ban checker. `/staff audit_bans` checks them.
* A server that opts out with `/config prebanwatch` has its imported bans deleted, not hidden. Hidden, rejected and disputed bans and bans awaiting evidence stay, so opting out and back in can't undo a staff decision.
* **Inform Server** makes it *awaiting evidence*, or keeps it *disputed* if the banned user reported it.
* *Disputed* only comes from a report and can't be chosen by hand. It ends when you approve or hide the ban, when the server
  hides it, or when the user is unbanned.
* On the website, a disputed or lifted ban can't be changed: decide on disputed bans in Discord, so the report is closed and
  the reporter gets the outcome.

Banwatch records every change of status: the old and new status, when, who made it (your name and user ID) and where. The
record never contains the ban reason or the text of a report. It is deleted together with the ban, and it is part of the data a
banned user can request (names of staff and moderators are redacted there).

## Handling reports

A user's `/appeal report` is posted in the staff channel, and it is also stored with the ban record: who reported it,
what they wrote, and when. The **Evidence request** field on the post says whether you need to do anything.

**The server was asked (most reports).** When the ban has no evidence, is not verified and was not checked after an
earlier report, Banwatch marks it as **disputed**, withdraws the copies in other servers and asks the server for evidence.
The server is told that the banned user disputes the ban, but not what the user wrote. You don't have to contact the server.
* The server adds evidence: the ban comes back to the review queue with the report shown on it, and stays disputed. Approve it to share the
  ban again, or hide it. Your decision closes the report and tells the reporter the outcome.
* The server hides the ban itself: the report is closed automatically and you get a note.
* The server doesn't answer, or deletes the request: the ban stays disputed until it expires. The server can still use
  `/evidence add`. If you make the ban visible yourself with `/staff banvisibility`, that closes the report too.
* The request could not be delivered (no usable mod channel, or Banwatch left the server): the ban is hidden all the
  same. Press **Request evidence** to try again once the server can be reached.

**Nothing was started.** The ban was verified, has evidence, was checked before, or is already hidden. This keeps people
from hiding any ban by reporting it. Read the report, then:
* **Request evidence** marks the ban as disputed, hides it and asks the server, with a message you pick. The server is told
  that the user disputes the ban; never quote or describe what the user wrote. The reporter is told that the ban is hidden.
* **Respond** talks with the reporter in their DMs; you stay anonymous to them.
* **Close report** when you are done, and pick what came of it. Banwatch records the outcome, your user ID and the time,
  and tells the reporter the outcome (not your name). Close it again to correct the outcome. Make the change itself (edit,
  hide, revoke) with the usual commands first: closing a report changes nothing about the ban. The exception is a disputed
  ban: decide on the ban itself, or close the report as "Ban hidden", which rejects the ban.

`/staff reports` lists every open report, the ones that need you first. `/staff approve_pending` leaves reported bans out;
decide on those one by one.

The staff-channel post is purged after 90 days; the stored report stays as long as the ban record and is deleted with
it. A user who asks for their data gets their reports, including the outcome.

## Commands
<h6>For all commands in this section, you must be registered as a staff member.</h6>

### `/staff servers`
This command allows you to view **all** the servers the bot is in, this command can be used for a quick glance at the servers and to find invites to the servers if investigation is needed.

### `/staff serverinfo server:(guild_id)`
This command allows staff to view information about a server, this is often used to determine if a server is legit as we have had a few users trying to make fake servers and spread false information. 

The information this command returns is: Owner + owner id, bot count, user count, role count, channel count, creation date, number of bans, invite, and MFA level. All of these can be used to decide the legitimacy of a server and should _never_ be shared outside of the staff channels.

### `/staff userinfo user:(user_id or user ping)`
This command allows staff to view information about an user: User name, id, common servers, the amount of bans, what flags they have, and when their account was created.

This information may not be shared outside of BanWatch's staff channels and should strictly be used for investigations.

### `/staff banverification ban_id:(ban id) status:(true/false) provide_proof:(true/false)`
With this command you can toggle a commands verification status, is a ban verified but it shouldn't be? then you run this command with the ban id, status on false and provide proof also on false.

When you run it with provide_proof on true, you will be prompted to provide proof. After proof has been provided it will set the ban to verified. All verified bans should have a minimum of one evidence. This only works on a shared ban: approve a hidden, pending or disputed ban first.

### `/staff reports`
Lists the open reports: first the ones that need staff, then the ones that wait for the server. Only you see the list.

### `/staff mark_minor ban_id:(ban id) handling:(age ban/serious harm)`
Applies the minors policy (see **Minors** above) to a ban whose user is credibly under 18. Serious harm requires a verified ban. The reply tells you when the record now expires.

### `/staff banvisibility ban_id:(ban_id) status:(True/False)`
With this command you can toggle the visibility of a ban; meaning if it is hidden or not. Making a ban visible gives it back the status it had before it was hidden; a ban that was never approved goes back to pending. We can hide bans that are false and/or irrelevant to regular users. This may be done upon request of the server or upon request of the user (if there is enough evidence that the ban is false).