# Installation

This page is for somebody who installed Immich with Docker Compose, as Immich's own instructions describe. You need the
folder with Immich's `docker-compose.yml` and `.env`, and a terminal in that folder.

It takes about ten minutes of your time. After that the app makes the first map by itself.

## Before you start

- Immich is v3.3.4 or newer. The version is in Immich, at the bottom left.
- Smart Search is on, and Immich has finished it. In Immich, open **Administration**, **Job Queues** (**Jobs** in
  older versions). While **Smart Search** is still busy, the first map has only the photos that are done.
- There is enough free memory: see [What you need](../README.md#what-you-need).

## 1. Get the two files

Look first whether the folder has a file `docker-compose.override.yml` already. If it has, do not run the first command. Open
[our file](../deploy/immich/docker-compose.override.yml) instead, and copy its two services and its volume into yours.

```bash
curl -fLO https://github.com/IsaakVervenne/starlightbox/releases/latest/download/docker-compose.override.yml
curl -fL -o starlightbox.env https://github.com/IsaakVervenne/starlightbox/releases/latest/download/starlightbox.env.example
chmod 600 starlightbox.env
```

Do this only once. The first two commands replace files with the same names. The third makes sure that other users of the computer
cannot read your passwords.

**You should see:** `docker-compose.override.yml` and `starlightbox.env` next to Immich's `docker-compose.yml`. Docker
Compose reads the override file together with Immich's own file, so you never have to change Immich's file.

## 2. Fill in the three values

Open `starlightbox.env` in a text editor. Put each value between the quotes that are there. If a value has a single quote `'`
in it, put double quotes around it instead and write every `$` as `$$`.

| Value | What to put there |
|---|---|
| `STARLIGHTBOX_IMMICH_API_KEY` | A key that you make in Immich: click your picture, then **Account Settings**, **API Keys**, **New API Key**. Under **Permission**, give it `asset.view`, `asset.read` and `user.read`, and nothing else. Immich shows the key only once. The app will show the photos of the account you are signed in with |
| `STARLIGHTBOX_PASSWORD` | The password you will type to open Starlightbox. Make one up, of 12 characters or more. When you leave it empty, the app makes one |
| `STARLIGHTBOX_DB_PASSWORD` | A password for the new database user. You never have to type it again. `openssl rand -hex 24` makes a good one |

**You should see:** three lines with something between the quotes, such as `STARLIGHTBOX_PASSWORD='…'`.

## 3. Make the database user

Keep Immich running and have a backup of Immich that you can restore.

The command grants access to up to ten tables through `pg_stat_scan_tables`, a shared role that Postgres includes
on a fresh server. That way, you can restore a backup before installing Starlightbox. Other members, including
monitoring programs with `pg_monitor`, can read the same details about your photos and people. If another login
would gain access, setup lists it and stops. Add `--allow-other-readers` only if you trust every login listed.

```bash
docker compose run --rm --no-deps starlightbox-setup
```

The first time, Docker downloads the app, about 220 MB. Then the command signs in to Immich's database once, with Immich's own
password from `.env`. It creates `starlightbox_ro` and checks its access. Add `--print-sql` to see a manual example
without connecting. The example skips the safety checks and does not track grants for removal.

Some databases let every login create tables and functions in the `public` schema. Setup removes that permission
when Immich connects as a superuser and no other ordinary login is present. Otherwise it warns and leaves the
permission in place. Review the [database rights](../SECURITY.md#what-it-can-reach) before continuing if you see
that warning.

**You should see:** a few lines that say what it did, with “Done. Start the app now” near the end.

## 4. Start the app

```bash
docker compose up -d --no-deps starlightbox
```

**You should see:** `Started` behind the name of the container. Immich keeps running: with `--no-deps` this starts only
Starlightbox, also when you changed `.env`.

## 5. Open the page

Open <http://127.0.0.1:2290> in a browser on the same computer, and sign in with the password from step 2. Did you leave it
empty? This shows the one the app made:

```bash
docker compose exec starlightbox cat /data/login/password
```

**You should see:** a page that says how far the first map is, for example “Reading your photos…” and then “Making your star
map. The first time takes a few minutes…”. The map opens by itself. In a test with a new
Immich and 300 pictures, the first map was there after 3 minutes, with the 36 pictures that Immich had finished by then. All
pictures were on it after 9. A large library or a slow
computer takes longer.

When your photos have no captions, the app asks Immich up to 455 small searches to find names. That keeps Immich's machine
learning busy for a while.

The map starts with stars. The small photos for when you zoom in come after it. For 10,000 photos that takes 6 to 30 minutes
by our estimate, depending on how fast Immich gives them. You can use the map meanwhile.

New photos appear by themselves. The app looks for them every 15 minutes.

## Three likely mistakes

**The page does not open from another device.** Until you say otherwise, only the computer it runs on can open it. If
that computer has no screen, this is the first thing to change:
[Other devices in your home network](setups.md#other-devices-in-your-home-network).

**The page says that it may not read the Immich database yet.** Step 3 was skipped, or `STARLIGHTBOX_DB_PASSWORD` changed
after it. Run `docker compose run --rm --no-deps starlightbox-setup` again. It is safe to run more than once. When you changed the
password, also run `docker compose up -d --no-deps starlightbox`.

**The page says that Immich does not accept the API key, or search does not work.** The key was not copied whole, or it
lacks one of the three rights. Make a new key in Immich, put it in `starlightbox.env`, and run
`docker compose up -d --no-deps starlightbox`. The app reads that file only when its container is made, so a restart is not enough.

For every other message, see [Troubleshooting](troubleshooting.md).

## Next

- [Use](using.md) shows what you can do with the map.
- [Maintenance](maintenance.md) has the commands for an update and for taking everything away again.
