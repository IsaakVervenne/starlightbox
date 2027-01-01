"""The documentation against the code: a command, setting, file, message or link in it that does not exist fails here.

Text between “these quotes” is a text of the app, word for word. A text with a part that changes (a number, a name) is
quoted up to or from that part.
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest
import yaml
from constellation_core import APP_NAME

ROOT = Path(__file__).resolve().parents[1]
#: For the people who use the app. docs/releasing.md, the decisions and the formats are for who works on it.
PAGES = sorted(
    [ROOT / name for name in ("README.md", "SECURITY.md", "CONTRIBUTING.md", "deploy/immich/README.md")]
    + [p for p in (ROOT / "docs").glob("*.md") if p.name != "releasing.md"]
)
NAMES = tomllib.loads((ROOT / "docs" / "names.toml").read_text(encoding="utf-8"))
OVERRIDE = (ROOT / "deploy" / "immich" / "docker-compose.override.yml").read_text(encoding="utf-8")
EXAMPLE = (ROOT / "deploy" / "immich" / "starlightbox.env.example").read_text(encoding="utf-8")
CODE = {p: p.read_text(encoding="utf-8") for d in ("api", "builder", "core") for p in (ROOT / d / "src").rglob("*.py")}
ENGLISH = (ROOT / "web" / "src" / "lib" / "i18n" / "en.js").read_text(encoding="utf-8")

#: Of Immich's own compose file, and of Docker.
IMMICH_SERVICES = {"database", "immich-server"}
IMMICH_SETTINGS = {"DB_HOSTNAME", "DB_PORT", "DB_DATABASE_NAME", "DB_USERNAME", "DB_PASSWORD"}
COMPOSE_OPTIONS = {"--no-deps"}

each_page = pytest.mark.parametrize("page", PAGES, ids=lambda p: p.relative_to(ROOT).as_posix())


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# --- what there is ----------------------------------------------------------------------------------------------------


def python_texts() -> list[str]:
    """Every text in the code. A part that is filled in becomes a NUL, except the name and a constant of that file."""
    out = []
    for source in CODE.values():
        tree = ast.parse(source)
        fixed = {
            target.id: str(node.value.value)
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        # A docstring is for who reads the code; the app never says it.
        notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        for node in ast.walk(tree):
            if id(node) in notes:
                continue
            if isinstance(node, ast.JoinedStr):
                out.append("".join(_part(v, {**fixed, "APP_NAME": APP_NAME}) for v in node.values))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.append(node.value)
    return out


def _part(value: ast.expr, fixed: dict[str, str]) -> str:
    if isinstance(value, ast.Constant):
        return str(value.value)
    known = isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name)
    return fixed.get(value.value.id, "\0") if known else "\0"


def web_texts() -> list[str]:
    found = re.findall(r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)\"""", ENGLISH)
    texts = [(a or b).replace("\\'", "'").replace('\\"', '"') for a, b in found]
    return [re.sub(r"\{\w+\}", "\0", text.replace("{app}", APP_NAME)) for text in texts]


PYTHON_TEXTS = python_texts()
TEXTS = [flat(text) for text in PYTHON_TEXTS + web_texts()]
FLAT_TEXTS = "\n".join(TEXTS)


