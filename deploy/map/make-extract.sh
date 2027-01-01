#!/usr/bin/env bash
# Make the streets under the photos of *Map* (ADR 0008): one PMTiles file with the OpenStreetMap vector tiles of
# the example polygon in region.geojson, zoom 0 to 15. For another part of the world, replace region.geojson.
#
#   ./make-extract.sh <work folder> [build date YYYYMMDD]
#
# It downloads the pinned pmtiles tool (checked by SHA-256) and reads only the region's byte ranges of Protomaps'
# daily world build (https://build.protomaps.com/<date>.pmtiles, about 140 GB, of which a country-sized extract
# fetches a few gigabytes). The result is <work folder>/starlightbox-map-<date>.pmtiles with a .sha256 next to it.
# The tiles are © OpenStreetMap contributors, ODbL 1.0; the app shows that attribution on *Map*.
set -euo pipefail
die() { echo "make-extract: $1" >&2; exit 2; }

[ $# -ge 1 ] && [ $# -le 2 ] || die "usage: make-extract.sh <work folder> [build date YYYYMMDD]"
work=$1
date=${2:-$(date -u -d yesterday +%Y%m%d)}
[[ $date =~ ^[0-9]{8}$ ]] || die "the build date must be YYYYMMDD"
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$work/bin"
cd "$work"

# go-pmtiles v1.31.2: the version this was made and checked with. A newer one is a reviewed change.
tool_version=1.31.2
tool_sha=3ed7dbf4ec2e6dfe5e25b6f70d1ffc932729f93c86db353bf514dd71010a312f
if [ ! -x bin/pmtiles ] || ! bin/pmtiles version | grep -q "pmtiles $tool_version,"; then
  curl -fsSL -o pmtiles.tgz \
    "https://github.com/protomaps/go-pmtiles/releases/download/v$tool_version/go-pmtiles_${tool_version}_Linux_x86_64.tar.gz"
  echo "$tool_sha  pmtiles.tgz" | sha256sum -c --quiet - || die "the pmtiles download does not match its SHA-256"
  tar -xzf pmtiles.tgz -C bin pmtiles
  rm pmtiles.tgz
fi

out="starlightbox-map-$date.pmtiles"
[ ! -e "$out" ] || die "$work/$out is already there; move it away first"
bin/pmtiles extract "https://build.protomaps.com/$date.pmtiles" "$out.part" \
  --region="$here/region.geojson" --maxzoom=15 --download-threads=4
bin/pmtiles verify "$out.part"
mv "$out.part" "$out"
sha256sum "$out" > "$out.sha256"
bin/pmtiles show "$out" | head -n 12
ls -l "$out"
