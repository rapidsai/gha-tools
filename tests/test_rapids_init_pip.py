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
    # `pip config --global get global.extra-index-url` prints the image's configured value, as pip does, and fails
    # when there is none.
    stub.write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'if [[ "$*" == "config --global get global.extra-index-url" ]]; then\n'
        '  [[ -n "${STUB_IMAGE_EXTRA_INDEX:-}" ]] || exit 1\n'
        '  echo "${STUB_IMAGE_EXTRA_INDEX}"\n'
        "fi\n"
    )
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


GET = "config --global get global.extra-index-url"
UNSET = "config --global unset global.extra-index-url"


@pytest.mark.parametrize("proxy", [{}, {"NV_GHA_RUNNERS_PYPI_ANACONDA_CACHE_URL": PROXY}])
def test_candidate_never_configures_the_nightly_index(tmp_path, proxy):
    # A candidate build must take RAPIDS wheels from the train's wheelhouse only.
    result, calls = _source_init_pip(tmp_path, RAPIDS_BUILD_TYPE="release-candidate", **proxy)

    assert result.returncode == 0, result.stderr
    assert calls == [GET]
    # The rest of the script still runs.
    assert (tmp_path / "workspace" / ".cache" / "pip").is_dir()


@pytest.mark.parametrize(
    "image_index",
    ["https://pypi.anaconda.org/rapidsai-wheels-nightly/simple", f"{PROXY}/rapidsai-wheels-nightly/simple"],
)
def test_candidate_removes_the_nightly_index_the_ci_image_ships(tmp_path, image_index):
    # CI images come with the nightly wheel index in pip.conf; not overwriting it is not enough.
    result, calls = _source_init_pip(
        tmp_path, STUB_IMAGE_EXTRA_INDEX=image_index, RAPIDS_BUILD_TYPE="release-candidate"
    )

    assert result.returncode == 0, result.stderr
    assert calls == [GET, UNSET]


def test_candidate_keeps_an_extra_index_that_is_not_a_rapids_wheel_index(tmp_path):
    result, calls = _source_init_pip(
        tmp_path, STUB_IMAGE_EXTRA_INDEX="https://pypi.nvidia.com", RAPIDS_BUILD_TYPE="release-candidate"
    )

    assert result.returncode == 0, result.stderr
    assert calls == [GET]
