#!/usr/bin/env python3
"""THIRD_PARTY.md: whose work is in this app, and under which licence.

    uv run python tools/third_party.py check            # compare the file with the lockfiles; what CI runs
    uv run python tools/third_party.py check --wheels   # also check bundled libraries in amd64 and arm64 wheels
    uv run python tools/third_party.py write            # write it again, after a dependency changed

`check` needs only the repository. `write` and `check --wheels` inspect the Linux amd64 and arm64 wheels named in
`uv.lock` (checked by SHA-256) and read licences from what is installed (`uv sync --all-packages` and `npm ci` in
web/). They stop at a licence or bundled library they do not know, or at a bundled library without its licence text.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import re
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

from packaging.markers import Marker

FILE = "THIRD_PARTY.md"
#: The two workspace members that run, and the name of what they are.
PARTS = {"constellation-api": "web server", "constellation-builder": "map builder"}
#: What the images run on: platform_machine -> OCI architecture name.
ARCH_NAMES = {"x86_64": "amd64", "aarch64": "arm64"}
MACHINES = tuple(ARCH_NAMES)
DEFAULT_CACHE = Path.home() / ".cache" / "starlightbox-wheels"

#: Licences whose metadata is missing or only says "BSD": read in the licence file of the package.
READ = {
    "certifi": "MPL-2.0",
    "h11": "MIT",
    "hdbscan": "BSD-3-Clause",
    "numba": "BSD-2-Clause",
    "pluggy": "MIT",
    "scipy": "BSD-3-Clause",
    "tqdm": "MPL-2.0 AND MIT",
    "umap-learn": "BSD-3-Clause",
}

#: Libraries that a Python package brings along as files: start of the file name -> project, licence, and a word that
#: is in the licence files of the package when the text of this one is there too. The licences are what the projects
#: themselves state.
BUNDLED = {
    "libXau": ("libXau", "MIT-open-group", "xau"),
    "libavif": ("libavif, with dav1d, libaom and libyuv", "BSD-2-Clause, BSD-3-Clause", "avif"),
    "libbrotli": ("Brotli", "MIT", "brotli"),
    "libcom_err.so.2": ("libcom_err of e2fsprogs", "MIT", "com_err"),
    "libcom_err.so.3": ("MIT Kerberos", "MIT", "kerberos"),
    "libcrypt.so": ("libcrypt", "LGPL-2.1-or-later", "libcrypt"),
    "libcrypto": ("OpenSSL", "Apache-2.0", "openssl"),
    "libfreetype": ("FreeType", "FTL OR GPL-2.0-or-later", "freetype"),
    "libgfortran": ("GCC runtime", "GPL-3.0-or-later WITH GCC-exception-3.1", "gcc runtime"),
    "libgomp": ("GCC runtime", "GPL-3.0-or-later WITH GCC-exception-3.1", "gcc runtime"),
    "libgssapi_krb5": ("MIT Kerberos", "MIT", "kerberos"),
    "libharfbuzz": ("HarfBuzz", "MIT-Modern-Variant", "harfbuzz"),
    "libjpeg": ("libjpeg-turbo", "IJG AND BSD-3-Clause", "jpeg"),
    "libk5crypto": ("MIT Kerberos", "MIT", "kerberos"),
    "libkeyutils": ("keyutils", "LGPL-2.0-or-later", "keyutils"),
    "libkrb5": ("MIT Kerberos", "MIT", "kerberos"),
    "liblber": ("OpenLDAP", "OLDAP-2.8", "openldap"),
    "liblcms2": ("Little CMS", "MIT", "lcms"),
    "libldap": ("OpenLDAP", "OLDAP-2.8", "openldap"),
    "liblzma": ("XZ Utils", "0BSD", "xz utils"),
    "libopenjp2": ("OpenJPEG", "BSD-2-Clause", "openjpeg"),
    "libpng": ("libpng", "libpng-2.0", "png"),
    "libpq": ("PostgreSQL", "PostgreSQL", "postgresql"),
    "libquadmath": ("libquadmath", "LGPL-2.1-or-later", "libquadmath"),
    "libsasl2": ("Cyrus SASL", "BSD-Attribution-HPND-disclaimer", "sasl"),
    "libscipy_openblas": ("OpenBLAS with LAPACK", "BSD-3-Clause, BSD-3-Clause-Open-MPI", "openblas"),
    "libsharpyuv": ("libwebp", "BSD-3-Clause", "webp"),
    "libssl": ("OpenSSL", "Apache-2.0", "openssl"),
    "libtiff": ("LibTIFF", "libtiff", "tiff"),
    "libwebp": ("libwebp", "BSD-3-Clause", "webp"),
    "libxcb": ("libxcb", "MIT", "xcb"),
    "libzstd": ("Zstandard", "BSD-3-Clause", "zstd"),
}


# A project name in a list of credits alone cannot establish that the terms are still there.
# Review changed texts in both architectures before updating these hashes of the sorted licence files.
LICENCE_HASHES = {
    "numpy": "e5ac87469c3ad3d16e786fe269288259c64c7149ee74c4f1a76dfa580dcef16d",
    "pillow": "dda12a98c1979cf3d94df1cff45d27a4cb3f04a60c76f76902ac54cac03ec0ce",
    "scikit-learn": "8752dfe82d4a768e76ee309b202e7b33906d1ea9004d68cc61564391cc6b1a96",
    "scipy": "17e7db9ffa4913121fa2df484633a362456a482da736c99db4711a98473770ea",
}


class Unknown(Exception):
    """Something somebody has to look up first, or a missing licence text."""


# --- the lockfiles ----------------------------------------------------------------------------------------------------


def _lock_packages(root: Path) -> tuple[dict[str, dict], set[str]]:
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    return {p["name"]: p for p in lock["package"]}, set(lock["manifest"]["members"])


def python_packages(root: Path) -> dict[str, tuple[str, set[str]]]:
    """Name -> version and the parts it runs in, from uv.lock: everything the two members need on Linux."""
    packages, members = _lock_packages(root)
    out: dict[str, tuple[str, set[str]]] = {}
    for member, part in PARTS.items():
        todo, seen = [(member, ())], set()
        while todo:
            name, extras = todo.pop()
            if (name, extras) in seen:
                continue
            seen.add((name, extras))
            package = packages[name]
            if name not in members:
                out.setdefault(name, (package["version"], set()))[1].add(part)
            wanted = list(package.get("dependencies", []))
            for extra in extras:
                wanted += package.get("optional-dependencies", {}).get(extra, [])
            todo += [(d["name"], tuple(d.get("extra", ()))) for d in wanted if _on_linux(d.get("marker"))]
    return dict(sorted(out.items()))


def _on_linux(marker: str | None) -> bool:
    linux = {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix", "python_version": "3.12"}
    linux |= {"python_full_version": "3.12.0", "implementation_name": "cpython"}
    linux |= {"platform_python_implementation": "CPython"}
    return marker is None or any(Marker(marker).evaluate(linux | {"platform_machine": m}) for m in MACHINES)


def web_packages(root: Path) -> dict[str, tuple[str, str]]:
    """Name -> version and licence, from package-lock.json: everything that is not only for building."""
    lock = json.loads((root / "web" / "package-lock.json").read_text(encoding="utf-8"))
    return {
        path.rpartition("node_modules/")[2]: (p["version"], p["license"])
        for path, p in lock["packages"].items()
        if path and not p.get("dev")
    }


def base_images(root: Path) -> list[tuple[str, str]]:
    """Name and digest of every image the Dockerfile takes from elsewhere."""
    text = (root / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    stages = set(re.findall(r"^FROM\s.*\sAS\s+(\S+)", text, re.M | re.I))
    images = re.findall(r"^FROM\s+(?:--\S+\s+)*(\S+)|\s--from=(\S+)", text, re.M | re.I)
    parts = [(first or second).partition("@") for first, second in images if (first or second) not in stages]
    return list(dict.fromkeys((name, digest or "no digest") for name, _, digest in parts))


# --- wheels for both amd64 and arm64 ----------------------------------------------------------------------------------


def wheel_for(package: dict, machine: str) -> dict | None:
    """The manylinux wheel of ``package`` for CPython 3.12 on ``machine``, or None when pure Python / sdist only."""
    for wheel in package.get("wheels", []):
        name = wheel["url"].rsplit("/", 1)[-1]
        if f"_{machine}.whl" not in name or "manylinux" not in name:
            continue
        # Match CPython 3.12 or a compatible abi3 wheel (cp38..cp312-abi3); skip PyPy and newer free-threaded builds.
        if "-cp312-cp312-" in name or re.search(r"-cp3(?:[6-9]|1[0-2])-abi3-", name):
            return wheel
    return None


def bundled_in_wheel(name: str, wheel_bytes: bytes) -> list[tuple[str, str, bool]]:
    """The libraries inside one wheel archive: project, licence, and whether the wheel includes its licence text."""
    with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as archive:
        entries = archive.namelist()
        texts = [
            entry
            for entry in entries
            if ".dist-info/" in entry and re.search(r"licen[cs]e|copying|notice", entry.rsplit("/", 1)[-1], re.I)
        ]
        contents = b"".join(archive.read(entry) for entry in sorted(texts))
        text = contents.decode("utf-8", errors="replace").lower()
        found = set()
        for entry in entries:
            if ".libs/" not in entry or entry.endswith("/"):
                continue
            filename = entry.rsplit("/", 1)[-1]
            # auditwheel puts a hash in the name: libpq-2d6290c1.so.5.18
            library = re.sub(r"(-[0-9a-f]{8})+(?=\.)", "", filename)
            known = [key for key in BUNDLED if library.startswith(key)]
            if not known:
                raise Unknown(f"{name} brings {library} along. Look up its licence and add it to BUNDLED")
            project, licence, word = BUNDLED[max(known, key=len)]
            found.add((project, licence, word in text))
        digest = hashlib.sha256(contents).hexdigest()
        if found and digest != LICENCE_HASHES.get(name):
            raise Unknown(
                f"{name}: missing or changed licence text ({digest}). Read it before you put that in LICENCE_HASHES"
            )
    return sorted(found, key=lambda row: row[0].lower())


def _download_wheel(url: str, expected_hash: str, cache: Path) -> bytes:
    if not expected_hash.startswith("sha256:"):
        raise Unknown(f"{url}: expected a sha256 hash in uv.lock")
    want = expected_hash.removeprefix("sha256:")
    cache.mkdir(parents=True, exist_ok=True)
    cached = cache / f"{want[:16]}-{url.rsplit('/', 1)[-1]}"
    if cached.is_file():
        data = cached.read_bytes()
        if hashlib.sha256(data).hexdigest() == want:
            return data
    request = urllib.request.Request(url, headers={"User-Agent": "starlightbox-third-party"})
    with urllib.request.urlopen(request, timeout=120) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != want:
        raise Unknown(f"{url}: SHA-256 does not match uv.lock")
    part = cached.with_suffix(".part")
    part.write_bytes(data)
    part.rename(cached)
    return data


def bundled_for_lock(root: Path, cache: Path) -> dict[str, list[tuple[str, str, tuple[str, ...], bool]]]:
    """Every bundled library across amd64 and arm64 wheels of the runtime packages in uv.lock."""
    packages, _ = _lock_packages(root)
    out: dict[str, list[tuple[str, str, tuple[str, ...], bool]]] = {}
    for name in python_packages(root):
        pkg = packages[name]
        by_lib: dict[tuple[str, str], dict[str, bool]] = {}
        for machine in MACHINES:
            wheel = wheel_for(pkg, machine)
            if wheel is None:
                # The arm64 image builds hdbscan from source. Pure Python wheels have no native dependencies.
                if (name, machine) == ("hdbscan", "aarch64") or any(
                    w["url"].endswith("-none-any.whl") for w in pkg.get("wheels", [])
                ):
                    continue
                raise Unknown(f"{name}: no wheel checked for {ARCH_NAMES[machine]}")
            data = _download_wheel(wheel["url"], wheel["hash"], cache)
            arch = ARCH_NAMES[machine]
            for project, licence, has_text in bundled_in_wheel(name, data):
                by_lib.setdefault((project, licence), {})[arch] = has_text
        out[name] = [
            (project, licence, tuple(sorted(arches)), all(arches.values()))
            for (project, licence), arches in sorted(by_lib.items(), key=lambda item: item[0][0].lower())
        ]
    return out


# --- what is installed ------------------------------------------------------------------------------------------------


def _licence(name: str) -> str:
    if name in READ:
        return READ[name]
    licence = importlib.metadata.metadata(name).get("License-Expression")
    if not licence:
        raise Unknown(f"{name}: its metadata has no licence. Read its licence file and add it to READ")
    return licence


# --- the file ---------------------------------------------------------------------------------------------------------


def _table(head: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    return "\n".join(f"| {' | '.join(row)} |" for row in [head, ("---",) * len(head), *rows])


def document(root: Path, cache: Path = DEFAULT_CACHE) -> str:
    python = python_packages(root)
    bundled = bundled_for_lock(root, cache)
    images = [(f"`{name}`", f"`{digest}`") for name, digest in base_images(root)]
    return f"""\
