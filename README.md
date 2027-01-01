# Starlightbox

Your Immich library as a star map: every photo is a star, and similar photos sit together in constellations with a name.

[![The whole star map; then the view zooms in on one constellation, the stars turn into photos, and one photo opens.](docs/pictures/loop.webp)](https://isaakvervenne.github.io/starlightbox/)

**[Try the demo](https://isaakvervenne.github.io/starlightbox/)** (public-domain photos, nothing to install) ·
**[Installation](docs/install.md)** · **[Documentation](docs/README.md)**

Zoom in, and the stars turn into photos. Click one to see it large, to play a video or to open it in Immich. The same photos
can also stand in groups, on a calendar or on a world map, and you can search them in plain words.

## What it can access

Starlightbox only reads. It changes no photo and nothing else in your library.

**It reads Immich's database directly.** The numbers behind Immich's smart search say which photos look alike, and Immich
does not give them in any other way. Immich advises against programs that read its database. The reason is that an Immich
update can change the database at any time. When that happens, you keep the map you have, and the page says what is wrong. New
photos can stay away until there is a new version of Starlightbox.

Before setup, have a backup of Immich that you can restore. The setup command makes a database user for the app.
It grants read access to up to ten tables through a shared Postgres role, `pg_stat_scan_tables`. Monitoring programs
with `pg_monitor` can read them too. Setup stops if another login would gain access. See
[the database step](docs/install.md#3-make-the-database-user) for the checks and limits.

For the photos themselves the app uses an API key that you make in Immich, with three rights to read. It asks
nothing of the internet and collects no usage statistics. [Privacy and security](docs/privacy.md) has the details.

## What you need

| | |
|---|---|
| Immich | v3.3.4 to v4.0, installed with Docker Compose, with Smart Search on. The whole installation was tested with v4.0.1, and the separate parts also with v3.3.4 and v3.4.3 |
| Free memory | 2 GiB for up to 10,000 photos, 3 GiB for up to 20,000, 4 GiB for up to 75,000, and 1 GiB more for each further 25,000 photos. This is next to what Immich uses, and only while it makes a map |
| Processor | 64-bit Intel or AMD. No graphics card. Nobody has tried a real ARM computer yet, such as a Raspberry Pi |
| Disk | About 1 GB for the program, and up to about 3 GB of data for 50,000 photos (an estimate) |
| Browser | A recent one, on a computer |

## Known limits

- It shows the photos of one Immich account.
- With fewer than 200 photos there are no constellations. The other arrangements work.
- The names of the constellations are guesses. Some are wrong.
- There is no layout for phones yet.
- This is version 0.1, made by one person in their spare time.

## Installation

You put two files next to Immich's own `docker-compose.yml`, fill in three values and run one command that makes the
database user. Then you start the app and open the page. [Installation](docs/install.md) takes you through it step by step.

To remove everything again, see [Remove](docs/maintenance.md#remove).

## AI usage

AI agents wrote most of the code, the tests and these texts. No person has read all of the code.
[AI-DECLARATION.md](AI-DECLARATION.md) says which parts, and how they were checked.

## Licence

[AGPL-3.0-only](LICENSE). Software and data of others keep their own licences: [THIRD_PARTY.md](THIRD_PARTY.md). The photos in
the pictures and the demo are in the public domain.

Starlightbox is not affiliated with Immich or FUTO.
