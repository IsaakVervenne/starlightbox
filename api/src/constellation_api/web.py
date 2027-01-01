"""The web build as the API serves it (docs/specs/api.md §6).

The files are listed once at start-up, so a request can only name a file that was there: no path from a request ever
reaches the file system.
"""

from __future__ import annotations

import hashlib
import mimetypes
from dataclasses import dataclass
from pathlib import Path

from constellation_api.config import ConfigError

INDEX = "index.html"
ASSETS = "assets"

# Python's own table, not the host's /etc/mime.types: with `nosniff` a wrong type for a script breaks the page.
_TYPES = mimetypes.MimeTypes()


@dataclass(frozen=True)
class WebFile:
    path: Path
    media_type: str
    etag: str  # from the contents: two builds can have files of the same size and time


def list_build(dist: Path) -> dict[str, WebFile]:
    """URL path -> file, for the files at the root of the build and in ``assets/``."""
    if not (dist / INDEX).is_file():
        raise ConfigError("STARLIGHTBOX_WEB is not a web build: it has no index.html")
    files = {f"/{p.name}": p for p in dist.iterdir() if p.is_file()}
    if (dist / ASSETS).is_dir():
        files |= {f"/{ASSETS}/{p.name}": p for p in (dist / ASSETS).iterdir() if p.is_file()}
    return {
        url: WebFile(
            path,
            _TYPES.guess_type(path.name)[0] or "application/octet-stream",
            f'"{hashlib.sha256(path.read_bytes()).hexdigest()[:32]}"',
        )
        for url, path in files.items()
    }
