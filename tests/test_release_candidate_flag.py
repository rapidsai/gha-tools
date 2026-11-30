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


@pytest.mark.parametrize("value", INVALID_VALUES)
def test_init_uv_stops_on_an_invalid_candidate_flag(value):
    command = (
        f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n'
        'printf "%s\\n" "${UV_INDEX_URL-<unset>}" "${UV_EXTRA_INDEX_URL-<unset>}" "${UV_FIND_LINKS-<unset>}"'
    )
    result = _run(["/bin/bash", "-c", command], RAPIDS_RELEASE_CANDIDATE=value, PIP_FIND_LINKS="/w/wheelhouse")

    assert result.returncode != 0
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    # Nothing was exported, so the caller never reached a nightly-indexed uv.
    assert result.stdout == ""


def test_init_uv_does_not_leak_helpers_into_the_caller(tmp_path):
    command = (
        f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n'
        "declare -F | grep -c rapids_init_uv || true\n"
        'printf "%s\\n" "${_rapids_init_uv_status-<unset>}"'
    )
    constraint = tmp_path / "constraints.txt"
    constraint.write_text("thirdparty==1\n")
    train = tmp_path / "train.json"
    train.write_text('{"release_units": [{"artifact_family": "wheel", "packages": ["rapid"], "matrix": {}}]}')
    result = _run(
        ["/bin/bash", "-c", command],
        RAPIDS_RELEASE_CANDIDATE="true",
        PIP_FIND_LINKS=str(tmp_path),
        PIP_CONSTRAINT=str(constraint),
        RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE=str(train),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["0", "<unset>"]


def _source_rattler(tmp_path: Path, **updates: str) -> subprocess.CompletedProcess[str]:
    command = (
        f'source "{TOOLS_DIRECTORY / "rapids-rattler-channel-string"}" || exit $?\n'
        'printf "%s\\n" "${RATTLER_CHANNELS[*]-<unset>}"'
    )
    return _run(
        ["/bin/bash", "-c", command],
        GITHUB_REF="refs/heads/main",
        RAPIDS_CONDA_BLD_OUTPUT_DIR=str(tmp_path / "conda-output"),
        **updates,
    )


@pytest.mark.parametrize("value", INVALID_VALUES)
def test_rattler_channels_stop_on_an_invalid_candidate_flag(tmp_path, value):
    result = _source_rattler(tmp_path, RAPIDS_RELEASE_CANDIDATE=value)

    assert result.returncode != 0
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    # No channel list was produced, in particular not a nightly one.
    assert "rapidsai" not in result.stdout
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("updates", "expected"),
    [
        ({}, "--channel rapidsai-nightly --channel conda-forge"),
        ({"RAPIDS_RELEASE_CANDIDATE": "false"}, "--channel rapidsai-nightly --channel conda-forge"),
        ({"RAPIDS_RELEASE_CANDIDATE": "true"}, "--channel conda-forge"),
    ],
)
def test_rattler_channels_for_valid_flag_values(tmp_path, updates, expected):
    result = _source_rattler(tmp_path, **updates)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == expected
