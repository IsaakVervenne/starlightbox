# Other set-ups

[Installation](install.md) gives you a page that only opens on the computer where Immich runs. This page is about everything
else. The settings here go in one of two files, both in the folder of Immich:

- `.env`, Immich's own file: `STARLIGHTBOX_ADDRESS`, `IMMICH_PUBLIC_URL` and `STARLIGHTBOX_IMAGE`.
- `starlightbox.env`: all others.

After a change in either file, run `docker compose up -d --no-deps starlightbox`. `--no-deps` restarts only Starlightbox
and leaves Immich's containers untouched.

Older settings with the `CONSTELLATION_` prefix still work. A nonempty `STARLIGHTBOX_` value takes precedence.
At startup the app logs the old setting names it uses. It leaves out their values.

## Other devices in your home network

Add this line to `.env`, with the address of the computer that Immich runs on:

```bash
STARLIGHTBOX_ADDRESS=192.0.2.10
```

`192.0.2.10` is only an example. On Linux `hostname -I` shows the real one, usually as the first of the list. Use the address
itself. `0.0.0.0` does not work well, because the links to Immich use this address too. For an IPv6 address, put square
brackets around it, such as `STARLIGHTBOX_ADDRESS=[2001:db8::1]`.

After `docker compose up -d --no-deps starlightbox` the page is at that address with `:2290` behind it, and no longer at `127.0.0.1`. Let
your router always give the computer the same address. With another one the app does not start until you change this line.

Without HTTPS the password and your photos cross your network unencrypted, and the sign-in page says so. For a home
network with only people you trust that can be acceptable. Otherwise use one of the next two.

## VPN

With a VPN such as WireGuard or Tailscale, use the address that the computer has inside the VPN:

```bash
STARLIGHTBOX_ADDRESS=198.51.100.7
```

Then only devices in the VPN can open the page. The VPN encrypts the connection. The page cannot know that, so it still says
“Your connection is not encrypted”.

The VPN has to be up before Docker starts the container. If the page is away after a restart of the computer, run
`docker compose up -d --no-deps starlightbox`.

## HTTPS

Starlightbox has no HTTPS of its own. It works behind the proxy that you may already have for Immich. Give it a name of its
own, such as `stars.example.com`. A path behind the name of Immich does not work.

The app needs no setting for the proxy. Take `STARLIGHTBOX_ADDRESS` out of `.env` if you put it there: the examples for Caddy and nginx
use `127.0.0.1`, and without that line nobody can go around HTTPS. Add the address of Immich to `.env`, so that “Open in Immich” goes to the right place:

```bash
IMMICH_PUBLIC_URL=https://photos.example.com
```

