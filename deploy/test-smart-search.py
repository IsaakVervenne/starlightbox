"""Search by meaning through a real Immich with its own machine learning on the processor (ADR 0012).

    uv run python deploy/test-smart-search.py [v3|v4] [--keep]     # never next to an Immich in use; one at a time: it
                                                                   # needs about 6 GB of memory

Everything is made up, as in ``test-immich-upgrade.py``, whose set-up this borrows. Immich v3.4.3 on Postgres 14 or
v4.0.1 on Postgres 19, with the search model that version brings. Two accounts with drawn pictures; the other one shares
its timeline with ours and has eight times as many sunsets. Then a build, and the real web app in front of it:

- a search the first time, with the model just loaded, and warm;
- nothing of the partner, the archive, the locked folder, the trash or the inside of a stack comes through, while
  Immich itself does find the partner's photos;
- a key without ``asset.read``, smart search switched off, no machine learning, a slow one, and no Immich.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import logging
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from constellation_api import cli, smart
from constellation_api.app import create_app
from constellation_api.config import load_settings
from PIL import Image, ImageDraw
from starlette.testclient import TestClient

spec = importlib.util.spec_from_file_location("upgrade", Path(__file__).with_name("test-immich-upgrade.py"))
assert spec is not None and spec.loader is not None
up: Any = importlib.util.module_from_spec(spec)
sys.modules["upgrade"] = up
spec.loader.exec_module(up)
check, note = up.check, up.note

SETUPS = {"v3": ("v3.4.3", up.PG14), "v4": (up.V4, "19-vectorchord1.5.0")}
KINDS = ("sunset", "forest", "chessboard", "letter")
OURS, PARTNERS = 10, 80  # of each kind; of sunsets only
WEB_PASSWORD = "made-up-web-password"
ML = """
  ml:
    image: ghcr.io/immich-app/immich-machine-learning:${{SERVER_TAG}}
    volumes: ["models:/cache"]
    ports: ["127.0.0.1:{port}:3003"]
    mem_limit: 3g
    cpus: 6
