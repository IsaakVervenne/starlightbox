# Privacy and security

[SECURITY.md](../SECURITY.md) says how to report a security problem, and which rights the app has in Immich. This page says
where your data is and who can see it.

## What is stored where

| Where | What | How to delete it |
|---|---|---|
| The volume `immich_starlightbox` | The last maps, with dates, places, coordinates, people's names and captions of your photos; a small version of every photo; larger pictures that somebody looked at, 2 GiB at most; your choices in Sources, with folders and with ids of albums and people, also those of an account you showed before; the password that the app made, if it made one | [Remove](maintenance.md#remove) |
| `starlightbox.env` | The API key and the two passwords, readable for whoever can read the file | Delete the file |
| Immich's database | One extra user, which can only read | `starlightbox-setup --undo` |
| Immich | The API key you made | In Immich, under **Account Settings**, **API Keys** |
| The browser | Your settings for the page, a sign-in cookie, map files, and pictures in the browser's own cache | “Sign out” removes the cookie. Clear the data of the site for the rest |

Your original photos and videos stay in Immich. A video goes from Immich through the app to your browser and is not kept.

The log of the container has counts, times and error messages. It is made to hold no names, places, captions or file names. Read it
before you show it to somebody all the same.

## No contact with the outside

The app talks to Immich and to Immich's database, and to nothing else. It collects no usage statistics, looks for no updates
and loads no fonts or maps from other sites. The links “Open in Immich” and the credit on the street map open another page
only when you click them.

## Where it is safe to run

At home, or through a VPN. By default only the computer itself can open the page.

**Do not put it on the open internet.** It is a young app, and nobody outside the project has checked its security. If you decide to
do it anyway, two things are the minimum:

- HTTPS, through [a proxy](setups.md#https). Without it, others on the way can read your password and photos.
- A long password that you use nowhere else. The one the app makes when you leave `STARLIGHTBOX_PASSWORD` empty is strong enough.

## Who can see your photos

Everybody with the password can see the same map, including archived photos. The builder leaves out partners' photos,
the locked folder and the trash. If you lock or trash a photo after a build, parts of it can still appear as described below.

After a few wrong passwords, the next try has to wait, up to a minute each time. A new password signs everybody out, and so
does [another Immich account](setups.md#several-immich-accounts).

The app shows nothing until it knows which Immich account the API key belongs to. After a restart it asks Immich again, so
the map stays away while Immich is down.

## When a photo is locked, deleted or excluded

Starlightbox checks Immich when it starts, when it loads a new map and about every five minutes. Once the check finds a
locked, trashed, deleted, hidden or offline photo, the server stops sending its pictures and video. It leaves the photo
out of searches by meaning and similar photos. It also removes cached thumbnails and previews from the server.

If the check fails, the server keeps the last result. After a restart it has only the last successful map to go by until
a check succeeds. A photo hidden since that build can still be available during that time.

The map files still contain the star, its date, place, people's names, caption and a blurry placeholder. Caption search
can still find it. The small pictures used when you zoom in also stay on disk until the builder cleans them up.
If builds keep failing, these files remain. The checks against Immich continue even when a build fails.

If the file with your choices in Sources gets damaged, the app uses its last good copy. Without one it makes no new map, so
that photos you left out do not come back.

A choice in Sources hides stars in the app. The server can still send their pictures until it loads a map built without
them. The builder removes older maps that contain a photo missing from the new map. The server normally checks for a
new map every 30 seconds. Once it loads the new map, it refuses those older maps and clears stale thumbnails and previews.

An open tab can keep pictures and map data in memory until you reload. The browser can reuse a thumbnail or preview for
15 minutes before checking with the server again. That check does not erase the file. Map files can stay in the
browser's cache for a year. To remove local copies, close the tabs and clear the site's data and
the browser's cached images and files.

## Who else can read the tables

`starlightbox-setup` gives the right to read the ten tables to a group that every Postgres has, `pg_stat_scan_tables`, and makes the
app's user a member of it. That way a backup of Immich can be restored on a new server.

Another program that signs in to the same database can also be in that group. That is so for some monitoring programs, through
`pg_monitor`. It can then read those tables too. `starlightbox-setup` names such users when it finds any. In a standard
Immich there are none. [This decision](decisions/0011-read-rights-that-survive-a-restore.md) has the details.
