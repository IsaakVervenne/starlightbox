# The files to put next to Immich

`docker-compose.override.yml` and `starlightbox.env.example` go into the folder with Immich's own `docker-compose.yml`. The second
one gets the name `starlightbox.env` there. Together they add one container and one volume, and a command that makes a database
user that can only read.

The documentation of the public project is the place for everything else: `docs/install.md` for the steps, `docs/maintenance.md`
for updates, restoring a backup and removing it, and `docs/troubleshooting.md`.

**Another program with a user in Immich's database**, for example for monitoring, can read the same tables when it is a member of
`pg_monitor` or `pg_stat_scan_tables`. `starlightbox-setup` names such users.
[ADR 0011](../../docs/decisions/0011-read-rights-that-survive-a-restore.md) says why it works this way.

## With an image you build yourself

From the root of the repository:

```bash
docker build -f deploy/Dockerfile --target one -t starlightbox .
```

Then put `STARLIGHTBOX_IMAGE=starlightbox` in Immich's `.env`, and add the line `pull_policy: never` under both lines with `image:`
in the override file. Without it `docker compose pull` stops at an image that no registry has, and Immich does not get its
update. For a new version, build the image again and run `docker compose up -d --no-deps starlightbox`.
