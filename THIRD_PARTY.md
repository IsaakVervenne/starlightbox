# Third-party software and data

Written by `tools/third_party.py` from the lockfiles, the Dockerfile, and the Linux amd64 and arm64 wheels. Do not edit
it by hand: run `uv run python tools/third_party.py write` after a dependency changed. A test compares it with the
lockfiles and refuses missing licence texts.

## Web app

These libraries are in the files a browser gets. The web build writes their licence texts to `licences.txt`.

| Package | Version | Licence |
| --- | --- | --- |
| js-tokens | 4.0.0 | MIT |
| loose-envify | 1.4.0 | MIT |
| react | 18.3.1 | MIT |
| react-dom | 18.3.1 | MIT |
| scheduler | 0.23.2 | MIT |
| three | 0.187.0 | MIT |

Three more parts come along in another way:

- **earcut** 3.0.2 (ISC, Mapbox): three.js has a copy of it.
- **ThumbHash** 0.1.1 (MIT, Evan Wallace): the decoder is copied into `web/src/lib/thumbhash.js`, with its licence.
- **Vite** (MIT): two small helpers for loading modules.

## Map data

- **Natural Earth** is in the public domain. The coastlines, borders, rivers and lakes in `web/src/lib/layouts/` are
  made from it. Its terms are in `web/src/lib/layouts/NATURAL_EARTH_LICENSE.md`.
- **OpenStreetMap**, © OpenStreetMap contributors, under the Open Database License 1.0. Street-level tiles are optional
  and not in this repository. `deploy/map/make-extract.sh` cuts them from the daily build of **Protomaps** for your own
  use, and the app then shows the credit. `deploy/map/DATA-LICENSE.md` says what the licence asks.

## Python packages

They are in the container images, each with its licence text, in `/app/.venv`.

| Package | Version | Licence | Part |
| --- | --- | --- | --- |
| annotated-doc | 0.0.7 | MIT | web server |
| annotated-types | 0.8.0 | MIT | web server |
| anyio | 4.16.0 | MIT | web server |
| argon2-cffi | 25.1.0 | MIT | web server |
| argon2-cffi-bindings | 26.2.0 | MIT | web server |
| certifi | 2026.11.20 | MPL-2.0 | web server |
| cffi | 2.1.1 | MIT-0 | web server |
| click | 8.5.1 | BSD-3-Clause | web server |
| cloudpickle | 3.1.3 | BSD-3-Clause | map builder |
| fastapi | 0.168.0 | MIT | web server |
| h11 | 0.16.0 | MIT | web server |
| hdbscan | 0.8.44 | BSD-3-Clause | map builder |
| httpcore | 1.0.9 | BSD-3-Clause | web server |
| httpx | 0.29.0 | BSD-3-Clause | web server |
| idna | 3.22 | BSD-3-Clause | web server |
| joblib | 1.6.0 | BSD-3-Clause | map builder |
| llvmlite | 0.50.0 | BSD-2-Clause AND Apache-2.0 WITH LLVM-exception | map builder |
| narwhals | 2.31.0 | MIT | map builder |
| numba | 0.68.1 | BSD-2-Clause | map builder |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | map builder |
| opentelemetry-api | 1.46.2 | Apache-2.0 | web server |
| pillow | 13.0.0 | MIT-CMU | map builder |
| psycopg | 3.3.10 | LGPL-3.0-only | map builder, web server |
| pycparser | 3.12 | BSD-3-Clause | web server |
| pydantic | 2.14.4 | MIT | web server |
| pydantic-core | 2.50.5 | MIT | web server |
| pynndescent | 0.8.0 | BSD-2-Clause | map builder |
| scikit-learn | 1.9.1 | BSD-3-Clause | map builder |
| scipy | 1.18.1 | BSD-3-Clause | map builder |
| starlette | 1.10.0 | BSD-3-Clause | web server |
| threadpoolctl | 3.8.0 | BSD-3-Clause | map builder |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | map builder |
| typing-extensions | 4.16.0 | PSF-2.0 | map builder, web server |
| typing-inspection | 0.4.5 | MIT | web server |
| umap-learn | 0.6.0 | BSD-3-Clause | map builder |
| uvicorn | 0.56.0 | BSD-3-Clause | web server |

