---
layout: default
title: Bans
nav_order: 4
---

<h1 style="text-align: center;">Bans</h1>
<h6 style="text-align: center;">Learn how BanWatch handles bans, and about the suite of ban management commands.</h6>

## How are bans processed?
When you ban someone, BanWatch will automatically respond to this event and check if your server allows bans to be publicly shown, if the ban has  [hidden] tag or has no ban reason then these are logged as hidden bans by BanWatch. Hidden bans are never shown.

If you want the ban to be shown when someone uses the lookup command, but not be broadcasted you can add the [silent] tag to your ban message.

However now in version 3.0 when you do not add these, you will get an embed with the choices: 
* 'share': The ban will be broadcasted to all the servers where the user is present.
* 'share with proof': This will broadcast the ban after proof is supplied, proof helps other servers to make more informed choices. Other servers see the proof once BanWatch staff approve it. Evidence is also required for your ban to be verified by BanWatch staff.
* 'silent': This will not broadcast the ban, but the ban will not be hidden; meaning that when the user joins a server with BanWatch this ban will still be displayed to the staff of the server.
* 'hide': This completely hides the ban from all the servers, it will not be announced and only BanWatch staff can see it.

Once you've made your choice, BanWatch will fetch the ban and add it to the database with the staff member who added the ban; if the staff member is a bot it will default to the server owner. After this is done BanWatch will check for sensitive words (this list will not be public as we wish to avoid people from trying to bypass them). 

If a sensitive word is found then the ban must be approved by a BanWatch Staff member, this is to prevent harmful rumors to circulate without adequate proof. You may be requested to submit additional proof.

## Ban statuses
Every ban in Banwatch has one status. Your own server ban is not affected by it.

| Status | What it means | Other servers see the ban |
|---|---|---|
| Pending | Waiting for Banwatch staff to review it. | No |
| Awaiting evidence | Banwatch asked your server for evidence. The ban is hidden until you add it and staff approve it. | No |
| Disputed | The banned user reported the ban with `/appeal report`. It is hidden while Banwatch checks it. | No |
| Unaudited (pre-BanWatch) | Shared. The ban is from before your server added Banwatch and has not been checked against the ban rules yet. | Yes |
| Approved | Shared. Staff did not review evidence for it. | Yes |
| Verified | Shared. Staff reviewed the evidence. | Yes |
| Hidden | Kept private, by your server or by an automatic rule. | No |
| Rejected | Staff reviewed the ban and decided not to share it. | No |
| Lifted | The user was unbanned. The record is deleted after 30 days. | No |

Banwatch keeps a history of these changes: the old and new status, when it changed, and who or what changed it. It is deleted together with the ban.
 
