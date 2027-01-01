import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path

import constellation_builder
import constellation_core
from constellation_builder import cli


def test_builder_imports_next_to_core() -> None:
    # The builder depends on core through the workspace; both must be installed by `uv sync --all-packages`.
    assert constellation_builder.__version__
    assert constellation_core.__version__


def test_cli_without_a_command_exits_2(capsys) -> None:
    # A usage error is exit 2, like a configuration error: whatever started it never mistakes it for a build.
    assert cli.main([]) == 2
    assert "usage: constellation-builder" in capsys.readouterr().err


def test_console_script_is_installed_and_exits_2() -> None:
    (ep,) = entry_points(group="console_scripts", name="constellation-builder")
    assert ep.value == "constellation_builder.cli:main"
    script = Path(sys.executable).parent / "constellation-builder"
    done = subprocess.run([str(script)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 2
    assert "usage: constellation-builder" in done.stderr
