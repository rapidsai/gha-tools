import os
import subprocess
from pathlib import Path

import pytest

TOOLS_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"
PROXY = "https://proxy.example"


def _source_init_pip(tmp_path: Path, **updates: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    stub_directory = tmp_path / "stubs"
    stub_directory.mkdir()
    calls = tmp_path / "pip-calls.txt"
    stub = stub_directory / "pip"
    stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{calls}"\n')
    stub.chmod(0o755)
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PIP_", "RAPIDS_", "NV_GHA_RUNNERS_", "GITHUB_"))
    }
    environment["PATH"] = f"{stub_directory}:{TOOLS_DIRECTORY}:{environment['PATH']}"
    environment["GITHUB_WORKSPACE"] = str(tmp_path / "workspace")
    environment.update(updates)
    result = subprocess.run(  # noqa: S603 - fixed bash command with a test-controlled environment
        ["/bin/bash", "-c", f'source "{TOOLS_DIRECTORY / "rapids-init-pip"}" || exit $?'],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    return result, calls.read_text().splitlines() if calls.exists() else []


def test_non_candidate_points_pip_at_the_nightly_index(tmp_path):
    result, calls = _source_init_pip(tmp_path, NV_GHA_RUNNERS_PYPI_ANACONDA_CACHE_URL=PROXY)

    assert result.returncode == 0, result.stderr
    assert calls == [f"config --global set global.extra-index-url {PROXY}/rapidsai-wheels-nightly/simple"]


@pytest.mark.parametrize(
    "candidate",
    [
        {"RAPIDS_RELEASE_CANDIDATE": "true"},
        {"RAPIDS_BUILD_TYPE": "release-candidate"},
    ],
)
def test_candidate_never_configures_the_nightly_index(tmp_path, candidate):
    # A candidate build must take RAPIDS wheels from the train's wheelhouse only.
    result, calls = _source_init_pip(tmp_path, NV_GHA_RUNNERS_PYPI_ANACONDA_CACHE_URL=PROXY, **candidate)

    assert result.returncode == 0, result.stderr
    assert calls == []
    # The rest of the script still runs.
    assert (tmp_path / "workspace" / ".cache" / "pip").is_dir()


def test_invalid_candidate_flag_stops_without_configuring_pip(tmp_path):
    result, calls = _source_init_pip(
        tmp_path, NV_GHA_RUNNERS_PYPI_ANACONDA_CACHE_URL=PROXY, RAPIDS_RELEASE_CANDIDATE="True"
    )

    assert result.returncode != 0
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    assert calls == []
