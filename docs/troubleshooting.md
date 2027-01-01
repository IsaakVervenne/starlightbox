# Troubleshooting

Search this page for the text that you see. Run the commands in the folder with Immich's `docker-compose.yml`.

The log says more than the page:

```bash
docker compose logs --tail 50 starlightbox
```

## The page does not open

**On another device.** By default only the computer itself can open it. See
[Other devices in your home network](setups.md#other-devices-in-your-home-network).

**On the computer itself.** Run `docker compose ps starlightbox`. If it keeps restarting, a setting is wrong. The log then has a
line with “configuration error” that names it:

- `STARLIGHTBOX_IMMICH_API_KEY` “is not set”: the value in `starlightbox.env` is empty.
- `STARLIGHTBOX_IMMICH_API_KEY` “holds a character that no API key has”: something came along when you pasted it, such as a
  space or a curly quote. Paste only the key, between plain single quotes.
- “must have 12 to 128 characters”: choose a longer password, or leave `STARLIGHTBOX_PASSWORD` empty.
- “the disk with the data folder is full”: make room on the disk. The app then starts by itself.
- “cannot write in the data folder”: this happens when you use a folder of your own for `/data`. Give it to user 10001:
  `sudo chown -R 10001:10001` with the name of the folder.

After a change in `starlightbox.env`, run `docker compose up -d --no-deps starlightbox`.

**Docker says `port is already allocated`.** Another program uses port 2290. In `docker-compose.override.yml`, change the first
`2290` of the line with `ports` to another number, and use that in the address of the page.

**Docker says `cannot assign requested address`.** The address in `STARLIGHTBOX_ADDRESS` is not one of this computer, or the VPN is not
up yet.

**Docker cannot download the image.** The computer needs internet for that. Look whether the name behind `image:` in
`docker-compose.override.yml` is still the one of [our file](../deploy/immich/docker-compose.override.yml).

## While starlightbox-setup runs

**“DB_PASSWORD is not set”.** You are not in the folder with Immich's `.env`, or the password has another name there.

**`STARLIGHTBOX_DB_PASSWORD` “is not set”** or “is shorter than 12 characters”. Fill in the third value of `starlightbox.env`.

**“Signing in to Immich's database did not work”.** Immich is not running, or `DB_PASSWORD` in `.env` is not the real password of the
database. The rest of the line says which. Immich uses `DB_PASSWORD` only when it makes its database, so a later change in `.env`
does not change the real password.

**“Immich has no tables in this database yet.”** Immich is new. Open it in the browser, make your account, and run the command again.

**“This version of Immich is not supported”** or “this version of Immich does not look as expected”. Your Immich is older than
v3.3.4, or newer than the app knows. Update the older one of the two.

**“There is a database user”**, followed by a name, “already, and setup-db did not make it”. Somebody made a user with that name by
hand. Nothing was changed. If nothing uses that user, delete it and run the command again.

**“would gain read access”.** Setup stopped before changing the database. Check every login it lists.
Only if you accept that those users can read the tables, run
`docker compose run --rm --no-deps starlightbox-setup --allow-other-readers`. See
[Who else can read the tables](privacy.md#who-else-can-read-the-tables).

## Before the first map

The page asks every few seconds how far the first map is, so it changes by itself. During the first build, naming
constellations without captions runs up to 455 small searches through Immich, which keeps Immich's machine learning
container busy for a while.

**“Waiting for the Immich database…”** or “Waiting for Immich to start…”. Wait a few minutes. If it stays, look whether Immich itself
works. When Immich runs in another Compose project, the app cannot find it. This also shows after a restart, when there is a map
already: the app first asks Immich whose API key it has. The map comes back by itself.

**“Something else than Immich answers at its address.”** While Immich starts, a proxy in front of it can answer. If it stays, look at
`STARLIGHTBOX_IMMICH_URL`: normally you do not set it, and the app uses `http://immich-server:2283`.

**“may not read the Immich database yet.”** Run `docker compose run --rm --no-deps starlightbox-setup`. If you
did that already, `STARLIGHTBOX_DB_PASSWORD` changed after it, or it stopped with an error. Run it again and read what it says.

**“This version of Immich is not supported yet.”** Your Immich is older than v3.3.4, or an update of Immich changed something that
the app needs. Look for a new version of the app: [Update](maintenance.md#update-starlightbox).

**“Immich does not accept the API key in starlightbox.env.”** Make a new key in Immich, put it in `starlightbox.env`, and run
`docker compose up -d --no-deps starlightbox`.

**“It is not clear whose photos to show.”** The key may not say whose it is. Then either several accounts have photos, or the
key does not see the photos of the one account that has them. Give the key the right `user.read`, or fill in `STARLIGHTBOX_OWNER_ID`: see [Several Immich accounts](setups.md#several-immich-accounts).

**“There are no photos in Immich yet.”** The app shows only the account that made the key. If your photos belong to another
account, make a key with that one.

**“Waiting until Immich has looked at your photos”.** Immich's Smart Search has not finished a single photo. In Immich, look under
**Administration** at the jobs. Smart Search has to be on, and the machine learning container has to run.

**“There is not enough free memory to make the star map.”** The app needs 2 GiB free for up to 10,000 photos, 3 GiB for
up to 20,000, 4 GiB for up to 75,000, and 1 GiB more for each further 25,000 photos. It tries again by itself. Stop
something else for a while: the map is only made again when
something changed. A memory limit on the container has to be higher than that too.

**“Making the star map was stopped, most likely because memory ran out.”** As above. Fewer processor cores may need less memory: try
`STARLIGHTBOX_THREADS=2` in `starlightbox.env`.

**“Making the star map failed.”** The log says why. If that does not help you, see [Asking for help](#asking-for-help).

**“The file with your choices in Sources is damaged and has no good copy. No star map is made”.** The app does not know any
more which photos you left out. To start without choices, run
`docker compose exec -w /data/sources starlightbox rm -rf sources.json history`. The map then shows everything,
and you can choose again in “Sources”.

**“Paused by the pause file.”** This only happens when you set `STARLIGHTBOX_PAUSE_FILE` (see [the pause file specification](specs/lock-helper.md)).

## Signing in

**“The password is incorrect.”** The password is the one in `starlightbox.env`, not the one of Immich. If you left it empty:
`docker compose exec starlightbox cat /data/login/password`. A password with a `$` in it needs the single quotes around it.
If a password contains a single quote `'`, wrap it in double quotes (`"..."`) and write every `$` as `$$`, or use
`STARLIGHTBOX_PASSWORD_FILE`.

**“Too many failed attempts.”** Wait until the time that the page gives has passed, at most a minute.

**“did not come from Starlightbox itself and was refused.”** A proxy changes the address on the way. Let it pass on the name that the
browser asked for: `proxy_set_header Host $http_host;` in nginx.

**“Your connection is not encrypted.”** This is a warning, and everything works. See [HTTPS](setups.md#https).

**“Your session has expired.”** Sign in again. This happens after 30 days without a visit, after a new password, and after
a change of the Immich account. The first update that ties a session to its account ends it once too.

## On the map

**“This browser cannot draw WebGL”** or “WebGL has stopped.” The browser has no access to the graphics chip. Switch on hardware
acceleration in the settings of the browser, or try another browser.

**Stars do not turn into photos.** After the first map, the small photos come one by one, which can take from minutes to hours. If some
never come, Immich may store its thumbnails as JPEG XL, a choice in Immich v4. The app cannot read that format, and the log
says so. Choose WebP or JPEG in Immich's image settings and let Immich make the thumbnails again.

**There are no constellations.** You need 200 photos that Smart Search has looked at.

**A constellation is called “Constellation” with a number.** The app found no name for it.

**“Albums cannot be chosen yet”.** Run `docker compose run --rm --no-deps starlightbox-setup` again.

**“Immich cannot be reached.”** or “The Immich database cannot be reached.” Immich is stopped or busy with an update. Try again in a
minute.

**“Your browser cannot play this video.”** Try another browser, or open the video in Immich.

## Search

**“No caption contains this text.”** Press Enter to search by meaning. That also finds photos without captions.

**“The search model is still loading.”** Immich loads its model at the first search. Try again in half a minute.

**“The Immich search model cannot be reached.”** Look whether Immich's machine learning container runs.

**“Immich does not let Starlightbox search.”** The API key lacks `asset.read`. Change the key in Immich, or make a new one and put it in
`starlightbox.env`.

**“Smart search is switched off in Immich.”** An administrator can switch it on under **Administration**, **Settings**, **Machine
Learning**.

**A photo is not found.** Search by meaning leaves out the archive, and photos that are newer than the map.

## New photos stay away

The map you have stays, also when something is wrong. New photos normally appear within 15 minutes after Immich has looked at them.

Open the settings with the gear and look under “Status”. It says when the app last looked at Immich, and what went wrong. The
most important messages also come on the map itself.

**“may not read everything it needs from Immich any more”** or “may not read what it needs from Immich any more”. An Immich
update can take away the right to read a table. Run `docker compose run --rm --no-deps starlightbox-setup` to give it back.

**“Immich keeps something the star map needs in another place now.”** An Immich update changed the database. Look for
[a new version](maintenance.md#update-starlightbox) of the app.

**“Immich does not give these now.”** Under it is what is missing, such as people or places. New photos come without it. When the
page shows a command, run it. Else a new version of the app has to bring it back.

**“a choice in Sources needs something”**. You left out an album or a person, and the app cannot see now which photos that are.
It then shows no new photos, so that none appears that you left out. Wait for a new version of the app, or take that choice out
in “Sources”. The photos it kept away then appear.

**“the file with your choices in Sources is damaged”.** Open “Sources”, choose again what to leave out, and save. Until then the
map stays as it is, without new photos, so that nothing appears that you left out before.

**“The file with your choices was damaged, so an earlier copy of it applies.”** You see this in “Sources”. Your last change may be
missing. Check your choices and save.

**“could not be updated several times in a row”**. “Status” has the reason:

- “The Immich database did not answer.” or “Immich did not answer.” Look whether Immich itself works.
- “The file with your choices in Sources is damaged and has no good copy.” Open “Sources”, choose again what to leave out, and
  save.
- “Immich does not accept the API key.” or “It is not clear whose photos to show.” See
  [Before the first map](#before-the-first-map).
- “There are no photos in Immich now”. The account of the API key has no photos any more.
- “Something went wrong.” The log says why.

**“too little memory since”** a certain time. See “There is not enough free memory” under
[Before the first map](#before-the-first-map).

**“Immich is looking at all photos again.”** This happens after you choose another search model in Immich. Wait until it is done.

**“was not tested with this version of Immich.”** Your Immich is newer than the app. As long as the map works, you do not have to
do anything.

**“Status” shows nothing wrong.** “Photos waiting for Immich” are photos that Smart Search has not finished. Look in “Sources”
whether you left the photos out. Photos in the archive only show with “Show archive” on, and of a stack only the front photo is
on the map.

## Asking for help

[Open an issue](https://github.com/IsaakVervenne/starlightbox/issues) with your version of Immich, the number of photos, and the last
lines of the log. Everybody can read an issue. Leave out photos, names, places, passwords and the address of your server.
