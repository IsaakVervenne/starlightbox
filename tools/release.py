#!/usr/bin/env python3
"""What a release needs to know. .github/workflows/release.yml runs it; docs/releasing.md says how a release goes.

    python3 tools/release.py version            # of the code
    python3 tools/release.py check v0.1.0       # may this tag become a release of this code?
    python3 tools/release.py environment        # is the GitHub `release` environment guarded?
    python3 tools/release.py notes              # what CHANGELOG.md says about this version
    python3 tools/release.py tags IMAGE DIGEST  # which names may be pushed to the registry now?
    python3 tools/release.py image <image>      # is this image made of this code?

The version is one line in core/src/constellation_core/__init__.py. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = "core/src/constellation_core/__init__.py"
#: What the image must hold for the people who get it.
LICENCES = ("LICENSE", "NOTICE", "THIRD_PARTY.md")
ENVIRONMENT = "release"
_NUMBER = r"(?:0|[1-9]\d*)"
VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}")


class Refused(Exception):
    """This cannot be released; the message says why."""


def version(root: Path = ROOT) -> str:
    found = re.findall(r'^__version__ = "([^"]*)"$', (root / VERSION_FILE).read_text(encoding="utf-8"), re.M)
    if len(found) != 1 or not VERSION.fullmatch(found[0]):
        raise Refused(f"{VERSION_FILE} must have one line with a version like 0.1.0")
    return found[0]


def notes(root: Path = ROOT) -> str:
    """The part of CHANGELOG.md about this version. Its heading needs a date: ``## 0.1.0 (2027-01-31)``."""
    now = version(root)
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    parts = re.findall(rf"^## {re.escape(now)}(?: ([^\n]*))?\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if len(parts) != 1:
        raise Refused(f"CHANGELOG.md must have one heading for {now}")
    [(date, body)] = parts
    if not re.fullmatch(r"\(\d{4}-\d{2}-\d{2}\)", date):
        raise Refused(f"the heading of {now} in CHANGELOG.md must end with the date of the release, as (2027-01-31)")
    if not body.strip():
        raise Refused(f"CHANGELOG.md says nothing about {now}")
    return body.strip() + "\n"


def check(tag: str, root: Path = ROOT) -> None:
    now = version(root)
    if tag != f"v{now}":
        raise Refused(f"the tag is {tag}, but the version in the code is {now}, which needs the tag v{now}")
    notes(root)


def _numbers(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in text.split("."))


def image_tags(now: str, versions: list[str]) -> list[str]:
    """``0.1.0``, then ``0.1`` and ``latest`` unless a newer version has them: a fix of an old version must not give
    everybody the old version back."""
    released = [_numbers(t[1:]) for t in versions if t[:1] == "v" and VERSION.fullmatch(t[1:])]
    this = _numbers(now)
    out = [now]
    if this >= max((v for v in released if v[:2] == this[:2]), default=this):
        out.append(f"{this[0]}.{this[1]}")
    if this >= max(released, default=this):
        out.append("latest")
    return out


def image_problems(
    labels: dict[str, str],
    inside: str,
    files: list[str],
    now: str,
    revision: str,
    *,
    pq_impl: str = "python",
    missing_copyrights: list[str] = (),
) -> list[str]:
    """What is wrong with an image: its labels, the version its code says, its licences, and Debian libpq5."""
    wanted = {"org.opencontainers.image.version": now, "org.opencontainers.image.revision": revision}
    found = [f"{k} is {labels.get(k)!r} and not {v!r}" for k, v in wanted.items() if labels.get(k) != v]
    if inside != now:
        found.append(f"the code in it says version {inside!r} and not {now!r}")
    found += [f"it has no {name}" for name in LICENCES if name not in files]
    if pq_impl != "python":
        found.append(f"psycopg uses {pq_impl!r} instead of pure Python with Debian libpq5")
    if missing_copyrights:
        found.append(f"Debian packages without /usr/share/doc/*/copyright: {', '.join(missing_copyrights)}")
    return found


def environment_problems(data: dict[str, Any], name: str = ENVIRONMENT) -> list[str]:
    """What is missing from a GitHub environment's protection rules so approval cannot fail open."""
    rules = data.get("protection_rules") or []
    reviewers = [r for rule in rules if rule.get("type") == "required_reviewers" for r in rule.get("reviewers") or ()]
    found = []
    if data.get("name") != name:
        found.append(f"expected the GitHub environment {name!r}")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
    if not any(
        r.get("type") == "User" and (login := (r.get("reviewer") or {}).get("login")) and (not owner or login == owner)
        for r in reviewers
    ):
        found.append(f"the GitHub environment {name!r} has no required reviewer (see docs/releasing.md)")
    if data.get("can_admins_bypass", False) is not False:
        found.append(
            f"the GitHub environment {name!r} allows administrators to bypass approval (see docs/releasing.md)"
        )
    return found


def _run(*command: str) -> str:
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def check_environment(name: str = ENVIRONMENT) -> None:
    """Stop if the approval environment does not exist, has no required reviewer, or lets admins bypass."""
    done = subprocess.run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/environments/{name}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        if "404" in detail or "Not Found" in detail:
            raise Refused(
                f"the GitHub environment {name!r} does not exist: create it with a required reviewer first "
                "(docs/releasing.md)"
            )
        first = detail.splitlines()[0] if detail else "unknown error"
        raise Refused(f"cannot read the GitHub environment {name!r} ({first})")
    try:
        data = json.loads(done.stdout)
    except ValueError as why:
        raise Refused(f"cannot parse GitHub environment {name!r}: {why}") from None
    if problems := environment_problems(data, name):
        raise Refused("; ".join(problems))


def unreleased(tag: str) -> None:
    # A failed lookup must stop the release too. A draft can be left by a failed upload of the installation files.
    tags = _run("gh", "api", "--paginate", "repos/{owner}/{repo}/releases?per_page=100", "--jq", ".[].tag_name")
    if tag in tags.splitlines():
        raise Refused(f"{tag} already has a release or a draft")


def first_release() -> bool:
    # A previous draft can already have an image. Finish it before starting a different release.
    pages = json.loads(_run("gh", "api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100"))
    if not pages or not all(isinstance(page, list) for page in pages):
        raise Refused("cannot determine release history")
    if any(item.get("draft") is not False for page in pages for item in page):
        raise Refused("check the existing draft before publishing")
    return not any(pages)


def _is_missing_ghcr_package(image: str, stderr: str) -> bool:
    """GHCR answers a pull of a package that does not exist yet by refusing the token for this exact repository."""
    if not image.startswith("ghcr.io/"):
        return False
    repo = image.removeprefix("ghcr.io/").split("@", 1)[0].split(":", 1)[0]
    scope = quote(f"repository:{repo}:pull", safe="")
    # containerd remotes/docker/authorizer.go (doBearerAuth -> FetchToken) and resolver.go (ErrInvalidAuthorization).
    return stderr == (
        "ERROR: failed to authorize: failed to fetch oauth token: unexpected status from GET request to "
        f"https://ghcr.io/token?scope={scope}&service=ghcr.io: 403 Forbidden"
    )


class NoPackage(Refused):
    """The package does not exist, or this token may not read it: GHCR says the same for both."""


def registry_index(image: str) -> bytes | None:
    result = subprocess.run(["docker", "buildx", "imagetools", "inspect", "--raw", image], capture_output=True)
    if result.returncode == 0:
        return result.stdout
    stderr = result.stderr.decode(errors="replace").strip()
    if stderr == f"ERROR: {image}: not found":
        return None
    if _is_missing_ghcr_package(image, stderr):
        raise NoPackage(f"GHCR refuses to show {image}; without a release that means there is no package yet")
    raise Refused(f"cannot check {image}: {stderr}")


def publish_tags(image: str, now: str, digest: str) -> list[str]:
    """A rerun of publish can follow a newer release. Read the registry again after approval."""
    existing = registry_index(f"{image}:{now}")
    if existing is not None and f"sha256:{hashlib.sha256(existing).hexdigest()}" != digest:
        raise Refused(f"{image}:{now} already names a different image")
    versions = []
    for name in (now.rpartition(".")[0], "latest"):
        raw = registry_index(f"{image}:{name}")
        if raw is not None:
            current = json.loads(raw).get("annotations", {}).get("org.opencontainers.image.version", "")
            if not VERSION.fullmatch(current):
                raise Refused(f"cannot tell which version {image}:{name} names")
            versions.append(f"v{current}")
    return image_tags(now, versions)


def check_layout(folder: Path, arch: str, tested: str) -> None:
    """Bind the downloaded files to the digest recorded before the test, including both attestations."""

    def blob(digest: str) -> dict:
        if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
            raise Refused(f"missing or invalid digest for {arch}")
        data = (folder / "blobs" / "sha256" / digest[7:]).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest[7:]:
            raise Refused(f"{arch}: wrong contents for {digest}")
        return json.loads(data)

    manifests = blob(tested)["manifests"]
    images = [m for m in manifests if m["platform"]["architecture"] == arch and m["platform"]["os"] == "linux"]
    if len(images) != 1 or len(manifests) != 2:
        raise Refused(f"expected one linux/{arch} image and its attestations")
    image = images[0]["digest"]
    other = next(m for m in manifests if m != images[0])
    attestation = blob(other["digest"])
    # The index names the image, and the digest of the index is the one that was tested. Newer versions of BuildKit name
    # the image in the attestations themselves too; the one on GitHub's machines does not.
    named = {other["annotations"]["vnd.docker.reference.digest"]}
    if "subject" in attestation:
        named.add(attestation["subject"]["digest"])
    if named != {image}:
        raise Refused(f"attestations belong to another image for {arch}")
    kinds = {blob(layer["digest"])["predicateType"] for layer in attestation["layers"]}
    if "https://spdx.dev/Document" not in kinds or not any(k.startswith("https://slsa.dev/provenance/") for k in kinds):
        raise Refused(f"missing SBOM or provenance for {arch}")


def look_at_image(image: str) -> None:
    code = (
        "import json, subprocess, constellation_core as c, psycopg.pq as pq; "
        "pkgs = subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\\n'], text=True).splitlines(); "
        "from pathlib import Path; "
        "missing = [p for p in pkgs if not (f := Path(f'/usr/share/doc/{p}/copyright')).is_file() or "
        "not f.read_bytes().strip()]; "
        "files = [f.name for f in Path('/app/licences').iterdir() if f.is_file() and f.read_bytes().strip()]; "
        "print(json.dumps([c.__version__, files, pq.__impl__, missing]))"
    )
    labels = json.loads(_run("docker", "image", "inspect", "-f", "{{json .Config.Labels}}", image)) or {}
    # --pull never: this must look at the image that is here, and never at one from a registry.
    said = _run(
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "python", image, "-c", code
    )
    inside, files, pq_impl, missing_copyrights = json.loads(said)
    found = image_problems(
        labels,
        inside,
        files,
        version(),
        _run("git", "rev-parse", "HEAD"),
        pq_impl=pq_impl,
        missing_copyrights=missing_copyrights,
    )
    if found:
        raise Refused("; ".join(found))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("version", "notes", "environment"):
        commands.add_parser(name)
    tags = commands.add_parser("tags")
    tags.add_argument("image")
    tags.add_argument("digest")
    tags.add_argument("--github", action="store_true")
    verify = commands.add_parser("check")
    verify.add_argument("tag")
    verify.add_argument("--github", action="store_true")
    layout = commands.add_parser("layout")
    layout.add_argument("folder", type=Path)
    layout.add_argument("arch")
    layout.add_argument("digest")
    commands.add_parser("image").add_argument("image")
    args = parser.parse_args(argv)
    try:
        if args.command == "version":
            print(version())
        elif args.command == "notes":
            print(notes(), end="")
        elif args.command == "environment":
            check_environment()
        elif args.command == "tags":
            first = args.github and first_release()
            try:
                print(" ".join(publish_tags(args.image, version(), args.digest)))
            except NoPackage:
                # Without any release there is nothing to replace, and a token without rights cannot push either.
                if not first:
                    raise
                print(" ".join(image_tags(version(), [])))
        elif args.command == "layout":
            check_layout(args.folder, args.arch, args.digest)
        elif args.command == "check":
            check(args.tag)
            if args.github:
                check_environment()
                unreleased(args.tag)
        else:
            look_at_image(args.image)
    except Refused as why:
        print(f"release: {why}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