# Third-party software and data

Written by `tools/third_party.py` from the lockfiles, the Dockerfile, and the Linux amd64 and arm64 wheels. Do not edit
it by hand: run `uv run python tools/third_party.py write` after a dependency changed. A test compares it with the
lockfiles and refuses missing licence texts.

## Web app

These libraries are in the files a browser gets. The web build writes their licence texts to `licences.txt`.

{_table(("Package", "Version", "Licence"), [(n, v, lic) for n, (v, lic) in web_packages(root).items()])}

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

{
        _table(
            ("Package", "Version", "Licence", "Part"),
            [(n, v, _licence(n), ", ".join(sorted(p))) for n, (v, p) in python.items()],
        )
    }

## Libraries inside the Python packages

Some wheels bring compiled libraries along. Both amd64 (`x86_64`) and arm64 (`aarch64`) Linux wheels are checked; every
bundled library below has its licence text inside the wheel's `.dist-info` folder in `/app/.venv`.

{
        _table(
            ("Package", "Library", "Licence", "Architectures", "Text in the package"),
            [
                (n, p, lic, ", ".join(arches), "yes" if text else "**no**")
                for n, rows in bundled.items()
                for p, lic, arches, text in rows
            ],
        )
    }

`llvmlite`, `numba` and `numpy` also have code of others compiled in, which their own licence files name.

