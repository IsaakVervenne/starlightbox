"""What this repository promises about itself: nobody's private files in it, the licences up to date, a careful CI."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
#: Never looked into: made by tools, and ignored by git.
MADE = frozenset({".git", ".venv", "node_modules", "dist", "__pycache__", ".pytest_cache", ".ruff_cache", ".cache"})
#: Folders with somebody's photos or maps in a working copy; .gitignore keeps them out too.
PRIVATE = frozenset({"data", "snapshots", "cells"})


def private_path(path: str) -> str | None:
    """Why this file must not be in the repository, or None when it may."""
    parts = PurePosixPath(path).parts
    if re.fullmatch(r"\.env(\..+)?|.*\.env", parts[-1]) and parts[-1] != ".env.example":
        return "an env file, which holds secrets"
    return "in a folder with private data" if PRIVATE.intersection(parts[:-1]) else None


def _tool():
    spec = importlib.util.spec_from_file_location("third_party", ROOT / "tools" / "third_party.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_rule_for_private_files_knows_them() -> None:
    allowed = [".env.example", "deploy/immich/starlightbox.env.example", "docs/data.md", "web/src/main.jsx"]
    refused = [".env", "deploy/.env.local", "api.env", "data/x.npy", "web/public/cells/1.webp", "snapshots/v1/a.bin"]
    assert [p for p in allowed if private_path(p)] == []
    assert [p for p in refused if not private_path(p)] == []


def test_no_secret_or_private_file_is_here() -> None:
    files = (p.relative_to(ROOT) for p in ROOT.rglob("*") if not MADE.intersection(p.relative_to(ROOT).parts))
    assert [str(p) for p in files if private_path(p.as_posix())] == []


def test_third_party_md_names_what_the_lockfiles_name() -> None:
    assert _tool().differences(ROOT, (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")) == []


def test_a_changed_dependency_shows() -> None:
    tool = _tool()
    text = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
    (react,) = re.findall(r"^\| react \| (\S+) \|", text, re.M)
    changed = text.replace(f"| react | {react} |", "| react | 1.0.0 |")
    assert tool.differences(ROOT, changed) == [
        f"Web app: react {react} MIT is missing",
        "Web app: react 1.0.0 MIT is not used any more",
    ]
    assert "starlette" in tool.differences(ROOT, re.sub(r"\| starlette .*\n", "", text))[0]
    assert "Container images" in tool.differences(ROOT, text.replace("`node:", "`deno:"))[0]


def test_a_missing_licence_text_or_architecture_fails() -> None:
    tool = _tool()
    text = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
    # Missing licence text in the table fails.
    broken_text = text.replace("| yes |", "| **no** |", 1)
    assert any("has no licence text" in msg for msg in tool.differences(ROOT, broken_text))
    # Missing coverage for arm64 fails.
    no_arm64 = text.replace("amd64, arm64", "amd64")
    assert any("missing coverage for arm64" in msg for msg in tool.differences(ROOT, no_arm64))
    # A stale package in the bundled table fails.
    stale = text.replace("| numpy | OpenBLAS", "| psycopg-binary | OpenBLAS", 1)
    assert any("not in Python packages" in msg for msg in tool.differences(ROOT, stale))
    # Inspecting a real wheel zip catches a bundled library whose licence text is missing, and an unknown library.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo.libs/libpq-deadbeef.so.5", b"")
        zf.writestr("demo-1.0.dist-info/LICENSE", "MIT License\n")
    with pytest.raises(tool.Unknown, match="licence text"):
        tool.bundled_in_wheel("demo", buf.getvalue())
    buf_ok = io.BytesIO()
    with zipfile.ZipFile(buf_ok, "w") as zf:
        zf.writestr("demo.libs/libpq-deadbeef.so.5", b"")
        zf.writestr("demo-1.0.dist-info/LICENSE", "PostgreSQL License\n")
    with pytest.raises(tool.Unknown, match="licence text"):
        tool.bundled_in_wheel("demo", buf_ok.getvalue())
    tool.LICENCE_HASHES["demo"] = hashlib.sha256(b"PostgreSQL License\n").hexdigest()
    assert tool.bundled_in_wheel("demo", buf_ok.getvalue()) == [("PostgreSQL", "PostgreSQL", True)]
    buf_unknown = io.BytesIO()
    with zipfile.ZipFile(buf_unknown, "w") as zf:
        zf.writestr("demo.libs/libmystery-deadbeef.so.1", b"")
    with pytest.raises(tool.Unknown, match="libmystery"):
        tool.bundled_in_wheel("demo", buf_unknown.getvalue())


def test_the_licence_is_the_same_everywhere() -> None:
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").lstrip().startswith("GNU AFFERO GENERAL PUBLIC LICENSE")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert project["license"] == package["license"] == "AGPL-3.0-only"


#: The machines of GitHub that a job may use. On a self-hosted one the code of a pull request would run next to that
#: machine's other work.
MACHINES = frozenset({"ubuntu-latest", "ubuntu-26.04", "ubuntu-26.04-arm"})
#: The jobs that may write, and what. No pull request can start either.
WRITERS = {
    ("immich.yml", "report"): {"issues": "write"},
    ("release.yml", "publish"): {
        "contents": "write",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
        "actions": "read",
    },
}


def test_ci_can_only_read_except_for_two_jobs() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert workflows
    writers = {}
    for path in workflows:
        text = path.read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        assert workflow["permissions"] == {"contents": "read"}, path.name
        assert "secrets" not in text and "pull_request_target" not in text and "workflow_run" not in text, path.name
        for name, job in workflow["jobs"].items():
            machines = [m["runner"] for m in job.get("strategy", {}).get("matrix", {}).get("include", [])]
            assert set(machines or [job["runs-on"]]) <= MACHINES, (path.name, name)
            if perms := job.get("permissions"):
                if any(level != "read" for level in perms.values()):
                    writers[path.name, name] = perms
                else:
                    assert set(perms) <= {"contents", "actions"}, (path.name, name, perms)
        # A tag can be moved to other code, a commit cannot.
        used = re.findall(r"uses:\s*(\S+)", text)
        assert all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", action) for action in used), path.name
        assert len(used) == len(re.findall(r"uses:\s*\S+ # v\d+\.\d+\.\d+$", text, re.M)), path.name
    assert writers == WRITERS


def test_one_action_has_one_version_everywhere() -> None:
    texts = [p.read_text(encoding="utf-8") for p in (ROOT / ".github" / "workflows").glob("*.y*ml")]
    used = dict.fromkeys(re.findall(r"uses:\s*(\S+)@(\S+ # \S+)", "\n".join(texts)))
    assert len({name for name, _ in used}) == len(used)
