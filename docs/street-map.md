# Street map

Without any extra work, the arrangement “Map” shows coastlines and borders. You can add streets, water and place names for your
own region. This is optional, and needs a Linux computer with a 64-bit Intel or AMD processor, some patience and a few GB of disk.

## Make the map file

The map data comes from OpenStreetMap, through a daily file of the Protomaps project. A script in this repository cuts
your region out of it. This is the only step that uses the internet.

1. Get this repository:

   ```bash
   git clone https://github.com/IsaakVervenne/starlightbox
   cd starlightbox
   ```

2. Choose your region. `deploy/map/region.geojson` holds an example region outline. For another
   region, draw an outline on <https://geojson.io> and replace the file with it. Keep it to a country or less.

3. Run the script with a folder to work in:

   ```bash
   deploy/map/make-extract.sh ~/street-map
   ```

The script writes a `.pmtiles` file called `starlightbox-map-` with the date and `.pmtiles` (often a few gigabytes for a
country-sized extract).

## Give it to the app

Run this in the folder with Immich's `docker-compose.yml`, with the real name of your file:

```bash
chmod 644 ~/street-map/starlightbox-map-YYYYMMDD.pmtiles
docker compose exec starlightbox mkdir -p /data/map
docker compose cp ~/street-map/starlightbox-map-YYYYMMDD.pmtiles starlightbox:/data/map/starlightbox-map.pmtiles
docker compose restart starlightbox
```

The `chmod` makes the file readable for user 10001 inside the container when your host uses a strict umask.
`docker compose logs starlightbox` then has a line that begins with “map: on”. Zoom in on your region in “Map” to see the streets.
With “map: off (no file)”, the file is not in the right place or has another name. With “not a PMTiles v3 file”, it is damaged or
of another kind.

To take the street map away, delete the file and restart:

```bash
docker compose exec starlightbox rm /data/map/starlightbox-map.pmtiles
docker compose restart starlightbox
```

## Licence of the data

The map data is © OpenStreetMap contributors, under the
[Open Database License](https://opendatacommons.org/licenses/odbl/1-0/). The app shows that credit on the map, and you have to
leave it there. For your own use at home there is nothing else to do. If you give the map file to others, you have to give it
under the same licence. [DATA-LICENSE.md](../deploy/map/DATA-LICENSE.md) says more.
