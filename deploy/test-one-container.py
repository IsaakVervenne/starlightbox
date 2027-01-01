"""Test the single container with a fresh Immich installation or a synthetic library.

    docker build -f deploy/Dockerfile --target one -t starlightbox:test .
    uv run python deploy/test-one-container.py [--immich v4.0.1] [--database-only] [--keep]
    uv run python deploy/test-one-container.py --synthetic [--previous <image>] [--platform linux/arm64]

Use a test machine without an existing Immich installation.
The default test downloads Immich's compose file, puts ``immich/docker-compose.override.yml`` next to it and does
what immich/README.md says: a key, three values, ``starlightbox-setup``, ``up``. Everything is made up: the account,
the pictures, the passwords. A second override file gives the containers a project name, free ports on 127.0.0.1 and
memory limits, so it can run next to other things. At the end it removes its containers, volumes and work
folder; images stay.

- the page of the first minutes: which stages it goes through, and in what time;
- the map, a cell, a thumbnail, similar photos, a search by meaning and a video, through the login;
- a build that the kernel kills for memory while the web app goes on;
- a restart: how long the stop takes, and the map right after it;
- setup-db twice, a backup and a restore on an empty Postgres, ``--undo``, and what is left after it: nothing.

``--database-only`` does the last point alone, without pictures and machine learning: for another version of Immich.
``--immich latest`` takes the newest release. ``--cores 4`` puts all containers together on 4 processors, as on GitHub's
machines.

``--synthetic`` needs no Immich: the image makes a map from made-up numbers, serves it, and adds a few photos to it.
With ``--previous`` an older image makes that map. The new one must start with it, and add to it without a new drawing.
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import psycopg
from constellation_builder.setup_db import GRANTED, MARK, READERS
from constellation_core import immich
from constellation_core.snapshot import read_sections
from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[1]
PROJECT = "starlightbox-one-test"
COMPOSE_URL = "https://github.com/immich-app/immich/releases/download/{}/docker-compose.yml"
ADMIN_PASSWORD, WEB_PASSWORD, DB_PASSWORD = "MadeUpImmichPassword", "made-up $web password", "made-up-reader-password"
ROLE = "starlightbox_ro"
PICTURES, KINDS = 300, 6
WAIT_S = 900
SEARCHED = "a chessboard"

# Only for this test: names, ports and limits. Nothing in here helps the app to work.
LIMITS = """
services:
  immich-server:
    container_name: !reset null
    ports: !override ["127.0.0.1:{immich}:2283"]
    mem_limit: 2g
    {cpus}
  immich-machine-learning: {{container_name: !reset null, mem_limit: 3g, {cpus}}}
  redis: {{container_name: !reset null, mem_limit: 128m, {cpus}}}
  database:
    container_name: !reset null
    ports: ["127.0.0.1:{database}:5432"]
    mem_limit: 1g
    {cpus}
  starlightbox:
    ports: !override ["127.0.0.1:{web}:2290"]
    mem_limit: 2200m
    memswap_limit: 2200m
    {cpus}
"""

failed: list[str] = []
started = time.monotonic()


def check(name: str, got: Any, want: Any = True) -> None:
    good = got == want
    print(f"{'ok   ' if good else 'FAIL '} {name}" + ("" if good else f": got {got!r}, expected {want!r}"), flush=True)
    if not good:
        failed.append(name)


def note(text: str) -> None:
    print(f"      [{time.monotonic() - started:5.0f} s] {text}", flush=True)


def part(text: str) -> None:
    print(f"\n=== {text}", flush=True)


def processors(cores: int | None) -> tuple[int, str]:
    """How many a build may use, and the line of LIMITS. ``cores``: the same few for all containers together."""
    mine = sorted(os.sched_getaffinity(0))
    if cores is None:
        n = min(6, len(mine))
        return n, f"cpus: {n}"
    if not 1 <= cores <= len(mine):
        raise SystemExit(f"--cores {cores}: this computer has {len(mine)}")
    return cores, f'cpuset: "{",".join(map(str, mine[:cores]))}"'


def release_of(version: str) -> str:
    """``latest`` is the name that Immich's newest release has now."""
    if version != "latest":
        return version
    page = httpx.get("https://github.com/immich-app/immich/releases/latest", follow_redirects=True, timeout=60)
    name = page.raise_for_status().url.path.rpartition("/")[2]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", name):
        raise SystemExit(f"cannot see Immich's newest release (the page is {page.url})")
    return name


def free_ports(n: int) -> list[int]:
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(n)]
    ports = [s.getsockname()[1] for s in sockets]
    for s in sockets:
        s.close()
    return ports


def sh(*args: str, stdin: bytes | None = None, ok: bool = True) -> subprocess.CompletedProcess[bytes]:
    done = subprocess.run(args, input=stdin, capture_output=True, check=False)
    if ok and done.returncode:
        raise SystemExit(f"{' '.join(args[:6])} … failed: {done.stderr.decode(errors='replace')[-2000:]}")
    return done


def differences(before: str, after: str) -> list[str]:
    """The lines that went or came, without the comments and empty lines of pg_dump."""
    lines = [[x for x in text.splitlines() if x and not x.startswith("--")] for text in (before, after)]
    return [d for d in difflib.unified_diff(*lines, n=0, lineterm="") if not d.startswith(("---", "+++", "@@"))]


def wait_for(what: str, ready: Callable[[], Any], seconds: float = WAIT_S, pause: float = 1) -> float:
    begin = time.monotonic()
    while True:
        try:
            if ready():
                return time.monotonic() - begin
        except (httpx.HTTPError, psycopg.Error, KeyError, ValueError):
            pass
        if time.monotonic() - begin > seconds:
            raise SystemExit(f"waited {seconds:.0f} s for {what}")
        time.sleep(pause)


