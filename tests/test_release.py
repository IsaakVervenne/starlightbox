"""The version in one place, what may become a release, and what the workflows may do."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import constellation_api
import constellation_builder
import constellation_core
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load("release")


def workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def on(name: str) -> dict[str, Any]:
    return workflow(name)[True]  # YAML 1.1 reads the bare key `on` as true


def code(tmp_path: Path, version: str = 'x\n__version__ = "1.2.3"\n', changelog: str = "") -> Path:
    file = tmp_path / release.VERSION_FILE
    file.parent.mkdir(parents=True)
    file.write_text(version)
    (tmp_path / "CHANGELOG.md").write_text(changelog)
    return tmp_path


# --- the version ------------------------------------------------------------------------------------------------------


def test_the_version_is_written_once() -> None:
    now = release.version()
    assert constellation_core.__version__ == constellation_api.__version__ == constellation_builder.__version__ == now
    for part in ("core", "api", "builder"):
        project = tomllib.loads((ROOT / part / "pyproject.toml").read_text())
        assert project["project"]["dynamic"] == ["version"] and "version" not in project["project"]
        assert (ROOT / part / project["tool"]["hatch"]["version"]["path"]).resolve() == ROOT / release.VERSION_FILE
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"] == "0"
    assert "version" not in json.loads((ROOT / "web" / "package.json").read_text())
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text()
    # The page is built from the same line, so the build of the web app must have it.
    assert f"COPY {release.VERSION_FILE} /src/core/src/constellation_core/\n" in dockerfile.split(" AS web\n")[1]
    assert 'org.opencontainers.image.version="$VERSION"' in dockerfile.split(" AS one\n")[1]


def test_the_changelog_is_about_this_version() -> None:
    headings = re.findall(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert headings and headings[0] == release.version()


@pytest.mark.parametrize("line", ["", '__version__ = "1.2"', '__version__ = "1.2.3"\n__version__ = "1.2.4"'])
def test_a_version_that_is_none_is_refused(tmp_path: Path, line: str) -> None:
    with pytest.raises(release.Refused):
        release.version(code(tmp_path, line + "\n"))


# --- a release --------------------------------------------------------------------------------------------------------

LOG = "# Changelog\n\n## 1.2.3 (2027-01-31)\n\n**New**\n\n- a thing\n\n## 1.2.30 (2020-01-01)\n\n- old\n"


def test_the_notes_are_the_part_about_this_version(tmp_path: Path) -> None:
    root = code(tmp_path, changelog=LOG)
    assert release.notes(root) == "**New**\n\n- a thing\n"
    release.check("v1.2.3", root)


@pytest.mark.parametrize("tag", ["v1.2.4", "1.2.3", "v1.2", "v1.2.3-rc.1", "vv1.2.3", "v1.2.30", ""])
def test_a_tag_that_is_not_the_version_is_refused(tmp_path: Path, tag: str) -> None:
    with pytest.raises(release.Refused, match=r"needs the tag v1\.2\.3$"):
        release.check(tag, code(tmp_path, changelog=LOG))


@pytest.mark.parametrize(
    "changelog",
    [
        LOG.replace("(2027-01-31)", "(not released yet)"),
        LOG.replace(" (2027-01-31)", ""),
        LOG.replace("1.2.3 ", "1.2.4 "),
        LOG.replace("**New**\n\n- a thing\n\n", ""),
        LOG + "\n## 1.2.3 (2027-01-31)\n\n- twice\n",
    ],
)
def test_a_version_without_notes_or_a_date_is_refused(tmp_path: Path, changelog: str) -> None:
    with pytest.raises(release.Refused, match=r"CHANGELOG\.md"):
        release.check("v1.2.3", code(tmp_path, changelog=changelog))


@pytest.mark.parametrize(
    ("now", "released", "tags"),
    [
        ("0.1.0", ["v0.1.0"], ["0.1.0", "0.1", "latest"]),
        ("0.2.0", ["v0.1.9", "v0.2.0"], ["0.2.0", "0.2", "latest"]),
        ("0.1.10", ["v0.1.9", "v0.2.0", "v0.1.10"], ["0.1.10", "0.1"]),
        ("0.1.8", ["v0.1.9", "v0.1.8"], ["0.1.8"]),
        ("0.1.1", ["v0.1.0", "nightly", "v9", "v9.9.9-rc.1", "v0.1.1"], ["0.1.1", "0.1", "latest"]),
    ],
)
def test_a_fix_of_an_old_version_does_not_take_the_names_of_a_newer_one(now, released, tags) -> None:
    assert release.image_tags(now, released) == tags


def test_publish_rechecks_the_registry_on_a_retry(monkeypatch) -> None:
    registry = {}
    monkeypatch.setattr(release, "registry_index", registry.get)
    index = b'{"annotations":{"org.opencontainers.image.version":"1.2.3"}}'
    digest = "sha256:" + hashlib.sha256(index).hexdigest()
    assert release.publish_tags("app", "1.2.3", digest) == ["1.2.3", "1.2", "latest"]
    registry["app:1.2.3"] = index
    registry["app:latest"] = index.replace(b"1.2.3", b"2.0.0")
    assert release.publish_tags("app", "1.2.3", digest) == ["1.2.3", "1.2"]
    registry["app:1.2"] = index.replace(b"1.2.3", b"1.2.10")
    assert release.publish_tags("app", "1.2.3", digest) == ["1.2.3"]
    with pytest.raises(release.Refused, match="different image"):
        release.publish_tags("app", "1.2.3", "sha256:changed")


def test_only_a_missing_tag_allows_a_new_push(monkeypatch) -> None:
    def inspect(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stderr=error)

    monkeypatch.setattr(subprocess, "run", inspect)
    error = b"ERROR: app:1.2.3: not found\n"
    assert release.registry_index("app:1.2.3") is None
    error = b"ERROR: connection timed out"
    with pytest.raises(release.Refused, match="cannot check"):
        release.registry_index("app:1.2.3")

    ghcr_403 = (
        b"ERROR: failed to authorize: failed to fetch oauth token: unexpected status from GET request to "
        b"https://ghcr.io/token?scope=repository%3Aowner%2Fstarlightbox%3Apull&service=ghcr.io: 403 Forbidden\n"
    )
    ghcr_denied = (
        b"ERROR: pull access denied, repository does not exist or may require authorization: "
        b"server message: insufficient_scope: authorization failed\n"
    )
    error = ghcr_403
    with pytest.raises(release.NoPackage):
        release.registry_index("ghcr.io/owner/starlightbox:0.1.0")
    for bad in (
        ghcr_denied,
        ghcr_denied.replace(b"insufficient_scope", b"denied"),
        ghcr_403.replace(b"starlightbox", b"other"),
        ghcr_403.replace(b"oauth token", b"anonymous token"),
        b"ERROR: failed to authorize: 401 Unauthorized\n",
    ):
        error = bad
        with pytest.raises(release.Refused, match="cannot check"):
            release.registry_index("ghcr.io/owner/starlightbox:0.1.0")
    error = ghcr_denied
    with pytest.raises(release.Refused, match="cannot check"):
        release.registry_index("127.0.0.1:5000/owner/starlightbox:0.1.0")


def test_only_a_first_release_may_make_the_package(monkeypatch, capsys) -> None:
    def denied(*args):
        raise release.NoPackage("denied")

    monkeypatch.setattr(release, "publish_tags", denied)
    args = ["tags", "ghcr.io/owner/starlightbox", "digest"]
    assert release.main(args) == 1
    for pages in ([], [[{"draft": True}]], [[{"draft": False}]], [[{}]], [[]]):
        monkeypatch.setattr(release, "_run", lambda *_, result=pages: json.dumps(result))
        assert release.main([*args, "--github"]) == (0 if pages == [[]] else 1)
    now = release.version()
    assert capsys.readouterr().out == f"{now} {now.rpartition('.')[0]} latest\n"


def test_environment_must_exist_and_require_a_reviewer(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "me")
    good = {
        "name": "release",
        "can_admins_bypass": False,
        "protection_rules": [
            {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"login": "me"}}]}
        ],
    }
    assert release.environment_problems(good) == []
    assert any("no required reviewer" in p for p in release.environment_problems({**good, "protection_rules": []}))
    assert any("bypass" in p for p in release.environment_problems({**good, "can_admins_bypass": True}))

    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "someone-else")
    assert release.environment_problems(good)
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "me")

    def run_gh(*args, **kwargs):
        return result

    monkeypatch.setattr(subprocess, "run", run_gh)
    result = subprocess.CompletedProcess([], 0, stdout=json.dumps(good), stderr="")
    release.check_environment()
    result = subprocess.CompletedProcess([], 1, stdout="", stderr="gh: Not Found (HTTP 404)")
    with pytest.raises(release.Refused, match="does not exist"):
        release.check_environment()
    result = subprocess.CompletedProcess([], 1, stdout="", stderr="gh: Resource not accessible (HTTP 403)")
    with pytest.raises(release.Refused, match="cannot read"):
        release.check_environment()


def test_an_existing_release_stops_a_rerun(monkeypatch) -> None:
    monkeypatch.setattr(release, "_run", lambda *args: "v1.2.30\nv1.2.3")
    release.unreleased("v1.2.4")
    with pytest.raises(release.Refused, match="already"):
        release.unreleased("v1.2.3")


def test_the_attestations_must_belong_to_the_tested_platform(tmp_path: Path) -> None:
    blobs = tmp_path / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def put(value):
        data = json.dumps(value).encode()
        name = hashlib.sha256(data).hexdigest()
        (blobs / name).write_bytes(data)
        return "sha256:" + name

    def layout(subject, *predicates, reference="tested"):
        layers = [{"digest": put({"predicateType": p})} for p in predicates]
        evidence = {
            "platform": {"architecture": "unknown"},
            "annotations": {"vnd.docker.reference.digest": reference},
            "digest": put({"layers": layers} | ({"subject": {"digest": subject}} if subject else {})),
        }
        image = {"platform": {"os": "linux", "architecture": "arm64"}, "digest": "tested"}
        return put({"manifests": [image, evidence]})

    kinds = ("https://spdx.dev/Document", "https://slsa.dev/provenance/v1")
    digest = layout("tested", *kinds)
    release.check_layout(tmp_path, "arm64", digest)
    release.check_layout(tmp_path, "arm64", layout(None, *kinds))  # BuildKit on GitHub's machines writes no subject
    for bad in (
        layout("another", *kinds),
        layout("tested", *kinds, reference="another"),
        layout(None, *kinds, reference="another"),
        layout("tested", kinds[0]),
        layout("tested", kinds[1]),
    ):
        with pytest.raises(release.Refused):
            release.check_layout(tmp_path, "arm64", bad)
    with pytest.raises(release.Refused):
        release.check_layout(tmp_path, "amd64", digest)
    (blobs / digest[7:]).write_bytes(b"{}")
    with pytest.raises(release.Refused, match="wrong contents"):
        release.check_layout(tmp_path, "arm64", digest)


def test_an_image_of_other_code_is_refused() -> None:
    names = ("version", "revision")
    labels = {f"org.opencontainers.image.{k}": v for k, v in zip(names, ("1.2.3", "abc"), strict=True)}
    files = [*release.LICENCES]
    assert release.image_problems(labels, "1.2.3", files, "1.2.3", "abc") == []
    assert len(release.image_problems(labels, "1.2.3", files, "1.2.4", "abc")) == 2
    assert len(release.image_problems(labels, "1.2.3", files, "1.2.3", "abd")) == 1
    assert len(release.image_problems({}, "1.2.3", [], "1.2.3", "abc")) == 2 + 3
    assert any("psycopg" in p for p in release.image_problems(labels, "1.2.3", files, "1.2.3", "abc", pq_impl="binary"))
    assert any(
        "libpq5" in p
        for p in release.image_problems(labels, "1.2.3", files, "1.2.3", "abc", missing_copyrights=["libpq5"])
    )


# --- the workflows ----------------------------------------------------------------------------------------------------


def test_only_the_job_that_the_owner_approves_can_publish() -> None:
    jobs = workflow("release.yml")["jobs"]
    writes = {
        name: perms
        for name, job in jobs.items()
        if (perms := job.get("permissions")) and any(level != "read" for level in perms.values())
    }
    assert list(writes) == ["publish"]
    assert jobs["check"]["permissions"] == {"contents": "read", "actions": "read"}
    assert "github.actor == github.repository_owner" in jobs["check"]["if"]
    assert any("release.py environment" in step.get("run", "") for step in jobs["check"]["steps"])
    publish = jobs["publish"]
    assert publish["environment"] == "release"
    assert publish["if"] == "github.event_name == 'push' && github.triggering_actor == github.repository_owner"
    # After the tests of both images, and it only sends what they tested.
    assert set(publish["needs"]) == {"check", "build"} and jobs["build"]["needs"] == "check"
    assert set(on("release.yml")) == {"push", "workflow_dispatch"} and on("release.yml")["push"] == {"tags": ["v*"]}
    for name, job in jobs.items():
        text = yaml.safe_dump(job)
        assert ("docker login" in text or "imagetools create" in text or "--push" in text) == (name == "publish")
        assert ("docker buildx build" in text or "docker build " in text) == (name == "build")
    kinds = {(m["arch"], m["runner"]) for m in jobs["build"]["strategy"]["matrix"]["include"]}
    assert kinds == {("amd64", "ubuntu-26.04"), ("arm64", "ubuntu-26.04-arm")}
    assert any("release.py layout" in step.get("run", "") for step in jobs["build"]["steps"])
    send = next(step for step in publish["steps"] if step.get("id") == "publish")
    for arch, _ in kinds:
        assert send["env"][arch.upper()] == "${{ needs.build.outputs." + arch + " }}"
    assert send["run"].index("release.py layout") < send["run"].index("imagetools create")
    assert 'release.py tags "$IMAGE" "$expected" --github' in send["run"]
    script = "\n".join(step.get("run", "") for step in publish["steps"])
    assert script.index("/approvals") < script.index("docker login")
    assert "flags=(--draft)" in script and "sha256sum --check" in script
    assert any("third_party.py check --wheels" in step.get("run", "") for step in jobs["build"]["steps"])
    assert any('check "$GITHUB_REF_NAME" --github' in step.get("run", "") for step in publish["steps"])


def test_a_release_has_the_two_files_of_the_installation() -> None:
    text = "\n".join(step.get("run", "") for step in workflow("release.yml")["jobs"]["publish"]["steps"])
    (command,) = re.findall(r"gh release create (?:.*\\\n)*.*", text)
    files = re.findall(r"deploy/\S+", command)
    # Everything somebody has to put next to Immich's own file; the README there is for reading.
    folder = ROOT / "deploy" / "immich"
    assert sorted(files) == sorted(f"deploy/immich/{p.name}" for p in folder.iterdir() if p.suffix != ".md")


def test_the_docs_install_the_newest_release_of_this_version() -> None:
    names = tomllib.loads((ROOT / "docs" / "names.toml").read_text(encoding="utf-8"))
    # The files of `main` can ask for an image that is not there yet.
    address = f"{names['repository']}/releases/latest/download/"
    page = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
    files = {"docker-compose.override.yml", "starlightbox.env.example"}
    assert set(re.findall(rf"^curl .*{re.escape(address)}(\S+)$", page, re.M)) == files
    assert not re.search(r"raw\.githubusercontent|/blob/|/raw/", page)
    assert names["tag"] == release.version().rpartition(".")[0]


def test_an_image_is_kept_only_after_its_test() -> None:
    steps = [step.get("uses", step.get("run", "")) for step in workflow("release.yml")["jobs"]["build"]["steps"]]
    (test,) = [i for i, s in enumerate(steps) if "deploy/test-one-container.py" in s]
    (layout,) = [i for i, s in enumerate(steps) if "release.py layout" in s]
    (keep,) = [i for i, s in enumerate(steps) if s.startswith("actions/upload-artifact@")]
    assert test < layout < keep
    assert not any(
        "continue-on-error" in s or "always()" in str(s) for s in workflow("release.yml")["jobs"]["build"]["steps"]
    )


def test_the_nightly_test_uses_the_oldest_and_newest_immich_and_a_pull_request_the_supported_ones() -> None:
    test = workflow("immich.yml")["jobs"]["test"]
    pull_request, night = re.findall(r"'(\[.*?\])'", test["strategy"]["matrix"]["immich"])
    assert json.loads(night) == ["v3.3.4", "latest"]
    assert json.loads(pull_request) == ["v3.4.3", "v4.0.1"]
    newest = next(step for step in test["steps"] if step.get("id") == "newest")
    assert "gh api repos/immich-app/immich/releases/latest" in newest["run"]
    assert "api.github.com" not in newest["run"]
    assert newest["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "schedule" in on("immich.yml")
    paths = on("immich.yml")["pull_request"]["paths"]
    assert {"api/**", "builder/**", "core/**", "deploy/**"} <= set(paths)


def test_a_failed_pull_cannot_change_which_version_we_upgrade_from(tmp_path: Path) -> None:
    steps = workflow("immich.yml")["jobs"]["update"]["steps"]
    previous = next(step for step in steps if step.get("id") == "previous")
    for name, script in {
        "gh": "printf 'v0.1.9\\nv0.1.10\\n'",
        "docker": 'echo "$@" >> "$CALLS"; exit 42',
        "git": 'echo "$@" >> "$CALLS"',
    }.items():
        tool = tmp_path / name
        tool.write_text("#!/bin/bash\n" + script)
        tool.chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "Sample/App"}
    env |= {"CALLS": str(tmp_path / "calls"), "GITHUB_OUTPUT": str(tmp_path / "out")}
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", previous["run"]], env=env)
    assert done.returncode == 42
    assert (tmp_path / "calls").read_text().splitlines() == ["pull --quiet ghcr.io/sample/app:0.1.10"]


FAKE_GH = """#!/usr/bin/env bash
case "$1 $2" in
  'api repos/sample/app/issues?'*) cat "$ISSUES" ;;
  'api repos/immich-app/immich/releases/latest') echo v9.9.9 ;;
  'api repos/sample/app/issues/12')
    [[ "$3" == -X && "$4" == PATCH ]] || exit 1
    echo 'issue edit 12' >> "$CALLS"
    echo "$6" > "$BODY" ;;
  'issue create' | 'issue close')
    echo "$1 $2 $3" >> "$CALLS"
    echo "${@: -1}" > "$BODY" ;;
  *) exit 1 ;;