HTTPS does not make it wise to open the page to the whole internet: see [Privacy and security](privacy.md#where-it-is-safe-to-run).

### Caddy

For a Caddy that runs on the same computer, outside Docker:

```text
stars.example.com {
	reverse_proxy 127.0.0.1:2290
}
```

### nginx

For an nginx on the same computer, outside Docker. The lines for the certificate are the same as for your other sites.

```nginx
server {
    listen 443 ssl;
    server_name stars.example.com;
    ssl_certificate     /etc/letsencrypt/live/stars.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/stars.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:2290;
        proxy_set_header Host $http_host;
    }
}
```

### Traefik

For a Traefik in Docker. This example assumes that its network is called `proxy`, its HTTPS entry point `websecure` and its
certificate resolver `letsencrypt`. Change them to your own names. In `docker-compose.override.yml`, add this to the service
`starlightbox`:

```yaml
    networks: [default, proxy]
    labels:
      - traefik.enable=true
      - traefik.docker.network=proxy
      - traefik.http.routers.starlightbox.rule=Host(`stars.example.com`)
      - traefik.http.routers.starlightbox.entrypoints=websecure
      - traefik.http.routers.starlightbox.tls.certresolver=letsencrypt
      - traefik.http.services.starlightbox.loadbalancer.server.port=2290
```

And this at the end of the file:

```yaml
networks:
  proxy:
    external: true
```

### A proxy in Docker

A Caddy or nginx in a container cannot reach `127.0.0.1` of the computer. Put `starlightbox` in the network of the proxy, as
in the example for Traefik, and use `starlightbox:2290` as the address.

### What was tested

Signing in was tested behind Caddy 2, nginx 1.29 and Traefik 3.8, all in Docker, with a tool that sends what a browser sends. The
Traefik there had a certificate of its own, so the line with `certresolver` was not tested.

Behind a proxy, all visitors share one counter for wrong passwords. After a few wrong ones, a new visitor has to wait too, up
to a minute. A browser that signed in before does not.

## Several Immich accounts

One installation shows one account: the one that made the API key. Photos of other accounts and of partners do not appear.
To show another account, make a key while you are signed in as that account, put it in `starlightbox.env` and run
`docker compose up -d --no-deps starlightbox`.

Is `STARLIGHTBOX_OWNER_ID` in that file? Then change it to the id of the new account first. That setting goes before the key:
with the old id in it, the page keeps showing the old account. You can also remove the line, but only when the new key has
`user.read`. Without that right and with photos of several accounts, the app cannot tell whose photos to show, and makes no new map.

What happens then:

- **At once:** the page shows nothing of the old account any more, also while Immich does not answer yet. Everybody is signed out.
- **Once the photos of the new account are read:** the app deletes the old map, its small photos and its larger pictures, and
  makes a new map.
- **Your choices in Sources** start empty. The old ones wait in the folder `sources/other-accounts` in the volume, and the new
  account does not get to see them. When you go back to the first account, its choices come back by themselves.
- **To delete the old choices,** which hold folder names and ids of the old account, run
  `docker compose exec -w /data/sources starlightbox rm -r other-accounts`. If you go back to that account later, photos
  that you left out appear again until you choose again.
- **What stays:** the password, and names that you gave to constellations by hand in `config/overrides.toml`. They do not come
  back on the new map.

Change the password too when somebody who knows it may not see the photos of the new account: signing in again works with the
same password. [Privacy](privacy.md#who-can-see-your-photos) says what a browser can still have.

If the new account has no photos, there is nothing to make a map of. The old map stays on the disk then, and is not shown.

A key without `user.read` cannot say whose it is. When one account has photos, the app then checks that the key can see some of
them, and shows nothing when it cannot. It cannot tell you from a partner who shares a whole timeline with you, so give the
key `user.read` when you can. When several accounts have photos, the app needs the id of the account in
`STARLIGHTBOX_OWNER_ID`. An administrator finds it in Immich under **Administration**, **Users**: click the account, and the id
is the last part of the address of that page.

Everybody who has the password of Starlightbox sees all photos of the chosen account on the map, also those that are not
shared in Immich.

## NAS

**Synology.** Nobody has tried it. What it needs: Docker Compose that reads two files, or one project file in which you paste our
two services and the volume below Immich's own. A model with an ARM processor is not tested either.

**Unraid.** Nobody has tried it. It needs an Immich that was installed as a Compose project. With separate containers from the
app store, the names `database` and `immich-server` do not exist, and our file does not fit without changes.

Did you try it? Please [say so](troubleshooting.md#asking-for-help), with the model and version you have.

## Another database address

The app takes the address of the database from Immich's `.env`: `DB_HOSTNAME`, `DB_PORT` and `DB_DATABASE_NAME`. When these are
not there, it uses what Immich's own compose file has.

A database that Immich shares with other programs was not tested. Read [Who else can read the tables](privacy.md#who-else-can-read-the-tables)
before you try it.

## All settings

None of these is needed for a normal installation.

| Setting in `starlightbox.env` | What it does |
|---|---|
| `STARLIGHTBOX_BUILD_EVERY` | Minutes between two looks for new photos. 15 without this line |
| `STARLIGHTBOX_THREADS` | How many processor cores the making of a map may use, 1 to 16. Without this line it takes all it may use, up to 16 |
| `STARLIGHTBOX_MIN_MEM_MIB` | How much memory must be free before it makes a map, in MiB. Without this line it depends on the number of photos |
| `STARLIGHTBOX_OWNER_ID` | The id of the Immich account to show |
| `STARLIGHTBOX_USER` | A user name for the sign-in page. Without this line it asks only for the password |
| `STARLIGHTBOX_PASSWORD_FILE` | A file with the password, for example a Docker secret, instead of `STARLIGHTBOX_PASSWORD` |
| `STARLIGHTBOX_HTTPS_URL` | The HTTPS address of the app. The sign-in page on plain HTTP then points to it |
| `STARLIGHTBOX_TRUSTED_PROXIES` | The exact IP addresses of your proxy, with commas between them. Wrong passwords then count per visitor |
| `STARLIGHTBOX_THUMB_CACHE_BYTES` | How much disk the larger pictures may use, in bytes. 2 GiB without this line |
| `STARLIGHTBOX_ML_URL` | Address of Immich's machine learning container for direct text search. Works only with `ViT-L-16-SigLIP2-384__webli`; leave it unset to use Immich's own search with any model |
| `STARLIGHTBOX_PAUSE_FILE` | A file that pauses builds and search while another job uses the server ([lock-helper.md](specs/lock-helper.md)) |

| Setting in `.env` | What it does |
|---|---|
| `STARLIGHTBOX_ADDRESS` | The address at which the page opens. `127.0.0.1` without this line |
| `IMMICH_PUBLIC_URL` | The address of Immich for “Open in Immich” |
| `STARLIGHTBOX_IMAGE` | Another image or version of the app |