volumes: {{upload: {{}}, database: {{}}, models: {{}}}}
"""


def picture(kind: str, seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    w, h = 640, 480

    def shade(top: tuple[int, ...], bottom: tuple[int, ...]) -> Image.Image:
        t = np.linspace(0, 1, h)[:, None, None]
        rows = np.array(top) * (1 - t) + np.array(bottom) * t + rng.normal(0, 3, (h, w, 3))
        return Image.fromarray(rows.clip(0, 255).astype(np.uint8))

    if kind == "sunset":
        im = shade((255, 120 + int(rng.integers(50)), 60), (90, 30, 70))
        d = ImageDraw.Draw(im)
        x, r = int(rng.integers(120, 520)), int(rng.integers(35, 70))
        d.ellipse((x - r, 250 - r, x + r, 250 + r), fill=(255, 230, 120))
        d.rectangle((0, 280, w, h), fill=(40, 40, 90))
    elif kind == "forest":
        im = shade((150, 200, 240), (60, 110, 50))
        d = ImageDraw.Draw(im)
        for _ in range(20):
            x, y, s = (int(rng.integers(a, b)) for a, b in ((0, w), (280, 460), (50, 110)))
            for k in range(3):
                d.polygon(
                    [(x - s / 2, y - k * s / 2), (x + s / 2, y - k * s / 2), (x, y - (k + 2) * s / 2)], (20, 90, 40)
                )
    elif kind == "chessboard":
        im = shade((200, 170, 130), (150, 110, 80))
        d = ImageDraw.Draw(im)
        s, x0, y0 = int(rng.integers(38, 50)), int(rng.integers(40, 200)), int(rng.integers(10, 60))
        for a in range(8):
            for b in range(8):
                box = (x0 + a * s, y0 + b * s, x0 + (a + 1) * s, y0 + (b + 1) * s)
                d.rectangle(box, fill=(240, 220, 190) if (a + b) % 2 else (70, 40, 20))
    else:
        im = Image.new("RGB", (w, h), (250, 250, 245))
        d = ImageDraw.Draw(im)
        for y in range(30, 450, 22):
            d.text(
                (40, y), " ".join(rng.choice(["dear", "invoice", "total", "date", "paid", "14.50"], 9)), (20, 20, 20)
            )
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def sign_in(stack: Any, name: str, admin: bool) -> tuple[httpx.Client, str]:
    """An account: its own client and its id."""
    who = {"email": f"{name}@example.com", "password": up.PASSWORD, "name": name}
    stack.api.post("/auth/admin-sign-up" if admin else "/admin/users", json=who).raise_for_status()
    own = httpx.Client(base_url=stack.api.base_url, timeout=120)
    answer = own.post("/auth/login", json={k: who[k] for k in ("email", "password")}).raise_for_status().json()
    own.headers["Authorization"] = f"Bearer {answer['accessToken']}"
    if admin:
        stack.api.headers["Authorization"] = own.headers["Authorization"]
    return own, answer["userId"]


def upload(account: httpx.Client, name: str, kind: str, first: int, n: int) -> list[str]:
    ids = []
    for i in range(first, first + n):
        when = f"2025-{1 + i % 12:02d}-{1 + i % 28:02d}T12:00:00Z"
        answer = account.post(
            "/assets",
            data={"fileCreatedAt": when, "fileModifiedAt": when},
            files={"assetData": (f"{name}-{i}.jpg", picture(kind, i), "image/jpeg")},
        )
        ids.append(answer.raise_for_status().json()["id"])
    return ids


class App:
    """The web app as ``constellation-api serve`` makes it, signed in."""

    def __init__(self, work: Path, stack: Any, key: str) -> None:
        for name in ("web", "sources"):
            (work / name).mkdir(exist_ok=True)
        (work / "web" / "index.html").write_text("<!doctype html>")
        settings = load_settings(
            {
                **{k: v for k, v in os.environ.items() if k.startswith("PG")},
                "STARLIGHTBOX_IMMICH_URL": f"http://127.0.0.1:{stack.http}",
                "STARLIGHTBOX_IMMICH_API_KEY": key,
                "IMMICH_PUBLIC_URL": f"http://127.0.0.1:{stack.http}",
                "STARLIGHTBOX_DATA": str(work / "data"),
                "STARLIGHTBOX_THUMB_CACHE": str(work / "thumbs"),
                "STARLIGHTBOX_WEB": str(work / "web"),
                "STARLIGHTBOX_SOURCES": str(work / "sources" / "sources.json"),
                "STARLIGHTBOX_PASSWORD": WEB_PASSWORD,
            }
        )
        self.http = TestClient(create_app(settings), base_url="http://127.0.0.1:2290", follow_redirects=False)
        self.http.__enter__()
        assert self.http.post("/login", data={"password": WEB_PASSWORD}).status_code == 303

    def close(self) -> None:
        self.http.__exit__(None, None, None)

    def search(self, text: str, k: int = 50, language: str = "en") -> tuple[str, list[str], float]:
        """``ok`` or the error's code, the ids, and the milliseconds."""
        started = time.perf_counter()
        answer = self.http.get("/api/search", params={"q": text, "k": k}, headers={"Accept-Language": language})
        took = (time.perf_counter() - started) * 1000
        if answer.status_code != 200:
            return answer.json()["error"]["code"], [], took
        return "ok", [r["id"] for r in answer.json()["results"]], took


def ml_answers(port: int) -> bool:
    return httpx.get(f"http://127.0.0.1:{port}/ping", timeout=2).status_code == 200