**Corresponding source for LGPL libraries.**
- `psycopg` (LGPL-3.0-only) is installed in pure Python; its source is in `/app/.venv` inside the image and on PyPI
  (`https://pypi.org/project/psycopg/`).
- `libquadmath` (LGPL-2.1-or-later, amd64 only, bundled by SciPy from GCC): source is at `https://gcc.gnu.org/`.
- `libpq5` and its Debian library dependencies (including `libkeyutils1` under LGPL-2.0-or-later and `libcrypt1` under
  LGPL-2.1-or-later) are installed from Debian's archive. Their licence texts live in
  `/usr/share/doc/<package>/copyright` inside the image, and matching Debian source packages are available from
  `https://snapshot.debian.org/package/`. In the image, run
  `dpkg-query -W -f='${{source:Package}} ${{source:Version}}\\n' libpq5 libkeyutils1 libcrypt1` to find the source
  package names and exact versions. The date in the base image can predate the installation of these packages.

## Container images

{_table(("Image", "Digest"), images)}

Only the Python image is in the result, with Debian's `libpq5` added for Postgres connections. It is Debian with Python
(PSF-2.0). The licence of each Debian package is in `/usr/share/doc/<package>/copyright` in the image. The other two
images only build.

## Tools for development

Tools for tests, checks and building (including `psycopg-binary`, used only when running tests on hosts without Debian's
`libpq5`) are in `uv.lock` and `web/package-lock.json`. They are not in the container images.
"""


def _rows(text: str, heading: str) -> list[list[str]]:
    """The cells of the first table under a heading."""
    section = text.partition(f"\n## {heading}\n")[2].partition("\n## ")[0]
    lines = [line for line in section.splitlines() if line.startswith("| ")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def differences(root: Path, text: str) -> list[str]:
    """What the file says that the lockfiles and the Dockerfile do not, and the other way round."""
    packages = python_packages(root)
    python = {(n, v, ", ".join(sorted(parts))) for n, (v, parts) in packages.items()}
    pairs = [
        ("Web app", {(n, v, lic) for n, (v, lic) in web_packages(root).items()}, (0, 1, 2)),
        ("Python packages", python, (0, 1, 3)),
        ("Container images", {(f"`{n}`", f"`{d}`") for n, d in base_images(root)}, (0, 1)),
    ]
    out = []
    for heading, wanted, columns in pairs:
        listed = {tuple(row[c] for c in columns) for row in _rows(text, heading)}
        out += [f"{heading}: {' '.join(row)} is missing" for row in sorted(wanted - listed)]
        out += [f"{heading}: {' '.join(row)} is not used any more" for row in sorted(listed - wanted)]

    bundled_rows = _rows(text, "Libraries inside the Python packages")
    if not bundled_rows:
        out.append("Libraries inside the Python packages: table is empty")
    seen_arches: set[str] = set()
    valid_arches = set(ARCH_NAMES.values())
    for row in bundled_rows:
        if len(row) != 5:
            out.append(f"Libraries inside the Python packages: expected 5 columns, got {len(row)}")
            continue
        pkg, lib, _lic, arches_cell, has_text = row
        if pkg not in packages:
            out.append(f"Libraries inside the Python packages: {pkg} is not in Python packages")
        arches = {a.strip() for a in arches_cell.split(",") if a.strip()}
        if not arches or not arches <= valid_arches:
            out.append(f"Libraries inside the Python packages: {pkg} ({lib}) has invalid architectures {arches_cell!r}")
        seen_arches |= arches
        if has_text != "yes":
            out.append(f"Libraries inside the Python packages: {pkg} ({lib}) has no licence text")
    if missing_arches := sorted(valid_arches - seen_arches):
        out.append(f"Libraries inside the Python packages: missing coverage for {', '.join(missing_arches)}")
    return out


def wheel_differences(root: Path, text: str, cache: Path = DEFAULT_CACHE) -> list[str]:
    """Compare the bundled libraries in the real amd64 and arm64 wheels of uv.lock with THIRD_PARTY.md."""
    bundled = bundled_for_lock(root, cache)
    wanted = {
        (n, p, lic, ", ".join(arches), "yes" if has_text else "**no**")
        for n, rows in bundled.items()
        for p, lic, arches, has_text in rows
    }
    listed = {tuple(row) for row in _rows(text, "Libraries inside the Python packages")}
    out = [f"Libraries (wheels): {' | '.join(row)} is missing" for row in sorted(wanted - listed)]
    out += [f"Libraries (wheels): {' | '.join(row)} is not in the wheels" for row in sorted(listed - wanted)]
    for n, rows in bundled.items():
        for p, _lic, arches, has_text in rows:
            if not has_text:
                out.append(f"Libraries (wheels): {n} ({p}) on {', '.join(arches)} has no licence text")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "write"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="the repository")
    parser.add_argument("--file", type=Path, help=f"default: {FILE} in the repository")
    parser.add_argument("--wheels", action="store_true", help="with check: also inspect amd64 and arm64 wheels")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="folder for downloaded wheels")
    args = parser.parse_args(argv)
    file = args.file or args.root / FILE
    if args.command == "write":
        try:
            text = document(args.root, args.cache)
            file.write_text(text, encoding="utf-8")
            problems = differences(args.root, text)
        except Unknown as what:
            print(f"third_party: {what}", file=sys.stderr)
            return 1
        for line in problems:
            print(line, file=sys.stderr)
        return 1 if problems else 0
    text = file.read_text(encoding="utf-8")
    found = differences(args.root, text)
    if args.wheels:
        try:
            found += wheel_differences(args.root, text, args.cache)
        except Unknown as what:
            print(f"third_party: {what}", file=sys.stderr)
            return 1
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
