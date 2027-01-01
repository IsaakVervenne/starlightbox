"""deploy/: the promises of the container files that a later edit could break without anything failing.

Read as text, without Docker. ``deploy/test-one-container.py`` starts the real thing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"

OVERRIDE_TEXT = (DEPLOY / "immich" / "docker-compose.override.yml").read_text()
OVERRIDE: dict[str, Any] = yaml.safe_load(OVERRIDE_TEXT)
ONE, SETUP = (OVERRIDE["services"][name] for name in ("starlightbox", "starlightbox-setup"))
EXAMPLE = (DEPLOY / "immich" / "starlightbox.env.example").read_text()


def test_the_one_container_has_no_rights_and_one_volume() -> None:
    for service in (ONE, SETUP):
        assert service["cap_drop"] == ["ALL"] and "cap_add" not in service and "privileged" not in service
        assert service["security_opt"] == ["no-new-privileges:true"] and service["read_only"] is True
        assert "user" not in service and "docker.sock" not in str(service)
    assert ONE["volumes"] == ["starlightbox:/data"] and "volumes" not in SETUP and "ports" not in SETUP
    one = (DEPLOY / "Dockerfile").read_text().split(" AS one\n")[1]
    assert "\nUSER 10001:10001\n" in one and 'ENTRYPOINT ["starlightbox"]' in one


def test_the_one_container_is_for_this_computer_only_until_somebody_says_so() -> None:
    assert ONE["ports"] == ["${STARLIGHTBOX_ADDRESS:-${CONSTELLATION_ADDRESS:-127.0.0.1}}:2290:2290"]


def test_our_image_comes_by_itself_and_does_not_stop_an_immich_update() -> None:
    # `docker compose pull` fails on an image that no registry has, and `&& docker compose up -d` then never runs. So
    # the default is the published one, and no policy keeps Compose from getting it.
    assert "pull_policy" not in ONE and "pull_policy" not in SETUP
    assert re.fullmatch(
        r"\$\{STARLIGHTBOX_IMAGE:-\$\{CONSTELLATION_IMAGE:-ghcr\.io/[\w.-]+/[\w.-]+:[\w.-]+\}\}", ONE["image"]
    )


def test_only_the_setup_container_gets_immichs_own_password() -> None:
    assert "DB_PASSWORD" in SETUP["environment"] and SETUP["profiles"] and SETUP["restart"] == "no"
    assert "DB_PASSWORD" not in ONE["environment"] and ONE["env_file"] == SETUP["env_file"] == ["starlightbox.env"]
    where = {k: v for k, v in ONE["environment"].items() if k.startswith("PG")}
    assert where and where.items() <= SETUP["environment"].items()


def test_the_image_comes_from_one_variable() -> None:
    assert ONE["image"] == SETUP["image"] and ONE["image"].startswith("${STARLIGHTBOX_IMAGE:-")
    assert len(re.findall(r"\$\{STARLIGHTBOX_IMAGE", OVERRIDE_TEXT)) == 1


def test_the_example_has_three_empty_values_and_names_only_real_settings() -> None:
    three = re.findall(r"^(\w+)=(.*)$", EXAMPLE, re.M)
    names = ["STARLIGHTBOX_IMMICH_API_KEY", "STARLIGHTBOX_PASSWORD", "STARLIGHTBOX_DB_PASSWORD"]
    assert three == [(name, "''") for name in names]
    code = "".join(p.read_text() for d in ("api", "builder", "core") for p in (ROOT / d / "src").rglob("*.py"))
    for name in names + re.findall(r"^#(STARLIGHTBOX_\w+)=", EXAMPLE, re.M):
        assert f'"{name}"' in code, name
