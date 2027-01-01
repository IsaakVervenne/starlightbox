import constellation_api
import constellation_core


def test_api_imports_next_to_core() -> None:
    # The API depends on core through the workspace; both must be installed by `uv sync --all-packages`.
    assert constellation_api.__version__
    assert constellation_core.__version__