def anchors(page: Path) -> set[str]:
    """The names GitHub gives the headings."""
    text = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
    titles = re.findall(r"^#+ (.+)$", text, re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-") for title in titles}


def commands(text: str) -> list[str]:
    """Each line of the bash blocks and each piece of code in a sentence that is a command."""
    blocks = [line.strip() for block in re.findall(r"```bash\n(.*?)```", text, re.S) for line in block.splitlines()]
    inline = [flat(code) for code in re.findall(r"(?<!`)`([^`]+)`(?!`)", text)]
    return [c for c in blocks if c] + [c for c in inline if re.match(r"docker |starlightbox(?:-setup)? ", c)]


# --- the docs against it ----------------------------------------------------------------------------------------------


def test_the_server_and_commands_use_the_public_name() -> None:
    # The web dictionaries have their own check with two exceptions for groups of photos.
    assert APP_NAME == "Starlightbox"
    assert not [text for text in PYTHON_TEXTS if re.search(r"\bConstellation\b", text)]
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert f'org.opencontainers.image.title="{APP_NAME}"' in dockerfile


@each_page
def test_links_and_pictures_exist(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    for target in re.findall(r"\]\(<?([^)<>\s]+)>?\)", text):
        if re.match(r"[a-z]+:", target):
            continue
        path, _, anchor = target.partition("#")
        there = (page.parent / path).resolve() if path else page
        assert there.exists(), f"{target} does not exist"
        if anchor:
            assert anchor in anchors(there), f"{target}: there is no such heading"


@each_page
def test_every_quoted_text_is_a_text_of_the_app(page: Path) -> None:
    for quote in re.findall(r"“([^”]+)”", page.read_text(encoding="utf-8")):
        if quote != "these quotes":
            assert flat(quote) in FLAT_TEXTS, f"the app does not say: {flat(quote)}"


@each_page
def test_every_setting_exists(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    code = "\n".join(CODE.values())
    for name in set(re.findall(r"\b(?:STARLIGHTBOX|CONSTELLATION|IMMICH|DB|PG)_?[A-Z_]+\b", text)):
        if name in {"STARLIGHTBOX_", "CONSTELLATION_"}:
            continue
        known = f'"{name}"' in code or re.search(rf"\$\{{{name}\b", OVERRIDE) or name in IMMICH_SETTINGS
        assert known, f"there is no setting {name}"


@each_page
def test_every_command_can_run(page: Path) -> None:
    services = set(yaml.safe_load(OVERRIDE)["services"])
    options = {
        service: set(re.findall(r'add_argument\("(--[\w-]+)"', text))
        for service, name in (("starlightbox-setup", "setup_db.py"), ("starlightbox", "cli.py"))
        for path, text in CODE.items()
        if path.name == name and "add_argument" in text
    }
    for command in commands(page.read_text(encoding="utf-8")):
        words = command.removeprefix("sudo ").split()
        if words[:2] == ["docker", "compose"]:
            pattern = r"(?:starlightbox|constellation)[\w-]*|immich-[\w-]+|database"
            named = {w for w in words[2:] if re.fullmatch(pattern, w)}
            assert named <= services | IMMICH_SERVICES, command
        for service, known in options.items():
            if service in words:
                # What stands behind the service is for our program; before it, for Docker.
                given = {w for w in words[words.index(service) + 1 :] if w.startswith("--")}
                assert given <= known, f"{command}: no option {given - known}"
        if words[0].startswith("deploy/"):
            assert (ROOT / words[0]).stat().st_mode & 0o100, f"{words[0]} is not a program"
    for option in re.findall(r"(?<!`)`(--[\w-]+)`(?!`)", page.read_text(encoding="utf-8")):
        assert option in set().union(*options.values(), COMPOSE_OPTIONS), f"no option {option}"


@each_page
def test_every_file_exists(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    for code in re.findall(r"(?<!`)`([^`\s]+)`(?!`)", text):
        if re.fullmatch(r"(?:api|builder|core|web|deploy|docs|tests|tools|fixtures)/[\w./*-]*", code):
            assert list(ROOT.glob(code.rstrip("/"))), f"{code} does not exist"
        if code.startswith("docker-compose.o") or code.endswith(".env.example"):
            assert (ROOT / "deploy" / "immich" / code).is_file(), f"{code} does not exist"


def test_every_path_in_the_container_exists() -> None:
    onebox = next(text for path, text in CODE.items() if path.name == "onebox.py")
    known = set(re.findall(r'"([\w-]+/[\w.-]+)"', onebox)) | {"login/password"}
    config = next(text for path, text in CODE.items() if path.name == "config.py")
    assert 'data / "login"' in config and 'folder / "password"' in config
    known |= {path.partition("/")[0] for path in known}
    for page in PAGES:
        for path in re.findall(r"(?<![\w-])/data/([\w./-]*\w)", page.read_text(encoding="utf-8")):
            assert path in known, f"{page.name}: the app has no /data/{path}"


def test_everything_the_app_asks_of_somebody_is_explained() -> None:
    first = (ROOT / "web" / "src" / "lib" / "firstMinutes.js").read_text(encoding="utf-8")
    stages = re.findall(r"'(\w+)'", re.search(r"NEEDS_YOU = new Set\(\[(.*?)\]", first, re.S)[1])
    assert len(stages) >= 7
    texts = {f"first.stage.{stage}" for stage in stages}
    texts |= {f"error.{code}" for code in ("search_not_allowed", "search_switched_off", "model_timeout")}
    texts |= {f"error.{code}" for code in ("model_unavailable", "immich_unavailable", "database_unavailable")}
    later = set(re.findall(r"'((?:status\.why|notice)\.\w+)':", ENGLISH))
    assert len(later) >= 12
    # These three say that there is something new, and nothing is wrong.
    texts |= later - {"notice.newVersion", "notice.newPhotos", "notice.reload"}
    said = flat((ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8"))
    quotes = [quote for quote in re.findall(r"“([^”]+)”", said) if len(quote) > 15]
    for key in sorted(texts):
        line = flat(re.search(rf"'{re.escape(key)}':\s*(.+?),\n", ENGLISH, re.S)[1]).replace("{app}", APP_NAME)
        assert any(quote in line for quote in quotes), f"troubleshooting.md does not have {key}"


# --- names and numbers in one place -----------------------------------------------------------------------------------

TEXT_FILES = [*PAGES, ROOT / "docs" / "names.toml", *(ROOT / "deploy" / "immich").glob("*[!d]")]


def test_the_names_that_can_change_are_the_same_everywhere() -> None:
    owner_repo = NAMES["repository"].removeprefix("https://github.com/")
    owner, name = owner_repo.split("/")
    image = NAMES["image"].removeprefix("ghcr.io/")
    #: What an address looks like, and what has to stand there.
    shapes = {
        rf"https://github\.com/({owner}/[\w.-]+)": owner_repo,
        r"ghcr\.io/([\w.-]+/[\w.-]+:[\w.-]+)": f"{image}:{NAMES['tag']}",
        r"(https://[\w-]+\.github\.io/[\w./-]*)": NAMES["demo"],
    }
    seen = set()
    for path in TEXT_FILES:
        if path.name == "names.toml":
            continue
        text = path.read_text(encoding="utf-8")
        for shape, wanted in shapes.items():
            for found in re.findall(shape, text, re.I):
                seen.add(shape)
                assert found == wanted, f"{path.relative_to(ROOT)}: write {wanted} for {found} (docs/names.toml)"
        for folder in re.findall(r"^\s*cd (\S+)", text, re.M):
            assert folder in (name, "web"), f"{path.relative_to(ROOT)}: the folder of the repository is {name}"
    assert seen == set(shapes)


def test_the_numbers_are_those_of_the_code() -> None:
    pipeline = next(text for path, text in CODE.items() if path.name == "pipeline.py")
    rows = re.findall(r"\((\d+_\d+), (\d) \* GIB\)", re.search(r"^MIN_MEMORY = (.+)$", pipeline, re.M)[1])
    step = int(re.search(r"^PHOTOS_PER_GIB = (\d+_\d+)$", pipeline, re.M)[1])
    readme, trouble = (flat((ROOT / p).read_text(encoding="utf-8")) for p in ("README.md", "docs/troubleshooting.md"))
    assert len(rows) == 3
    for most, gib in rows:
        photos = f"{int(most):,}"
        assert re.search(rf"{gib} GiB for up to {photos}", readme), (gib, photos)
        assert re.search(rf"{gib} GiB (?:free )?for up to {photos}", trouble), (gib, photos)
    for page in (readme, trouble):
        assert f"1 GiB more for each further {step:,} photos" in page
    port = re.search(r":(\d+):\d+\"\]", OVERRIDE)[1]
    for page in PAGES:
        assert set(re.findall(r"127\.0\.0\.1:(\d+)", page.read_text(encoding="utf-8"))) <= {port}, page.name
    words = next(text for path, text in CODE.items() if path.name == "wordlist.py")
    scope: dict[str, object] = {}
    exec(compile(words, "wordlist.py", "exec"), scope)
    counts = {len(v) for v in scope.values() if isinstance(v, (tuple, list, dict, frozenset))}
    said = int(re.search(r"tries (\d+) everyday words", flat((ROOT / "docs" / "using.md").read_text("utf-8")))[1])
    assert said in counts


def test_the_page_about_the_installation_uses_the_three_values_of_the_example() -> None:
    three = re.findall(r"^(\w+)=''$", EXAMPLE, re.M)
    page = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
    assert re.findall(r"^\| `(STARLIGHTBOX_\w+)` \|", page, re.M) == three
    rights = re.search(r"Give it ([\w., ]+), nothing", flat(EXAMPLE.replace("\n# ", " ")))[1]
    for right in re.findall(r"\w+\.\w+", rights):
        assert f"`{right}`" in page, right
