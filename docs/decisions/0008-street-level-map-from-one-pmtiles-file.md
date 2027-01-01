# 0008 — The street-level map: one PMTiles extract, served by the API, drawn by our own three.js code

Status: accepted
Date: 2026-12-20

## Context

*Map* draws Natural Earth coasts and borders. Zoomed in on a town it shows nothing under the photos: no streets, no
buildings, no water. People want that detail, offline, down to street level, for the region where most of their photos
are.

The rules that bound the choice:

- The browser only talks to the app's own origin: no tile server, no CDN, no remote fonts.
- *Map* is a three.js scene in an equirectangular world (`layouts/map.js`, `xOfLon`/`yOfLat`), not Web Mercator.
  Photos must sit exactly where they sit now, on the same projection.
- The API stays under 400 MB of memory; panning at street level stays close to today's frame rate.
- No new heavy dependency, and no container beyond the ones the app already has.

## Decision

1. **Data: one Protomaps basemap extract.** `deploy/map/make-extract.sh` cuts the example polygon in
   `deploy/map/region.geojson` out of a daily Protomaps world build (`https://build.protomaps.com/YYYYMMDD.pmtiles`)
   with go-pmtiles `extract`, zoom 0 to 15. It reads only HTTP byte ranges and produces a single file (typically a few
   gigabytes for a country-sized region). Zoom 15 is the first zoom with buildings in that schema; deeper views draw
   zoom 15 larger.
2. **Serving: the API reads the file itself.** A small PMTiles v3 reader in the standard library
   (`constellation_api/maptiles.py`) serves `/api/map` and `/api/map/{version}/{z}/{x}/{y}.mvt` behind the session
   cookie ([map-tiles.md](../specs/map-tiles.md)). Tiles leave as stored, gzip-encoded. The file is a read-only bind
   mount. No file means no map: `features.map: false`, and the client sends no tile request.
3. **Version in the URL.** The version is a hash of the file's header and size, so tiles carry a year-long `immutable`
   cache and a new file never mixes with old cached tiles.
4. **204 versus 404.** A tile inside the bounds that the file lacks answers 204 (cached, the client draws nothing).
   Anything outside the bounds or zooms, a wrong version or a bad address answers 404.
5. **Drawing: our own decoder and three.js.** `mvt.js` decodes Mapbox Vector Tiles (protobuf, about 230 lines). A
   Worker reprojects every vertex through `xOfLon`/`yOfLat`, the functions that place the photos, clips it to its tile,
   triangulates polygons with three.js's earcut and builds road quads. The main thread draws one mesh for fills and one
   for lines per tile, with a dark palette of our own. Colour math runs per vertex: SwiftShader, which headless Chrome
   and machines without a GPU use, spent about half a frame on per-pixel `pow()` and `discard`.
6. **Only from tile zoom 9, only inside the bounds.** At overview zoom and outside the region the client asks nothing
   and *Map* looks as before.
7. **Attribution.** "© OpenStreetMap contributors" (localized per UI language) in a corner of *Map* while tiles are
   drawn. The data are ODbL 1.0 ([deploy/map/DATA-LICENSE.md](../../deploy/map/DATA-LICENSE.md)).

## Alternatives rejected, and why

- **MapLibre GL JS (or Leaflet) on top of or under the scene.** It brings its own WebGL context, camera and Web
  Mercator projection. Photos would then sit in two worlds that must be kept in step every frame, and *Map*'s
  equirectangular world would have to change. It is also about 800 kB of code and wants glyph and sprite files
  served next to it.
- **Raster tiles (PNG).** Rendering them needs a style renderer at build time (another tool chain) and they are several
  times larger than vectors at the same zooms. They also blur under the equirectangular stretch and cannot use our
  palette.
- **A tile server container (martin, tileserver-gl, go-pmtiles `serve`).** One more container, port and login path
  for one file. The reader is about 340 lines of standard library, uses about 10 MB, and sits behind the existing
  login.
- **The PMTiles npm package in the browser with HTTP range requests.** It would fetch byte ranges of a multi-gigabyte
  static file. The file would have to sit under the web container with its own auth, and a cached range is not tied to a
  file version.
- **Our own extract from a Geofabrik `.osm.pbf` with planetiler.** It needs Java, about 10 GB of input and an hour of
  build for the same result. The Protomaps build is already that output, made daily.
- **A box instead of a polygon, or a lower maxzoom.** A bounding box includes extra sea or neighbouring areas that a
  polygon skips, and zoom 14 omits buildings while zoom 15 includes them.

## Consequences

- Updating the map is a manual step: make a new extract, copy it, restart the API. The version in the
  URL makes browsers fetch the new tiles.
- Map styling lives in `mapTileGeometry.js` (layer order, colours, road widths). A layer added to the Protomaps schema
  shows nothing until we map it.
- Labels are place names only (country to neighbourhood), drawn as sprites in the system sans-serif font. No
  street names, POIs or house numbers.
- The equirectangular world stretches north–south less than Web Mercator: at mid-latitudes (around 45°) buildings
  look roughly 1.4× wider than on an OpenStreetMap page. Photos and map share the projection, so they agree.
- Float32 positions in the photo buffer round a photo by at most 2 m at these coordinates; the map uses tile-local
  coordinates and is exact to a centimetre.
