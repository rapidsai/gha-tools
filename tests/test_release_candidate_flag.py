import os
import subprocess
from pathlib import Path

import pytest

TOOLS_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"
INVALID_VALUES = ["True", "TRUE", "1", "yes", "0", " true", "true "]


def _environment(**updates: str) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("UV_", "PIP_", "RAPIDS_", "NV_GHA_RUNNERS_"))
    }
    environment["PATH"] = f"{TOOLS_DIRECTORY}:{environment['PATH']}"
    environment.update(updates)
    return environment


def _run(command: list[str], **updates: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed commands with a test-controlled environment
        command,
        env=_environment(**updates),
        text=True,
        capture_output=True,
        check=False,
    )


def _helper(**updates: str) -> subprocess.CompletedProcess[str]:
    return _run([str(TOOLS_DIRECTORY / "rapids-is-release-candidate")], **updates)


@pytest.mark.parametrize(
    "updates",
    [
        {"RAPIDS_RELEASE_CANDIDATE": "true"},
        {"RAPIDS_BUILD_TYPE": "release-candidate"},
        {"RAPIDS_RELEASE_CANDIDATE": "false", "RAPIDS_BUILD_TYPE": "release-candidate"},
    ],
)
def test_helper_succeeds_for_a_candidate(updates):
    assert _helper(**updates).returncode == 0


@pytest.mark.parametrize("updates", [{}, {"RAPIDS_RELEASE_CANDIDATE": ""}, {"RAPIDS_RELEASE_CANDIDATE": "false"}])
def test_helper_reports_not_a_candidate(updates):
    result = _helper(**updates)

    assert result.returncode == 1
    assert "not a release candidate" in result.stderr


@pytest.mark.parametrize("value", INVALID_VALUES)
@pytest.mark.parametrize("build_type", ["nightly", "release-candidate"])
def test_helper_fails_loudly_for_any_other_value(value, build_type):
    result = _helper(RAPIDS_RELEASE_CANDIDATE=value, RAPIDS_BUILD_TYPE=build_type)

    assert result.returncode == 2
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    assert repr(value) in result.stderr