esac
"""


@pytest.mark.parametrize(
    ("results", "open_issue", "calls"),
    [
        ("success success", False, []),
        ("success success", True, ["issue close 12"]),
        ("failure success", False, ["issue create --title"]),
        ("failure success", True, ["issue edit 12"]),
        ("success failure", True, ["issue edit 12"]),
        ("cancelled success", True, []),
        ("failure cancelled", True, []),
        ("skipped skipped", False, []),
    ],
)
def test_the_nightly_test_keeps_one_issue(tmp_path: Path, results: str, open_issue: bool, calls: list[str]) -> None:
    [step] = workflow("immich.yml")["jobs"]["report"]["steps"]
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    issue = {"title": step["env"]["TITLE"], "user": {"login": "github-actions[bot]"}}
    others = [
        {**issue, "number": 5, "user": {"login": "someone"}},
        {**issue, "number": 6, "pull_request": {}},
        {**issue, "number": 7, "title": "Something else"},
    ]
    (tmp_path / "issues").write_text(json.dumps([others, [{**issue, "number": 12}] * open_issue]))
    (tmp_path / "calls").touch()
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "TITLE": step["env"]["TITLE"], "RESULTS": results}
    env["GH_REPO"] = "sample/app"
    env |= {"RUN": "https://example.com/run/1"} | {n.upper(): str(tmp_path / n) for n in ("calls", "issues", "body")}
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], env=env, check=True)
    said = (tmp_path / "calls").read_text().splitlines()
    assert said == calls
    if calls and "close" not in calls[0]:
        body = (tmp_path / "body").read_text()
        assert "https://example.com/run/1" in body and "v9.9.9" in body and "\n  " not in body


def test_new_versions_come_grouped_and_not_on_their_first_day() -> None:
    updates = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())["updates"]
    where = {u["package-ecosystem"]: u["directory"] for u in updates}
    assert where == {"github-actions": "/", "uv": "/", "npm": "/web", "docker": "/deploy"}
    for update in updates:
        assert update["schedule"] == {"interval": "monthly"} and update["cooldown"]["default-days"] >= 7
        assert [g["patterns"] for g in update["groups"].values()] == [["*"]]
        folder = ROOT / update["directory"].strip("/")
        needs = {"github-actions": ".github/workflows", "uv": "uv.lock", "npm": "package-lock.json"}
        assert (folder / needs.get(update["package-ecosystem"], "Dockerfile")).exists()