# ----------------------------------------------------------------------------------------------------------------------
# The installation
# ----------------------------------------------------------------------------------------------------------------------


class Install:
    """A folder with Immich's compose file, our two files next to it, and this test's limits."""

    def __init__(self, work: Path, version: str, image: str, cores: int | None = None) -> None:
        self.work = work
        self.threads, cpus = processors(cores)
        self.immich_port, self.pg, self.web_port = free_ports(3)
        answer = httpx.get(COMPOSE_URL.format(version), follow_redirects=True, timeout=60).raise_for_status()
        (work / "docker-compose.yml").write_bytes(answer.content)
        shutil.copy(REPO / "deploy/immich/docker-compose.override.yml", work)
        limits = LIMITS.format(immich=self.immich_port, database=self.pg, web=self.web_port, cpus=cpus)
        (work / "test.yml").write_text(limits)
        (work / ".env").write_text(
            f"UPLOAD_LOCATION=./library\nDB_DATA_LOCATION=./postgres\nIMMICH_VERSION={version}\n"
            f"DB_PASSWORD={ADMIN_PASSWORD}\nDB_USERNAME=postgres\nDB_DATABASE_NAME=immich\n"
            f"STARLIGHTBOX_IMAGE={image}\n"
        )
        self.settings("")
        self.immich = httpx.Client(base_url=f"http://127.0.0.1:{self.immich_port}/api", timeout=120)
        self.web = httpx.Client(base_url=f"http://127.0.0.1:{self.web_port}", timeout=60)

    def settings(self, key: str) -> None:
        """The example file with its three values filled in, and a short interval."""
        text = (REPO / "deploy/immich/starlightbox.env.example").read_text()
        for name, value in {
            "STARLIGHTBOX_IMMICH_API_KEY": key,
            "STARLIGHTBOX_PASSWORD": WEB_PASSWORD,
            "STARLIGHTBOX_DB_PASSWORD": DB_PASSWORD,
        }.items():
            assert f"\n{name}=''\n" in text, name
            text = text.replace(f"\n{name}=''\n", f"\n{name}='{value}'\n")
        more = ("STARLIGHTBOX_BUILD_EVERY=1", f"STARLIGHTBOX_THREADS={self.threads}")
        (self.work / "starlightbox.env").write_text(text + "".join(f"{line}\n" for line in more))

    def compose(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
        files = [x for f in ("docker-compose.yml", "docker-compose.override.yml", "test.yml") for x in ("-f", f)]
        done = subprocess.run(
            ["docker", "compose", "-p", PROJECT, *files, *args],
            cwd=self.work,
            # Shell variables take precedence over the test's .env, even for the database and upload directories.
            env={
                k: v
                for k, v in os.environ.items()
                if k in {"HOME", "PATH", "XDG_RUNTIME_DIR"} or k.startswith("DOCKER_")
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
        )
        if ok and done.returncode:
            raise SystemExit(f"docker compose {' '.join(args[:3])} failed: {done.stdout[-3000:]}")
        return done

    def setup(self, *args: str, ok: bool = True) -> str:
        done = self.compose("run", "--rm", "--no-deps", "starlightbox-setup", *args, ok=False)
        if ok:
            check(f"starlightbox-setup {' '.join(args)}".strip(), done.returncode, 0)
        return done.stdout

    def admin(self, port: int | None = None) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1",
            port=port or self.pg,
            dbname="immich",
            user="postgres",
            password=ADMIN_PASSWORD,
            autocommit=True,
        )

    def one(self, sql: str, port: int | None = None) -> Any:
        with self.admin(port) as conn:
            row = conn.execute(sql).fetchone()
        return None if row is None else row[0]

    def container(self) -> str:
        return self.compose("ps", "-q", "starlightbox").stdout.strip()

    def dump(self, *options: str) -> str:
        """Immich's documented backup command."""
        box = self.compose("ps", "-q", "database").stdout.strip()
        command = ("pg_dump", "--clean", "--if-exists", "--dbname=immich", "--username=postgres", *options)
        text = sh("docker", "exec", box, *command).stdout.decode()
        # Newer versions of pg_dump put a random word around the dump.
        return "\n".join(line for line in text.split("\n") if not line.startswith((r"\restrict", r"\unrestrict")))

    def first_setup(self) -> None:
        """setup-db, with a look at the whole schema right before and after it."""
        # A new Immich fills its list of places in the background, and makes that table's indexes again at the end.
        places = "SELECT count(*) FROM system_metadata WHERE key = 'reverse-geocoding-state'"
        wait_for("Immich's list of places", lambda: self.one(places) == 1)
        self.before_setup = self.dump("--schema-only")
        public_create = self.one("SELECT has_schema_privilege('pg_stat_scan_tables', 'public', 'CREATE')")
        said = self.setup()
        print("".join(f"      | {line}\n" for line in said.splitlines() if "Container" not in line), end="")
        changed = differences(self.before_setup, self.dump("--schema-only"))
        expected = [f"+GRANT SELECT ON TABLE public.{t} TO {READERS};" for t in GRANTED]
        if public_create:
            # pg_dump on Postgres 14 spells the loss of CREATE as a reset followed by USAGE.
            expected.extend(["+REVOKE ALL ON SCHEMA public FROM PUBLIC;", "+GRANT USAGE ON SCHEMA public TO PUBLIC;"])
        check("only the expected permissions changed", sorted(changed), sorted(expected))
        for secret in (ADMIN_PASSWORD, DB_PASSWORD, WEB_PASSWORD):
            check("no password in what it says", secret in said, False)

    def account(self) -> None:
        who = {"email": "admin@example.com", "password": "made-up-account", "name": "Test Admin"}
        self.immich.post("/auth/admin-sign-up", json=who).raise_for_status()
        login = self.immich.post("/auth/login", json={k: who[k] for k in ("email", "password")}).raise_for_status()
        self.immich.headers["Authorization"] = f"Bearer {login.json()['accessToken']}"
        asked = {"name": "Starlightbox", "permissions": ["asset.view", "asset.read", "user.read"]}
        self.key = self.immich.post("/api-keys", json=asked).raise_for_status().json()["secret"]
        self.settings(self.key)


# ----------------------------------------------------------------------------------------------------------------------
# The pictures: six kinds of made-up scene, so that there is something to group
# ----------------------------------------------------------------------------------------------------------------------


def picture(i: int) -> bytes:
    rng = np.random.default_rng(i)
    w, h = 800, 600
    kind = i % KINDS

    def shade(top: tuple[int, ...], bottom: tuple[int, ...]) -> Image.Image:
        t = np.linspace(0, 1, h)[:, None, None]
        rows = np.array(top) * (1 - t) + np.array(bottom) * t + rng.normal(0, 3, (h, w, 3))
        return Image.fromarray(rows.clip(0, 255).astype(np.uint8))

    def at(low: float, high: float) -> int:
        return int(rng.uniform(low, high))

    if kind == 0:  # a sunset over the sea
        im = shade((255, 120 + at(0, 50), 60), (90, 30, 70))
        d = ImageDraw.Draw(im)
        x, r = at(150, 650), at(40, 80)
        d.ellipse((x - r, 300 - r, x + r, 300 + r), fill=(255, 230, 120))
        d.rectangle((0, 340, w, h), fill=(40, 40, 90))
    elif kind == 1:  # a forest
        im = shade((150, 200, 240), (60, 110, 50))
        d = ImageDraw.Draw(im)
        for _ in range(at(12, 25)):
            x, y, s = at(0, w), at(350, 560), at(60, 140)
            for k in range(3):
                d.polygon(
                    [(x - s / 2, y - k * s / 2), (x + s / 2, y - k * s / 2), (x, y - (k + 2) * s / 2)], (20, 90, 40)
                )
    elif kind == 2:  # a city at night
        im = shade((5, 5, 30), (30, 20, 60))
        d = ImageDraw.Draw(im)
        x = 0
        while x < w:
            b, top = at(50, 110), at(120, 400)
            d.rectangle((x, top, x + b, h), fill=(15, 15, 25))
            for wx in range(x + 8, x + b - 10, 16):
                for wy in range(top + 10, h, 22):
                    if rng.random() < 0.5:
                        d.rectangle((wx, wy, wx + 7, wy + 10), fill=(255, 220, 120))
            x += b + 6
    elif kind == 3:  # a flower
        im = shade((90, 160, 80), (40, 110, 40))
        d = ImageDraw.Draw(im)
        x, y, colour = at(300, 500), at(230, 330), tuple(int(v) for v in rng.integers(150, 255, 3))
        for a in np.linspace(0, 2 * np.pi, 9)[:-1]:
            px, py = x + 95 * np.cos(a), y + 95 * np.sin(a)
            d.ellipse((px - 60, py - 60, px + 60, py + 60), fill=colour)
        d.ellipse((x - 45, y - 45, x + 45, y + 45), fill=(250, 210, 40))
    elif kind == 4:  # a page with text
        im = Image.new("RGB", (w, h), (250, 250, 245))
        d = ImageDraw.Draw(im)
        for y in range(40, 560, 26):
            d.text(
                (60, y), " ".join(rng.choice(["invoice", "total", "date", "amount", "paid", "14.50"], 9)), (20, 20, 20)
            )
    else:  # a chessboard
        im = shade((200, 170, 130), (150, 110, 80))
        d = ImageDraw.Draw(im)
        s, x0, y0 = at(45, 60), at(60, 250), at(20, 90)
        for a in range(8):
            for b in range(8):
                box = (x0 + a * s, y0 + b * s, x0 + (a + 1) * s, y0 + (b + 1) * s)
                d.rectangle(box, fill=(240, 220, 190) if (a + b) % 2 else (70, 40, 20))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def upload(install: Install, first: int, n: int, video: bool = False) -> dict[str, int]:
    """Asset id → kind of picture."""
    ids = {}
    files = [(i, f"picture-{i}.jpg", picture(i), "image/jpeg") for i in range(first, first + n)]
    if video:
        files.append((-1, "drawn.webm", (REPO / "web/dev/video.webm").read_bytes(), "video/webm"))
    for i, name, data, media_type in files:
        when = (datetime(2024, 1, 1, 12, tzinfo=UTC) + timedelta(days=2 * i)).isoformat()
        answer = install.immich.post(
            "/assets",
            data={"fileCreatedAt": when, "fileModifiedAt": when},
            files={"assetData": (name, data, media_type)},
        )
        ids[answer.raise_for_status().json()["id"]] = i % KINDS if i >= 0 else -1
    return ids


# ----------------------------------------------------------------------------------------------------------------------
# What the browser sees
# ----------------------------------------------------------------------------------------------------------------------


class Page(threading.Thread):
    """Asks ``/api/progress`` as the page does and keeps every new stage with its time."""

    def __init__(self, install: Install) -> None:
        super().__init__(daemon=True)
        self.install = install
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.ready = threading.Event()

    def run(self) -> None:
        while not self.ready.is_set():
            try:
                answer = self.install.web.get("/api/progress").json()
            except (httpx.HTTPError, ValueError):
                answer = {}
            stage = "done" if answer.get("ready") else answer.get("stage")
            if stage and (not self.seen or self.seen[-1][0] != stage):
                self.seen.append((stage, answer))
                more = {k: v for k, v in answer.items() if k in ("photos", "waiting", "tables") and v}
                note(f"page: {stage} {more or ''}")
            if answer.get("ready"):
                self.ready.set()
            time.sleep(0.5)

    def wait(self, stage: str, seconds: float = WAIT_S) -> None:
        wait_for(f"the stage {stage}", lambda: any(s == stage for s, _ in self.seen), seconds, 0.2)


def log_in(install: Install) -> None:
    wait_for("the login page", lambda: install.web.get("/login").status_code == 200, pause=0.3)
    check("nothing without a login", install.web.get("/api/progress").status_code, 401)
    answer = install.web.post("/login", data={"password": WEB_PASSWORD, "next": "/"})
    check("log in with the password of starlightbox.env", answer.status_code, 303)


def points(install: Install) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """The manifest, the columns of points.bin and the asset ids of the map on screen."""
    current = install.web.get("/api/current").raise_for_status().json()
    folder = f"/snapshots/{current['version']}"
    manifest = install.web.get(f"{folder}/manifest.json").raise_for_status().json()

    def sections(name: str) -> Any:
        return read_sections(install.web.get(f"{folder}/{name}").raise_for_status().content, manifest["files"][name])

    raw = bytes(sections("ids.bin")["ids"]).hex()
    ids = [
        "-".join((h[:8], h[8:12], h[12:16], h[16:20], h[20:]))
        for h in (raw[i : i + 32] for i in range(0, len(raw), 32))
    ]
    return manifest, {k: list(v) for k, v in sections("points.bin").items()}, ids


def cells_filled(install: Install, n: int) -> int:
    version = install.web.get("/api/current").json()["version"]
    ok = 0
    for low in range(0, n, 256):
        body = {"version": version, "indices": list(range(low, min(n, low + 256)))}
        data = install.web.post("/api/cells", json=body).raise_for_status().content
        at = 8
        for _ in body["indices"]:
            _, status, length = struct.unpack_from("<IB3xI", data, at)
            ok += status == 0
            at += 12 + length
    return ok


def memory(box: str) -> str:
    peak = sh("docker", "exec", box, "cat", "/sys/fs/cgroup/memory.peak", ok=False).stdout.decode().strip()
    now = sh("docker", "exec", box, "cat", "/sys/fs/cgroup/memory.current", ok=False).stdout.decode().strip()
    return f"{int(now or 0) >> 20} MiB now, {int(peak or 0) >> 20} MiB at most (with the file cache)"


def state_of(box: str) -> dict[str, Any]:
    return json.loads(sh("docker", "inspect", "-f", "{{json .State}}", box).stdout)


# ----------------------------------------------------------------------------------------------------------------------
# The parts
# ----------------------------------------------------------------------------------------------------------------------


def the_first_minutes(install: Install) -> tuple[Page, dict[str, int]]:
    part("the app before setup-db, and an empty Immich")
    install.compose("up", "-d", "--no-deps", "starlightbox")
    log_in(install)
    page = Page(install)
    page.start()
    page.wait("setup", 120)
    check("the page of the app itself", '<div id="root">' in install.web.get("/").text)

    part("setup-db")
    install.first_setup()
    page.wait("empty", 400)

    part(f"{PICTURES} pictures and a video")
    ids = upload(install, 0, PICTURES, video=True)
    note("uploaded")
    took = wait_for("the map", page.ready.is_set)
    note(f"the first map, {took:.0f} s after the upload")
    done = "SELECT count(*) FROM smart_search"
    took = wait_for("smart search", lambda: install.one(done) == len(ids))
    note(f"Immich has looked at every photo, {took:.0f} s later")
    took = wait_for("the whole map", lambda: points(install)[0]["counts"]["points"] == len(ids), pause=2)
    note(f"every photo is on the map, {took:.0f} s later")
    return page, ids


def the_map(install: Install, page: Page, ids: dict[str, int]) -> None:
    part("the map")
    stages = [s for s, _ in page.seen]
    check(
        "the page said what to do, then waited, then opened",
        stages[0] in ("starting", "setup") and stages[-1] == "done",
    )
    manifest, columns, on_map = points(install)
    check("every photo is there once", sorted(on_map) == sorted(ids))
    groups = manifest["dictionaries"]["constellations"]
    note(f"{len(groups)} constellations for {KINDS} kinds of picture")
    check("there are constellations", len(groups) > 1)
    took = wait_for("the small photos", lambda: cells_filled(install, len(on_map)) == len(on_map), pause=2)
    note(f"every small photo is there, {took:.0f} s later")

    asset = next(a for a, kind in ids.items() if kind == 2)
    v = columns["thumbVersion"][on_map.index(asset)]
    for size in ("thumbnail", "preview"):
        answer = install.web.get(f"/api/thumb/{asset}", params={"size": size, "v": v})
        check(f"a photo: {size}", (answer.status_code, answer.headers["content-type"][:6]), (200, "image/"))
    answer = install.web.get(f"/api/similar/{asset}", params={"k": 10}).json()
    kinds = [ids[r["id"]] for r in answer["results"]]
    check("similar photos of a city are cities", kinds.count(2) >= 8)

    check("search by meaning is on", install.web.get("/api/current").json()["features"]["search"])
    check("no search without a login", httpx.get(install.web.base_url.join("/api/search?q=x")).status_code, 401)
    found = lambda: install.web.get("/api/search", params={"q": SEARCHED, "k": 10})  # noqa: E731
    # The first one ever can take longer than the app waits, because Immich gets its text model ready.
    took = wait_for("a search by meaning", lambda: found().status_code == 200)
    note(f"the first search by meaning, {took:.0f} s")
    began = time.monotonic()
    hits = [r["id"] for r in found().raise_for_status().json()["results"]]
    note(f"the next one, {(time.monotonic() - began) * 1000:.0f} ms")
    check("10 different photos of the map", (len(hits), len(set(hits)), set(hits) <= set(on_map)), (10, 10, True))
    check(f"{SEARCHED!r} finds chessboards", [ids[a] for a in hits].count(5) >= 8)

    video = next(a for a, kind in ids.items() if kind == -1)
    answer = install.web.get(f"/api/video/{video}", headers={"Range": "bytes=0-99"})
    check("a part of the video", (answer.status_code, len(answer.content)), (206, 100))
    check("the folders and dates to leave out", install.web.get("/api/sources").status_code, 200)


HOG = """
def kills():
    return int(open("/sys/fs/cgroup/memory.events").read().split("oom_kill ")[1].split()[0])
start, held = kills(), []
while kills() == start and len(held) < 1000:
    held.append(bytearray(b"x") * (4 << 20))
"""


def the_container(install: Install, first: int = PICTURES) -> None:
    part("the container")
    box = install.container()
    info = json.loads(sh("docker", "inspect", box).stdout)[0]
    host = info["HostConfig"]
    check(
        "an ordinary user, read-only, no rights, no docker socket",
        (info["Config"]["User"], host["ReadonlyRootfs"], host["CapDrop"], [m["Destination"] for m in info["Mounts"]]),
        ("10001:10001", True, ["ALL"], ["/data"]),
    )
    env = "\n".join(info["Config"]["Env"])
    check("Immich's own database password is not in it", ADMIN_PASSWORD in env, False)
    note(f"memory: {memory(box)}")

    # Memory runs out while a build runs. Something else in the container takes it, with an ordinary priority, and stops
    # as soon as the kernel has killed anything: it must be the build, whoever asked for the memory.
    logs = lambda: install.compose("logs", "--no-log-prefix", "starlightbox").stdout  # noqa: E731
    before, builds = state_of(box)["StartedAt"], logs().count("extract: ")
    upload(install, first, 1)
    wait_for("a build", lambda: logs().count("extract: ") > builds, 400, 0.2)
    sh("docker", "exec", box, "python", "-c", HOG, ok=False)
    wait_for("the build to be killed", lambda: "signal SIGKILL" in logs(), 30, 0.2)
    check("the web app goes on", install.web.get("/api/current").status_code, 200)
    check("in the same container", (state_of(box)["StartedAt"], state_of(box)["Running"]), (before, True))
    took = wait_for("the next build", lambda: points(install)[0]["counts"]["points"] == first + 2, 400, 2)
    note(f"the new photo is on the map after {took:.0f} s")


def the_restart(install: Install) -> None:
    part("a restart")
    box = install.container()
    begin = time.monotonic()
    install.compose("stop", "starlightbox")
    took = time.monotonic() - begin
    check("a clean stop, not one by force", state_of(box)["ExitCode"], 0)
    check(f"within Docker's 10 s ({took:.1f} s)", took < 10)
    begin = time.monotonic()
    install.compose("start", "starlightbox")
    wait_for("the map after a restart", lambda: install.web.get("/api/current").status_code == 200, 60, 0.1)
    note(f"the map is back {time.monotonic() - begin:.1f} s after the start, with the same session")
    said = install.compose("logs", "--no-log-prefix", "starlightbox").stdout
    secrets = (WEB_PASSWORD, DB_PASSWORD, ADMIN_PASSWORD, install.key)
    check("no password or key in the log", [i for i, s in enumerate(secrets) if s in said], [])
    check("no photo id in the log", any(a in said for a in points(install)[2]), False)
    check("no text of a search in the log", SEARCHED in said or "chessboard" in said, False)
    check("the log says how search works", "search: through Immich's API" in said)


def the_database(install: Install, version: str) -> None:
    part("the database: twice, a backup, a restore, undo")
    grants = [line for line in install.dump("--schema-only").splitlines() if line.startswith("GRANT")]
    check("a second time changes nothing", "was there already" in install.setup())
    after = install.dump("--schema-only")
    check("also not in a backup", [x for x in after.splitlines() if x.startswith("GRANT")], grants)
    check("no backup names our user", ROLE in after or MARK in after, False)
    note(f"a backup has {len(grants)} grants in total")
    with install.admin() as conn:
        conn.execute("CREATE ROLE somebody_else LOGIN PASSWORD 'made-up'")
        names = GRANTED
        may = [
            t
            for t in names
            if conn.execute(f"SELECT has_table_privilege('somebody_else', '{t}', 'SELECT')").fetchone()[0]
        ]
        conn.execute("DROP ROLE somebody_else")
    check("another database user can read none of the tables", may, [])
    # psql and the server write a statement to the log when it fails; the password must not be in one.
    check("no password in the log of Postgres", DB_PASSWORD in install.compose("logs", "database").stdout, False)

    restore(install)

    said = install.setup("--undo")
    check("undo says so", f"Removed the database user {ROLE}" in said)
    check("the user is gone", install.one(f"SELECT count(*) FROM pg_roles WHERE rolname = '{ROLE}'"), 0)
    check("undo restores the original schema", differences(install.before_setup, install.dump("--schema-only")), [])
    check("a second undo is fine", "There was no database user" in install.setup("--undo"))
    shared_rights(install)


def shared_rights(install: Install) -> None:
    part("shared rights and older installations")
    with install.admin() as conn:

        def acls():
            # A first GRANT materialises the default ACL. Compare the effective entries, including the grantor.
            return conn.execute(
                "SELECT relname, aclexplode(coalesce(relacl, acldefault('r', relowner)))::text FROM pg_class"
                " WHERE relnamespace = 'public'::regnamespace AND relname = ANY(%s)"
                " UNION ALL SELECT nspname, aclexplode(nspacl)::text FROM pg_namespace WHERE nspname = 'public'"
                " ORDER BY 1, 2",
                (list(GRANTED),),
            ).fetchall()

        conn.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
        conn.execute(f"GRANT SELECT ON asset TO {READERS}")
        before = acls()
        install.setup("--undo")
        check("absent user leaves earlier grants alone", acls() == before)
        for membership in ("INHERIT", "NOINHERIT"):
            conn.execute(f"CREATE ROLE observer LOGIN {membership} IN ROLE pg_monitor")
            said = install.setup(ok=False)
            check(f"{membership} reader named before setup", "observer" in said and "--allow-other-readers" in said)
            check("refusal leaves ACLs alone", acls() == before)
            check("refusal creates no login", install.one(f"SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}'"), None)
            said = install.setup("--allow-other-readers")
            check("another login keeps CREATE", "CREATE" in said and "public" in said)
            check("no new access on repeat", "was there already" in install.setup())
            install.setup("--undo")
            check(f"{membership} undo preserves earlier rights", acls() == before)
            conn.execute("DROP ROLE observer")

        install.setup()
        during = acls()
        with psycopg.connect(
            host="127.0.0.1", port=install.pg, dbname="immich", user=ROLE, password=DB_PASSWORD, autocommit=True
        ) as reader:
            reader.execute("SET default_transaction_read_only = off")
            for ddl in ("TABLE probe(i int)", "FUNCTION probe() RETURNS int LANGUAGE sql AS 'SELECT 1'"):
                try:
                    with reader.transaction():
                        reader.execute(f"CREATE {ddl}")
                        raise psycopg.Rollback()
                except psycopg.errors.InsufficientPrivilege:
                    check(f"CREATE {ddl.split()[0]} refused", True)
                else:
                    check(f"CREATE {ddl.split()[0]} refused", False)
        for args in ((), ("--undo",)):
            if args:
                install.setup("--undo")
                check("the second installation keeps its rights", acls() == during)
            done = install.compose("run", "--rm", "-e", "PGUSER=group", "starlightbox-setup", *args, ok=False)
            check("second installation with a quoted role name", done.returncode, 0)
        check("last undo restores the original ACLs", acls() == before)

        for mark in (MARK, "Made by constellation setup-db"):
            install.setup()
            conn.execute(f"COMMENT ON ROLE {ROLE} IS '{mark}'")
            legacy = acls()
            check("old role still works", "Checked by signing in" in install.setup())
            check("undo explains untracked grants", "older" in install.setup("--undo"))
            check("old grants stay", acls() == legacy)


def restore(install: Install) -> None:
    """Immich's documented restore, on an empty Postgres that knows nothing of us."""
    counts = f"SELECT {', '.join(f'(SELECT count(*) FROM {t})::text' for t in immich.TABLES)}"
    with install.admin() as conn:
        conn.execute("TRUNCATE geodata_places")  # Immich's place names: minutes of index building, and not ours
        want = conn.execute(counts).fetchone()
    backup = install.dump().replace(
        "SELECT pg_catalog.set_config('search_path', '', false);",
        "SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);",
    )
    [image] = {
        s["Image"] for s in map(json.loads, install.compose("ps", "--format", "json", "database").stdout.splitlines())
    }
    box = f"{PROJECT}-restore"
    [port] = free_ports(1)
    sh(
        *("docker", "run", "-d", "--name", box, "--label", f"com.docker.compose.project={PROJECT}", "--memory", "1g"),
        *("--shm-size", "128m", "--tmpfs", "/var/lib/postgresql/data", "-p", f"127.0.0.1:{port}:5432"),
        *("--network", f"{PROJECT}_default", "--network-alias", "restored", "-e", "POSTGRES_USER=postgres"),
        *("-e", f"POSTGRES_PASSWORD={ADMIN_PASSWORD}", "-e", "POSTGRES_DB=immich", image),
    )
    try:
        for _ in range(2):  # the image starts Postgres twice
            wait_for("the empty Postgres", lambda: install.one("SELECT 1", port) == 1, 120)
            time.sleep(3)
        psql = ("psql", "--dbname=immich", "--username=postgres", "--single-transaction", "--set", "ON_ERROR_STOP=on")
        begin = time.monotonic()
        done = sh("docker", "exec", "-i", box, *psql, stdin=backup.encode(), ok=False)
        errors = [line for line in done.stderr.decode(errors="replace").splitlines() if "ERROR" in line]
        check("the restore on an empty Postgres works", (done.returncode, errors), (0, []))
        note(f"{len(backup) >> 20} MB in {time.monotonic() - begin:.0f} s")
        with install.admin(port) as conn:
            check("every row is there", conn.execute(counts).fetchone(), want)
            check("our user is not", conn.execute(f"SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}'").fetchone(), None)
        done = install.compose("run", "--rm", "--no-deps", "-e", "PGHOST=restored", "starlightbox-setup", ok=False)
        check("setup-db on the restored database", (done.returncode, "Checked by signing in" in done.stdout), (0, True))
    finally:
        sh("docker", "rm", "-f", "-v", box, ok=False)


# ----------------------------------------------------------------------------------------------------------------------
# Without Immich
# ----------------------------------------------------------------------------------------------------------------------

#: Runs in the image, in the place of Immich's database: a library of made-up numbers, and the same some photos later.
BUILD = """
import sys
from constellation_builder import onebox

def main():
    import os
    env = onebox.environment(os.environ)
    os.environ.update(env)
    import uuid
    from constellation_builder import cli, run
    from constellation_builder.source import Owner
    from constellation_builder.synthetic import grow, synthetic_extract
    from pathlib import Path
    run.prepare(Path(env.get("STARLIGHTBOX_DATA") or env["CONSTELLATION_DATA"]), env)
    extract = synthetic_extract(7, 900)
    if sys.argv[1] == "more":
        extract = grow(extract, 30, 0, 8)

    class Source:
        owner = Owner(uuid.UUID(int=1), chosen=True, alone=True)  # the app shows no map without knowing whose it is
        def signature(self): return extract.signature
        def signature_now(self): return extract.signature
        def extract(self): return extract

    sys.exit(cli.main(["build", "--if-changed", "--no-cells"], source=Source()))

if __name__ == "__main__":
    main()
"""


class Alone:
    """The image with a volume, without Immich. ``web`` and ``points()`` are as with :class:`Install`."""

    def __init__(self, platform: str | None, cores: int | None, previous: str | None) -> None:
        self.previous = previous
        # A fixed name might already belong to an unrelated container or volume when we clean up.
        self.name = f"{PROJECT}-alone-{uuid.uuid4().hex}"
        self.label = ("--label", f"com.docker.compose.project={PROJECT}")
        threads, limit = processors(cores)
        kind, _, value = limit.partition(": ")
        value = value.strip('"')
        [port] = free_ports(1)
        self.options = (
            *("--platform", platform) * bool(platform),
            *("--pull", "never", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--memory", "2200m"),
            *("--security-opt", "no-new-privileges", f"--{kind}" if kind == "cpus" else "--cpuset-cpus", value),
            *("-v", f"{self.name}:/data", "-e", f"STARLIGHTBOX_THREADS={threads}", *self.label),
            *("-e", "STARLIGHTBOX_IMMICH_API_KEY=made-up"),
            *("-e", f"STARLIGHTBOX_OWNER_ID={uuid.UUID(int=1)}"),  # BUILD's; no Immich can say whose the key is
        )
        self.port = port
        self.web = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)

    def options_for(self, image: str) -> tuple[str, ...]:
        # A previous image may predate the rename. Its settings also exercise the compatibility path on later upgrades.
        if image == self.previous:
            return tuple(arg.replace("STARLIGHTBOX_", "CONSTELLATION_") for arg in self.options)
        return self.options

    def build(self, image: str, what: str) -> str:
        begin = time.monotonic()
        done = sh(
            *("docker", "run", "--rm", "-i", "--network", "none", *self.options_for(image)),
            *("--entrypoint", "python", image, "-"),
            what,
            stdin=BUILD.encode(),
            ok=False,
        )
        said = done.stderr.decode(errors="replace")
        if done.returncode:
            raise SystemExit(f"a build ({what}) failed: {said[-3000:]}")
        note(f"it took {time.monotonic() - begin:.0f} s")
        return said

    def start(self, image: str) -> None:
        prefix = "CONSTELLATION" if image == self.previous else "STARLIGHTBOX"
        sh("docker", "rm", "-f", self.name, ok=False)
        begin = time.monotonic()
        sh(
            *("docker", "run", "-d", "--name", self.name, *self.options_for(image)),
            *("-p", f"127.0.0.1:{self.port}:2290"),
            *("-e", f"{prefix}_PASSWORD={WEB_PASSWORD}"),
            *(image, "serve"),
        )
        self.web.cookies.clear()
        log_in(self)
        note(f"it serves {time.monotonic() - begin:.1f} s after the start")

    def remove(self) -> None:
        sh("docker", "rm", "-f", self.name, ok=False)
        sh("docker", "volume", "rm", "-f", self.name, ok=False)


def without_immich(alone: Alone, image: str, previous: str | None) -> None:
    first = previous or image
    sh("docker", "volume", "create", *alone.label, alone.name)
    part(f"a map from made-up numbers, by the {'previous' if previous else 'only'} image")
    alone.build(first, "first")
    alone.start(first)
    before = points(alone)
    ids = before[2]
    groups = constellations(before)
    note(f"{len(ids)} photos in {len(groups)} constellations")
    check("the map has constellations", len(groups) > 1)
    check("the page of the app itself", '<div id="root">' in alone.web.get("/").text)

    if previous:
        part("the new image on the same volume")
        check("the two images are not the same", image_id(previous) != image_id(image))
        alone.start(image)
        check("it shows the same map", points(alone)[::2] == before[::2])  # the manifest has the hashes of the files
        check("and finds nothing new to build", "no change since snapshot" in alone.build(image, "first"))

    part("some photos later")
    said = alone.build(image, "more")
    # The saved model is used: a new fit would give every photo another place.
    check("the new photos are added to the map there was", "layout: incremental" in said)
    wait_for("the new map", lambda: points(alone)[0]["version"] != before[0]["version"], 60)
    after = points(alone)
    note(f"{len(after[2])} photos in {len(constellations(after))} constellations")
    check("there are more photos", len(after[2]) > len(ids))
    check("every constellation kept its number and name", groups.items() <= constellations(after).items())
    where, now = places(before), places(after)
    check("no photo disappeared or moved", sum(now.get(a) != pos for a, pos in where.items()), 0)


def image_id(image: str) -> str:
    return sh("docker", "image", "inspect", "-f", "{{.Id}}", image).stdout.decode().strip()


def constellations(shown: tuple[dict[str, Any], dict[str, Any], list[str]]) -> dict[str, str | None]:
    return {c["key"]: c["name"] for c in shown[0]["dictionaries"]["constellations"]}


def places(shown: tuple[dict[str, Any], dict[str, Any], list[str]]) -> dict[str, tuple[float, ...]]:
    """Photo id → where it is in the flat map and in the one with depth."""
    _, columns, ids = shown
    flat, deep = columns["umap2"], columns["umap3"]
    return {a: (*flat[2 * i : 2 * i + 2], *deep[3 * i : 3 * i + 3]) for i, a in enumerate(ids)}


def refuse_wrong_host() -> None:
    # A deployment under /data is a reason to stop. An unrelated data disk is common on test machines.
    data = Path("/data")
    if data.is_dir() and (
        not os.access(data, os.R_OK | os.X_OK) or any(data.glob("*/constellation")) or any(data.glob("*/starlightbox"))
    ):
        raise SystemExit("cannot rule out a Starlightbox deployment under /data; not starting")
    endpoint = sh("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}").stdout
    if not endpoint.startswith(b"unix://") or not os.environ.get("DOCKER_HOST", "unix://").startswith("unix://"):
        raise SystemExit("this test needs a local Docker socket")
    label = f"label=com.docker.compose.project={PROJECT}"
    if (
        sh("docker", "ps", "-aq", "--filter", label).stdout
        or sh("docker", "volume", "ls", "-q", "--filter", label).stdout
    ):
        raise SystemExit(f"something of {PROJECT} is there already: another run, or one that was cut off")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--immich", default="v4.0.1", help="a release of Immich")
    parser.add_argument("--image", default="starlightbox:test")
    parser.add_argument("--cores", type=int, help="this many processors for everything together")
    parser.add_argument("--synthetic", action="store_true", help="only the image, on made-up numbers, without Immich")
    parser.add_argument("--previous", metavar="IMAGE", help="with --synthetic: an older image that makes the first map")
    parser.add_argument("--platform", help="with --synthetic: linux/arm64 for an image of another kind of computer")
    parser.add_argument("--database-only", action="store_true", help="only setup-db, restore and undo")
    parser.add_argument("--keep", action="store_true", help="leave the containers, volumes and work folder")
    args = parser.parse_args()
    if (args.previous or args.platform) and not args.synthetic:
        parser.error("--previous and --platform need --synthetic")
    refuse_wrong_host()
    if args.synthetic:
        alone = Alone(args.platform, args.cores, args.previous)
        try:
            without_immich(alone, args.image, args.previous)
        except BaseException:
            print(sh("docker", "logs", "--tail", "60", alone.name, ok=False).stderr.decode(), file=sys.stderr)
            raise
        finally:
            if not args.keep:
                alone.remove()
        return result()
    args.immich = release_of(args.immich)
    work = Path(tempfile.mkdtemp(prefix="starlightbox-one.", dir=Path.home()))
    try:
        install = Install(work, args.immich, args.image, args.cores)
    except BaseException:
        # No containers yet, e.g. when GitHub has not attached the compose file to a new release.
        shutil.rmtree(work)
        raise
    try:
        part(f"an empty Immich {args.immich}")
        services = ["immich-server", *([] if args.database_only else ["immich-machine-learning"])]
        install.compose("up", "-d", "--quiet-pull", *services)
        wait_for("Immich", lambda: install.immich.get("/server/ping").json()["res"] == "pong")
        indexes = "SELECT count(*) FROM pg_indexes WHERE indexname IN ('clip_index', 'face_index')"
        wait_for("its tables", lambda: install.one(indexes) == 2)
        note(f"Immich answers, on Postgres {install.one('SHOW server_version')}")
        install.account()
        if args.database_only:
            part("setup-db")
            install.first_setup()
        else:
            config = install.immich.get("/system-config").json()
            # Two models less to download; the one of smart search stays what a new Immich has.
            config["machineLearning"]["facialRecognition"]["enabled"] = False
            if "ocr" in config["machineLearning"]:
                config["machineLearning"]["ocr"]["enabled"] = False
            install.immich.put("/system-config", json=config).raise_for_status()
            note(f"smart search: {config['machineLearning']['clip']['modelName']}")
            page, ids = the_first_minutes(install)
            the_map(install, page, ids)
            the_container(install)
            install.compose("stop", "immich-machine-learning")  # its 2 GB can go back; nothing below needs it
            the_restart(install)
        the_database(install, args.immich)
    except BaseException:
        print(install.compose("logs", "--tail", "60", "starlightbox", ok=False).stdout, file=sys.stderr)
        raise
    finally:
        if args.keep:
            print(f"\nkept: compose project {PROJECT}, {work}")
        else:
            install.compose("--profile", "starlightbox-setup", "down", "-v", "--remove-orphans", ok=False)
            # Immich's folders belong to root.
            clean = ("docker", "run", "--rm", "--user", "0", "--entrypoint", "sh", "-v", f"{work}:/work", args.image)
            sh(*clean, "-c", "rm -rf /work/*", ok=False)
            shutil.rmtree(work, ignore_errors=True)
    return result()


def result() -> int:
    print(f"\n{'all checks passed' if not failed else f'{len(failed)} checks failed: ' + '; '.join(failed)}", end="")
    print(f" in {time.monotonic() - started:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    os.environ.pop("COMPOSE_FILE", None)
    sys.exit(main())
