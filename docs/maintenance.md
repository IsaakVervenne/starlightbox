# Maintenance

Run all commands in the folder with Immich's `docker-compose.yml`.

## Update Starlightbox

Read the [changelog](../CHANGELOG.md) first. Then:

```bash
docker compose pull starlightbox
docker compose up -d --no-deps starlightbox
```

`--no-deps` restarts only Starlightbox and leaves Immich's containers untouched, even if `.env` changed or newer Immich
images were pulled. Your map and settings stay. Some versions make the map again. You then keep the old one until the
new one is ready.

An Immich update with `docker compose pull` also gets the newest Starlightbox. The number behind the name of the image in
`docker-compose.override.yml` says which versions that can be: `0.1` gives 0.1.1, 0.1.2 and so on, and never 0.2. To choose the
moment yourself, put a full number there, such as `0.1.0`.

## After an Immich update

Usually there is nothing to do. An update can take away something the app needs. The map you have then stays, and the page says
what is wrong and what you can do. Often this is enough:

```bash
docker compose run --rm --no-deps starlightbox-setup
```

[New photos stay away](troubleshooting.md#new-photos-stay-away) explains each message.

An Immich version that is newer than the ones under [What you need](../README.md#what-you-need) was not tested. Immich's own data
is safe, because the app cannot write to it. The map can stop getting new photos.

## Backup

Starlightbox has no photos of its own, and it can always make a new map. What you would lose are your choices in Sources, the
password the app made, and the names and colours of the constellations, which can come out differently in a new map.

Run this block in Bash on Linux. It stops only Starlightbox, and refuses to replace an earlier backup. When the copy
itself fails, no file is left and the app stays stopped: `docker compose up -d --no-deps starlightbox` starts it again.

```bash
(
  set -e
  umask 077
  archive=starlightbox-backup.tar.gz
  [ ! -e "$archive" ] || { echo "$archive is there already. Move it first" >&2; exit 1; }
  trap 'rm -f "$archive.part"' EXIT
  docker compose stop starlightbox
  docker compose run --rm --no-deps -T --entrypoint sh starlightbox -ec '
    file=$(find /data -type f -size +0c -print -quit)
    [ -n "$file" ] || { echo "No data to back up" >&2; exit 1; }
    tar -czf - -C /data .
  ' > "$archive.part"
  tar -tzf "$archive.part" >/dev/null
  mv "$archive.part" "$archive"
  docker compose up -d --no-deps starlightbox
)
```

Check that the block succeeded before continuing. The archive holds small versions of your photos, names, places and
the generated password. Keep it private. Keep `starlightbox.env` too, since it holds the passwords and API key.

## Restore Starlightbox

Use a trusted backup. Restore into a new volume so you can still go back to the old one. Run this block in Bash.
It prints the new volume name only after the restore succeeds.

```bash
(
  set -e
  archive=starlightbox-backup.tar.gz
  tar -tzf "$archive" >/dev/null
  volume=starlightbox-restored-$(date +%Y%m%d-%H%M%S)
  docker volume create "$volume" >/dev/null
  docker compose run --rm --no-deps -T -v "$volume:/data" --entrypoint sh starlightbox -ec '
    contents=$(ls -A /data)
    [ -z "$contents" ] || { echo "/data is not empty" >&2; exit 1; }
    tar -xzf - -C /data
    file=$(find /data -type f -size +0c -print -quit)
    [ -n "$file" ] || { echo "No data restored" >&2; exit 1; }
  ' < "$archive"
  echo "Restored volume: $volume"
)
```

After success, change the final `volumes` section in `docker-compose.override.yml`.
Replace `VOLUME_NAME` with the printed name. Marking it external also keeps this volume through `docker compose down -v`.

```yaml
volumes:
  starlightbox:
    external: true
    name: VOLUME_NAME
```

Run `docker compose up -d --no-deps --force-recreate starlightbox` after the database login is ready.
Check your choices in Sources. To go back, restore the previous volume settings and run the same command.

## Restore Immich

Immich's own restore instructions start with `docker compose down -v`. Because `docker-compose.override.yml` sits in the
same folder, `-v` deletes Starlightbox's default volume too, along with your choices in Sources, the generated password, and the
names and colours of your constellations. Make a [Backup](#backup) first and keep `starlightbox.env` before running
`docker compose down -v`.

Restore the backup of Immich as [Immich describes](https://docs.immich.app/administration/backup-and-restore). Starlightbox
does not get in the way: its database user is not named in Immich's backup. This was tested with Immich v3.3.4 and v4.0.1.

After Immich is running again, [restore Starlightbox](#restore-starlightbox) up to the volume settings.
Then recreate the database login and start the app:

```bash
docker compose run --rm --no-deps starlightbox-setup &&
docker compose up -d --no-deps --force-recreate starlightbox
```

An API key that you made after the backup is gone too. Make a new one and put it in `starlightbox.env`.

## Another password

Change `STARLIGHTBOX_PASSWORD` in `starlightbox.env` and run `docker compose up -d --no-deps starlightbox`. Everybody then
has to sign in again, on every device.

## Remove

Check which volume the app uses before removing it. Save its name for the last step.

```bash
docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$(docker compose ps -aq starlightbox)"
```

Remove the app and its database login. Setup releases the grants it recorded when no other installation needs them.
Earlier grants and grants from older installations without records can remain. So can grants that came back with a restored
backup of Immich. What remains gives nothing to the removed login, only to other members of `pg_stat_scan_tables`, such as
monitoring programs.

```bash
docker compose rm -sf starlightbox
docker compose run --rm --no-deps starlightbox-setup --undo
```

Check for “Removed the database user” or “There was no database user” followed by the login name.
Only then run `docker volume rm VOLUME_NAME` with the name you checked, if you want to delete that data.

Then delete `docker-compose.override.yml` and `starlightbox.env`. If the override file also had other services in it, take
out only ours. Take the lines that you added for this app out of `.env`. Delete the API key in Immich, under
**Account Settings**, **API Keys**. Delete the backup too, if you made one: it holds small photos. `docker image rm ghcr.io/isaakvervenne/starlightbox:0.1` frees the last disk space.

To take away only the access and keep the map for a while, delete the API key and run only the command with `--undo`. The map
stays, without new photos, large pictures and search.
