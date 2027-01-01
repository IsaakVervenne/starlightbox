# The data of the street-level map

The extract that `make-extract.sh` makes holds OpenStreetMap data, © OpenStreetMap contributors, available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/) (ODbL). See
<https://www.openstreetmap.org/copyright>.

The tiles are cut from the [Protomaps basemap](https://github.com/protomaps/basemaps) daily build ("Basemap layers
derived from OpenStreetMap and Natural Earth", schema v4). Natural Earth is in the public domain (see
`web/src/lib/layouts/NATURAL_EARTH_LICENSE.md`); at the zooms *Map* draws (9 to 15) the layers come from
OpenStreetMap.

What this means here:

- **Attribution.** *Map* shows "© OpenStreetMap contributors" (localized per UI language) in a corner whenever map tiles are drawn, and
  `GET /api/map` returns the attribution text. Keep both when the map changes.
- **The extract is a derived database.** It is not in this repository and is not published: it is served only to the
  people who sign in to this app. Should it ever be shared outside the app, the ODbL asks to offer it under the ODbL
  too, with this notice.
- **Our styling** (colours, widths, which features show) is our own code under this repository's terms; the map images
  it draws are a "produced work" under the ODbL and carry the attribution above.