## Libraries inside the Python packages

Some wheels bring compiled libraries along. Both amd64 (`x86_64`) and arm64 (`aarch64`) Linux wheels are checked; every
bundled library below has its licence text inside the wheel's `.dist-info` folder in `/app/.venv`.

| Package | Library | Licence | Architectures | Text in the package |
| --- | --- | --- | --- | --- |
| numpy | OpenBLAS with LAPACK | BSD-3-Clause, BSD-3-Clause-Open-MPI | amd64, arm64 | yes |
| pillow | Brotli | MIT | amd64, arm64 | yes |
| pillow | FreeType | FTL OR GPL-2.0-or-later | amd64, arm64 | yes |
| pillow | HarfBuzz | MIT-Modern-Variant | amd64, arm64 | yes |
| pillow | libavif, with dav1d, libaom and libyuv | BSD-2-Clause, BSD-3-Clause | amd64, arm64 | yes |
| pillow | libjpeg-turbo | IJG AND BSD-3-Clause | amd64, arm64 | yes |
| pillow | libpng | libpng-2.0 | amd64, arm64 | yes |
| pillow | LibTIFF | libtiff | amd64, arm64 | yes |
| pillow | libwebp | BSD-3-Clause | amd64, arm64 | yes |
| pillow | libXau | MIT-open-group | amd64, arm64 | yes |
| pillow | libxcb | MIT | amd64, arm64 | yes |
| pillow | Little CMS | MIT | amd64, arm64 | yes |
| pillow | OpenJPEG | BSD-2-Clause | amd64, arm64 | yes |
| pillow | XZ Utils | 0BSD | amd64, arm64 | yes |
| pillow | Zstandard | BSD-3-Clause | amd64, arm64 | yes |
| scikit-learn | GCC runtime | GPL-3.0-or-later WITH GCC-exception-3.1 | amd64, arm64 | yes |
| scipy | GCC runtime | GPL-3.0-or-later WITH GCC-exception-3.1 | amd64, arm64 | yes |
| scipy | libquadmath | LGPL-2.1-or-later | amd64 | yes |
| scipy | OpenBLAS with LAPACK | BSD-3-Clause, BSD-3-Clause-Open-MPI | amd64, arm64 | yes |

`llvmlite`, `numba` and `numpy` also have code of others compiled in, which their own licence files name.

**Corresponding source for LGPL libraries.**
- `psycopg` (LGPL-3.0-only) is installed in pure Python; its source is in `/app/.venv` inside the image and on PyPI
  (`https://pypi.org/project/psycopg/`).
- `libquadmath` (LGPL-2.1-or-later, amd64 only, bundled by SciPy from GCC): source is at `https://gcc.gnu.org/`.
- `libpq5` and its Debian library dependencies (including `libkeyutils1` under LGPL-2.0-or-later and `libcrypt1` under
  LGPL-2.1-or-later) are installed from Debian's archive. Their licence texts live in
  `/usr/share/doc/<package>/copyright` inside the image, and matching Debian source packages are available from
  `https://snapshot.debian.org/package/`. In the image, run
  `dpkg-query -W -f='${source:Package} ${source:Version}\n' libpq5 libkeyutils1 libcrypt1` to find the source
  package names and exact versions. The date in the base image can predate the installation of these packages.

## Container images

| Image | Digest |
| --- | --- |
| `node:22-slim` | `sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e` |
| `python:3.12-slim` | `sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14` |
| `ghcr.io/astral-sh/uv:0.9` | `sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4` |

Only the Python image is in the result, with Debian's `libpq5` added for Postgres connections. It is Debian with Python
(PSF-2.0). The licence of each Debian package is in `/usr/share/doc/<package>/copyright` in the image. The other two
images only build.

## Tools for development

Tools for tests, checks and building (including `psycopg-binary`, used only when running tests on hosts without Debian's
`libpq5`) are in `uv.lock` and `web/package-lock.json`. They are not in the container images.
