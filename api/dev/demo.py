"""The real API on the synthetic fixture snapshot, with a fake Immich: for screenshots and a look by hand.

    uv run python api/dev/demo.py --port 2290 --immich-port 2291 [--web web/dist] [--work <folder>]
        [--status '{"result": "failed", "why": "setup", "failures": 1}'] [--setup-command]

It prepares a data folder (the fixture's version, its cells under their real names), starts a fake Immich that serves
drawn pictures and one drawn video (the web dev server's), and runs ``constellation-api serve`` with a demo login
(``demo`` / ``demo-password``). It listens on 127.0.0.1 only and holds nothing real. The labels in the pictures
say which size was asked for. ``--status`` is what the builder's note says of its last run (api.md §17).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from argon2 import PasswordHasher
from constellation_api import cli
from constellation_core.immich import STATUS_FILE, STATUS_FORMAT
from constellation_core.snapshot import check_snapshot, read_file, read_sections, uuid_text
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures" / "snapshot-2000"
IMMICH_KEY = "demo-key"
SIDES = {"thumbnail": 250, "preview": 1440}
VIDEO = ROOT / "web" / "dev" / "video.webm"
_VIDEO = re.compile(r"/api/assets/[0-9a-f-]{36}/video/playback")
_RANGE = re.compile(r"bytes=(\d+)-(\d*)")
_THUMB = re.compile(r"/api/assets/([0-9a-f-]{36})/thumbnail\?size=(thumbnail|preview)")


def prepare(work: Path) -> Path:
    data = work / "data"
    shutil.rmtree(data, ignore_errors=True)
    (data / "cells").mkdir(parents=True)
    version = str((FIXTURE / "current").readlink())
    shutil.copytree(FIXTURE / version, data / "snapshots" / version)
    (data / "snapshots" / "current").symlink_to(version)
    folder = FIXTURE / version
    manifest = check_snapshot(folder)
    files = manifest["files"]
    ids = read_sections(read_file(folder, manifest, "ids.bin"), files["ids.bin"])["ids"]
    thumb_versions = read_sections(read_file(folder, manifest, "points.bin"), files["points.bin"])["thumbVersion"]
    for i, v in enumerate(thumb_versions):
        uuid = uuid_text(ids[16 * i : 16 * i + 16])
        cell = FIXTURE / "cell-cache" / f"{uuid}.webp"
        if v and cell.exists():
            shutil.copy(cell, data / "cells" / f"{uuid}-{v:08x}.webp")
    return data


class FakeImmich(BaseHTTPRequestHandler):
    """Answers the three requests the API may send and refuses everything else, so a write would show at once."""

    def do_GET(self) -> None:
        if self.path == "/api/server/version" and "x-api-key" not in self.headers:
            body = b'{"major": 4, "minor": 0, "patch": 1}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if _VIDEO.fullmatch(self.path) and self.headers.get("x-api-key") == IMMICH_KEY:
            self.video()
            return
        match = _THUMB.fullmatch(self.path)
        if not match or self.headers.get("x-api-key") != IMMICH_KEY:
            self.send_error(403)
            return
        uuid, size = match.groups()
        cells = sorted((FIXTURE / "cell-cache").iterdir())
        own = FIXTURE / "cell-cache" / f"{uuid}.webp"
        with Image.open(own if own.exists() else cells[int(uuid[:8], 16) % len(cells)]) as cell:
            scale = SIDES[size] / max(cell.size)
            image = cell.convert("RGB").resize([round(x * scale) for x in cell.size])
        ImageDraw.Draw(image).text((image.width * 0.06, image.height * 0.06), size, "white", font_size=image.width // 8)
        out = io.BytesIO()
        image.save(out, "WEBP", quality=80)
        self.send_response(200)
        self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(out.tell()))
        self.end_headers()
        self.wfile.write(out.getvalue())

    def video(self) -> None:
        data = VIDEO.read_bytes()
        size, start, end = len(data), 0, len(data) - 1
        if part := _RANGE.fullmatch(self.headers.get("range", "")):
            start, end = int(part[1]), min(int(part[2] or end), end)
        good = start <= end
        self.send_response((206 if part else 200) if good else 416)
        if part:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}" if good else f"bytes */{size}")
        self.send_header("Content-Type", "video/webm")
        self.send_header("Content-Length", str(end - start + 1 if good else 0))
        self.end_headers()
        if good:
            self.wfile.write(data[start : end + 1])

    def log_message(self, *_: object) -> None:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=2290)
    parser.add_argument("--immich-port", type=int, default=2291)
    parser.add_argument("--web", type=Path, default=ROOT / "web" / "dist")
    parser.add_argument("--work", type=Path, default=ROOT / ".cache" / "api-demo")
    parser.add_argument("--status", type=json.loads, help="JSON fields of the builder's status.json")
    parser.add_argument("--setup-command", action="store_true", help="as in the one container of deploy/immich")
    args = parser.parse_args()
    work = args.work.resolve()
    data = prepare(work)
    if args.status is not None:
        note = {"format": STATUS_FORMAT, "ended": "2026-12-27T05:15:00Z", "result": "unchanged", **args.status}
        (data / "snapshots" / STATUS_FILE).write_text(json.dumps(note))
    immich = ThreadingHTTPServer(("127.0.0.1", args.immich_port), FakeImmich)
    threading.Thread(target=immich.serve_forever, daemon=True).start()
    # Keep inherited database and service settings out so the demo never talks to a real library.
    for name in [k for k in os.environ if k.startswith(("PG", "STARLIGHTBOX_", "CONSTELLATION_"))]:
        os.environ.pop(name, None)
    os.environ |= {
        "STARLIGHTBOX_USER": "demo",
        "STARLIGHTBOX_PASSWORD_HASH": PasswordHasher().hash("demo-password"),
        "STARLIGHTBOX_SESSION_SECRET": os.urandom(32).hex(),
        "STARLIGHTBOX_IMMICH_URL": f"http://127.0.0.1:{args.immich_port}",
        "STARLIGHTBOX_IMMICH_API_KEY": IMMICH_KEY,
        "IMMICH_PUBLIC_URL": "http://immich.invalid",
        "STARLIGHTBOX_DATA": str(data),
        "STARLIGHTBOX_THUMB_CACHE": str(work / "thumbs"),
        "STARLIGHTBOX_WEB": str(args.web.resolve()),
        "STARLIGHTBOX_HOST": "127.0.0.1",
        "STARLIGHTBOX_PORT": str(args.port),
        "STARLIGHTBOX_SETUP_COMMAND": "yes" if args.setup_command else "",
    }
    return cli.main(["serve"])


if __name__ == "__main__":
    sys.exit(main())