def measure(app: App, stack: Any, ml_port: int) -> None:
    code, _, took = app.search("the very first search")
    note(f"the first search ever: {code} in {took:.0f} ms")
    up.wait_for("a search that works", lambda: app.search("the very first search")[0] == "ok")
    stack.compose("restart", "ml")
    up.wait_for("the machine learning", lambda: ml_answers(ml_port))
    code, _, took = app.search("a search right after a restart")
    note(f"cold, the model has to load: {code} in {took:.0f} ms")
    check("a cold search answers within the time limit", code, "ok")
    things = (
        "a red car",
        "two dogs",
        "a birthday cake",
        "snow",
        "a bridge at night",
        "my old bicycle",
        "a cat",
        "rain",
    )
    warm = [app.search(t) for t in things]
    check("warm searches work", {c for c, _, _ in warm}, {"ok"})
    times = [t for _, _, t in warm]
    note(f"warm, a new text each time: median {statistics.median(times):.0f} ms, slowest {max(times):.0f} ms")
    again = [app.search(things[0])[2] for _ in range(5)]
    note(f"the same text again (Immich keeps its vector): median {statistics.median(again):.0f} ms")


def run(stack: Any, work: Path, ml_port: int) -> None:
    ours, _ = sign_in(stack, "ours", admin=True)
    partner, partner_id = sign_in(stack, "partner", admin=False)
    our_id = ours.get("/users/me").raise_for_status().json()["id"]

    def only_search(config: dict[str, Any]) -> None:
        for part in ("facialRecognition", "ocr", "duplicateDetection"):
            if part in config["machineLearning"]:
                config["machineLearning"][part]["enabled"] = False

    up.set_config(stack, only_search)
    note(f"model: {ours.get('/system-config').json()['machineLearning']['clip']['modelName']}")
    mine = {kind: upload(ours, "ours", kind, 1000 * n, OURS) for n, kind in enumerate(KINDS)}
    theirs = set(upload(partner, "partner", "sunset", 5000, PARTNERS))
    partner.post("/partners", json={"sharedWithId": our_id}).raise_for_status()
    ours.put(f"/partners/{partner_id}", json={"inTimeline": True}).raise_for_status()
    total = OURS * len(KINDS) + PARTNERS
    took = up.wait_for("the vectors", lambda: stack.one("SELECT count(*) FROM smart_search") == total, 900)
    note(f"{total} pictures have a vector ({stack.one(up.immich.EMBEDDING_TYPE_SQL)}) after {took:.0f} s more")

    def new_key(*permissions: str) -> str:
        made = ours.post("/api-keys", json={"name": "constellation", "permissions": list(permissions)})
        return made.raise_for_status().json()["secret"]

    with stack.admin() as conn:
        for sql in (*up.ROLE_SQL, up.GRANT_SQL):
            conn.execute(sql)
    up.use_role(stack.pg)
    os.environ[up.immich.OWNER_ENV] = our_id
    (work / "data").mkdir()
    up.build(work / "data")
    os.environ.pop(up.immich.OWNER_ENV)  # the web app learns it from the key
    everything = {i for ids in mine.values() for i in ids}

    app = App(work, stack, new_key("asset.view", "user.read", "asset.read"))
    try:
        measure(app, stack, ml_port)

        print("\n=== what comes through", flush=True)
        raw = ours.post("/search/smart", json={"query": "a sunset over the sea", "size": 21}).raise_for_status().json()
        strangers = sum(a["id"] in theirs for a in raw["assets"]["items"])
        check("Immich itself finds mostly the partner's sunsets", strangers > 10)
        check("no similarity in Immich's answer", {"score", "distance"} & set(raw["assets"]["items"][0]), set())
        code, ids, took = app.search("a sunset over the sea", k=5)
        check("5 asked, 5 found, all ours", (code, len(ids), set(ids) <= everything), ("ok", 5, True))
        note(f"{sum(i in mine['sunset'] for i in ids)} of the 5 are sunsets; two rounds took {took:.0f} ms")
        for text, language, kind in (
            ("a chessboard", "en", "chessboard"),
            ("een schaakbord", "nl", "chessboard"),
            ("trees in a forest", "en", "forest"),
        ):
            code, ids, _ = app.search(text, k=5, language=language)
            check(f"a search with language {language} works", code, "ok")
            note(f"{text!r}: {sum(i in mine[kind] for i in ids)} of the first 5 are a {kind}")
        code, ids, _ = app.search("anything")
        check("everything of ours and nothing else", (code, set(ids)), ("ok", everything))

        archived, locked, trashed, primary, inside = mine["sunset"][:5]
        ours.put("/assets", json={"ids": [archived], "visibility": "archive"}).raise_for_status()
        ours.request("DELETE", "/assets", json={"ids": [trashed]}).raise_for_status()
        ours.post("/stacks", json={"assetIds": [primary, inside]}).raise_for_status()
        with stack.admin() as conn:
            conn.execute("UPDATE asset SET visibility = 'locked' WHERE id = %s", (locked,))
        code, ids, _ = app.search("a sunset over the sea")
        gone = {archived, locked, trashed, inside}
        check(
            "the archive, the locked folder, the trash and the inside of a stack are out", set(ids), everything - gone
        )

        print("\n=== what can go wrong", flush=True)
        quiet = App(work, stack, new_key("asset.view", "user.read"))
        check("a key without asset.read", quiet.search("x")[0], "search_not_allowed")
        quiet.close()

        def switch(on: bool) -> None:
            up.set_config(stack, lambda c: c["machineLearning"]["clip"].update(enabled=on))

        switch(False)
        up.wait_for("the setting", lambda: app.search("a new text")[0] != "ok", 30)
        check("smart search switched off in Immich", app.search("a new text")[0], "search_switched_off")
        switch(True)
        up.wait_for("the setting", lambda: app.search("a new text")[0] == "ok", 60)
        limit, smart.TIMEOUT_S = smart.TIMEOUT_S, 3.0
        stack.compose("pause", "ml")
        check("machine learning that hangs", app.search("one more text")[0], "model_timeout")
        stack.compose("unpause", "ml")
        smart.TIMEOUT_S = limit
        stack.compose("stop", "-t", "5", "ml")
        check("no machine learning", app.search("yet another text")[0], "model_unavailable")
        stack.compose("stop", "-t", "10", "server")
        check("no Immich", app.search("yet another text")[0], "immich_unavailable")
    finally:
        app.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("version", choices=SETUPS, nargs="?", default="v4")
    parser.add_argument("--keep", action="store_true", help="leave the containers, volumes and work folder")
    args = parser.parse_args()
    cli.setup_logging()
    logging.getLogger().setLevel(logging.WARNING)
    server, postgres = SETUPS[args.version]
    up.PROJECT = "constellation-smart-test"
    up.refuse_wrong_host()
    ml_port = up.free_port()
    up.COMPOSE = up.COMPOSE.partition("volumes: {{upload")[0].replace(
        "      REDIS_HOSTNAME: redis\n",
        "      REDIS_HOSTNAME: redis\n      IMMICH_MACHINE_LEARNING_URL: http://ml:3003\n",
    ) + ML.replace("{port}", str(ml_port)).lstrip("\n")
    work = Path(tempfile.mkdtemp(prefix="constellation-smart.", dir=Path.home()))
    stack = up.Stack(work)
    stack.tags = {"SERVER_TAG": server, "POSTGRES_TAG": postgres}
    started = time.monotonic()
    try:
        print(f"=== {server} on the processor", flush=True)
        stack.start(server, None)
        run(stack, work, ml_port)
    finally:
        if args.keep:
            print(f"\nkept: compose project {up.PROJECT}, {work}")
        else:
            stack.compose("down", "-v", "--remove-orphans", ok=False)
            shutil.rmtree(work, ignore_errors=True)
    failed = up.failed
    print(f"\n{'all checks passed' if not failed else f'{len(failed)} checks failed: ' + '; '.join(failed)}", end="")
    print(f" in {time.monotonic() - started:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
