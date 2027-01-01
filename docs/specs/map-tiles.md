# Map tiles: the street-level map of *Map* (v1)

[ADR 0008](../decisions/0008-street-level-map-from-one-pmtiles-file.md) says why it is made this way. Two routes of the
API, in the conventions of [api.md](api.md) (§1 conventions, §2 errors, §3 the session cookie). The web app uses them
only when `/api/current` says `features.map: true` (api.md §7.2).

## 1. The file

One [PMTiles v3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md) file of OpenStreetMap vector tiles
(Mapbox Vector Tile 2.1, gzip, Protomaps basemap layers v4), at `STARLIGHTBOX_MAP`. The standalone API defaults to
`/map/constellation-map.pmtiles`, mounted read-only. The single container uses `/data/map/starlightbox-map.pmtiles`
and still reads `/data/map/constellation-map.pmtiles` when the new file is absent.
`deploy/map/make-extract.sh` makes the file from the example polygon in
`deploy/map/region.geojson`, zoom 0 to 15 (typically a few gigabytes for a country-sized extract).

The API opens it once at start-up and reads the header, the root directory and up to 64 leaf directories into memory
(some MB). Without the file, or with one it cannot serve (another version, not vector tiles, unusable bounds or zooms,
a compression other than gzip or none, a symlink), the map is off, `features.map` is `false` and both routes answer
`404 not_found`. The log says why in one line without the path: `map: off (no file)`, `map: off (not a PMTiles v3
file)`. A new file needs a restart of the API.

The data are © OpenStreetMap contributors, under the Open Database License 1.0. *Map* shows "© OpenStreetMap
contributors" (localized per UI language) in a corner while tiles are drawn.

## 2. `GET /api/map`

- Auth: cookie. No query.
- `200`, `application/json`, `Cache-Control: no-store`:

```json
{
  "version": "c6deaa53656a",
  "tiles": "/api/map/c6deaa53656a/{z}/{x}/{y}.mvt",
  "bounds": [10.0, 20.0, 12.0, 22.0],
  "minzoom": 0,
  "maxzoom": 15,
  "attribution": "© OpenStreetMap contributors"
}
```

| Field | Meaning |
|---|---|
| `version` | 12 hex digits from the file's header and size: another file, another version, so the year-long cache of the tiles never mixes two files |
| `tiles` | the tile URL template; always a path on this origin |
| `bounds` | west, south, east, north in degrees: the box around the region. Outside it the client asks nothing |
| `minzoom`, `maxzoom` | the file's zooms. The client never asks a deeper zoom: it draws `maxzoom` larger |
| `attribution` | what the licence asks to show |

`404 not_found` when the map is off.

## 3. `GET /api/map/{version}/{z}/{x}/{y}.mvt`

- Auth: cookie. `z`, `x`, `y`: the XYZ tile address of Web Mercator (y down, as OpenStreetMap's tiles), plain digits.
- `200`, `application/vnd.mapbox-vector-tile`, `Content-Encoding: gzip`, `Cache-Control: private, max-age=31536000,
  immutable`: the tile as the file stores it. The browser inflates it.
- `204`, no body, the same cache header: inside the bounds and zooms, but the file holds no such tile (the region is a
  polygon, the bounds a box).
- `404 not_found`: another `version`, `z` outside the file's zooms, a tile whose box does not touch `bounds`, or an
  address that is not plain digits in range (`+1`, `-1`, `1_0`, `x ≥ 2^z`), or a name that does not end in `.mvt`.
- `500 internal` when the file turns out broken while reading; the log says what, without the path.

## 4. The client

`web/src/lib/scene/mapTiles.js`: fetches on the page's own origin with the session cookie; decodes, reprojects and
triangulates in Workers (`mapTile.worker.js`, `mapTileGeometry.js`, `mvt.js`). Every vertex goes tile units → Web
Mercator → longitude/latitude → *Map*'s `xOfLon`/`yOfLat` (`layouts/map.js`), the functions that place the photos.
Tiles are asked only above tile zoom 8.5 (fading in until 9), only those that touch the view and the bounds, at most 6
at a time and 48 per view, nearest the middle first.
