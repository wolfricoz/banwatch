---
layout: default
title: Evidence
nav_order: 5
---
<div style="text-align: center">
  <h1>Evidence</h1>
  <h6>This is how evidence works, and is used.</h6>
</div>

## What is evidence used for, and how is it stored?

When a user performs the command `/evidence add` or clicks the button `share with proof` when sharing their ban, the bot send a message in the channel informing the user that performed the command that their next message will be used as evidence.

Users can send text and files to be used as evidence, however **Currently you can not use discord's forward function**. When these are sent they are added in to the database and matched to the ban; if the ban is being reviewed the staff will immediately be shown this evidence so that we can base our judgements upon them.

Evidence can be viewed by other servers and it's  great way to inform other servers if you make a ban; you can store as much proof as you'd like - see it as a way to keep all your logging in one place!

Other servers only see the evidence of bans that are shared with them. Evidence of a ban that is hidden, still waiting for review, disputed, or removed (for example because the user was unbanned) is not shown to other servers. Your own server keeps seeing the evidence of its own bans while they are hidden or under review, so you can still manage it. Evidence of a ban about a minor is seen by Banwatch staff only, also not by the server that made the ban.

Do's:
* Provide evidence with enough context.
* Blur out unrelated names, we don't want to create targets for harassment.
* Provide both text describing what happened, and pictures or videos to back up those claims.

Dont's:
* Don't insult the user in your evidence.
* Include unrelated information (i.e the user has a cat).
* Search the support server for evidence to use; if you are banning based upon another ban please put 'cross-ban' infront of your ban.


## When Banwatch asks you for evidence

Banwatch can ask for evidence of a ban in your mod channel. The ban is hidden from other servers from that moment, and the copies they received are withdrawn. Your own server ban is not affected.

The request says why. When the banned user reported the ban, it is marked as **disputed** and the request tells you so. You don't get the text of their report. A disputed ban stays disputed, also after you add evidence, until Banwatch staff decide on it.
* **Submit Evidence**, or `/evidence add`, sends the ban back to review. If the evidence supports the ban reason, it is shared again.
* **Hide** keeps the ban hidden from other servers. For a disputed ban, this also ends the dispute.
* If you do nothing, or delete the message, the ban stays hidden and is removed from Banwatch after 90 days.

The request goes to the mod channel set with `/config change`. Without a usable mod channel you won't get it, and the ban stays hidden.

## Commands
### `/evidence add user:(user or uid) ban_id:(ban_id)`
Run this in the server you banned them in: only the server that made the ban and Banwatch staff can add evidence to it. Without `ban_id` the evidence goes to your own server's ban of that user. With `ban_id`, `user` must be the user of that ban. Evidence can't be added to a ban that has been removed.
When you run this command it ask you to provide evidence in the form of a discord message, this means you can include text AND attachments such as text files, images, and videos. These will then be linked to the user's ban or throw an exception if there is no ban found

If the ban is hidden or still waiting for review, the new evidence goes to the Banwatch team and a hidden ban goes back to review (a disputed ban stays disputed while staff review it), whether you send a message or use the text and file options. Until the team approves it again, other servers don't see the ban or its evidence.

By using this command you consent to the content of the message being saved.

### `/evidence get user:(user or uid) ban_id:(ban_id)`
You have to fill in either user or ban_id, do not fill in both.
If you fill in user you get all the evidence you can see, from all the bans
if you use ban_id, you get only evidence from one specific ban.
Evidence of hidden, unreviewed or removed bans from other servers is not included.

### `/evidence manage user:(user or uid) ban_id:(ban_id)`
You have to fill in either user or ban_id, do not fill in both.
This command allows you to view the evidence of a specific ban or user and manage them; this includes removing them if you're the original server who made the ban. It shows the same evidence as `/evidence get`; only the server that made the ban and Banwatch staff can remove an entry. 