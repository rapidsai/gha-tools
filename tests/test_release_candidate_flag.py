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


def _source_rattler(tmp_path: Path, before: str = "", **updates: str) -> subprocess.CompletedProcess[str]:
    command = (
        f"{before}\n"
        f'source "{TOOLS_DIRECTORY / "rapids-rattler-channel-string"}" || exit $?\n'
        'printf "%s\\n" "${RATTLER_CHANNELS[*]-<unset>}" "${RATTLER_ARGS[*]-<unset>}"'
    )
    return _run(
        ["/bin/bash", "-c", command],
        **{"GITHUB_REF": "refs/heads/main", "RAPIDS_CONDA_BLD_OUTPUT_DIR": str(tmp_path / "conda-output"), **updates},
    )


@pytest.mark.parametrize("value", INVALID_VALUES)
def test_rattler_channels_stop_on_an_invalid_candidate_flag(tmp_path, value):
    result = _source_rattler(tmp_path, RAPIDS_RELEASE_CANDIDATE=value)

    assert result.returncode != 0
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    # No channel list was produced, in particular not a nightly one.
    assert "rapidsai" not in result.stdout
    assert result.stdout == ""


@pytest.fixture
def candidate_channel(tmp_path):
    """The frozen local channel that shared-actions release-candidate-dependencies indexes and exports."""
    channel = tmp_path / "release-candidate-dependencies" / "conda-channel"
    (channel / "noarch").mkdir(parents=True)
    (channel / "noarch" / "repodata.json").write_text("{}")
    return channel


@pytest.mark.parametrize(
    ("updates", "expected"),
    [
        ({}, "--channel rapidsai-nightly --channel conda-forge"),
        ({"RAPIDS_RELEASE_CANDIDATE": "false"}, "--channel rapidsai-nightly --channel conda-forge"),
        # A candidate channel left in the environment does not change a non-candidate build.
        ({"RAPIDS_CANDIDATE_CONDA_CHANNEL": "/not/used"}, "--channel rapidsai-nightly --channel conda-forge"),
        ({"GITHUB_REF": "refs/tags/v26.12.00"}, "--channel rapidsai --channel conda-forge"),
    ],
)
def test_rattler_channels_for_non_candidate_builds(tmp_path, updates, expected):
    result = _source_rattler(tmp_path, **updates)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2] == expected


@pytest.mark.parametrize("form", ["{}", "{}/", "file://{}"])
@pytest.mark.parametrize(
    "candidate",
    [
        {"RAPIDS_BUILD_TYPE": "release-candidate"},
        # Candidate workflows run the projects' scripts as nightly builds with this flag (release run 46184996552
        # listed rapidsai-nightly among a candidate conda build's channels).
        {"RAPIDS_BUILD_TYPE": "nightly", "RAPIDS_RELEASE_CANDIDATE": "true"},
    ],
)
def test_rattler_candidate_resolves_from_the_candidate_channel_and_conda_forge(
    tmp_path, candidate_channel, form, candidate
):
    result = _source_rattler(tmp_path, **candidate, RAPIDS_CANDIDATE_CONDA_CHANNEL=form.format(candidate_channel))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2] == f"--channel {form.format(candidate_channel)} --channel conda-forge"


def test_rattler_candidate_keeps_the_channel_the_dependency_setup_wrapper_prepended(tmp_path, candidate_channel):
    # shared-actions' wrapper prepends the candidate channel (and an empty element when nothing else was prepended).
    same_run = tmp_path / "same-run-channel"
    before = f'RAPIDS_PREPENDED_CONDA_CHANNELS=("{candidate_channel}" "{same_run}" "")'
    result = _source_rattler(
        tmp_path,
        before=before,
        RAPIDS_BUILD_TYPE="release-candidate",
        RAPIDS_CANDIDATE_CONDA_CHANNEL=str(candidate_channel),
    )

    assert result.returncode == 0, result.stderr
    channels = result.stdout.splitlines()[-2]
    assert channels == f"--channel {candidate_channel} --channel {same_run} --channel conda-forge"


def test_rattler_candidate_puts_the_candidate_channel_ahead_of_project_channels(tmp_path, candidate_channel):
    same_run = tmp_path / "same-run-channel"
    result = _source_rattler(
        tmp_path,
        before=f'RAPIDS_PREPENDED_CONDA_CHANNELS=("{same_run}")',
        RAPIDS_RELEASE_CANDIDATE="true",
        RAPIDS_CANDIDATE_CONDA_CHANNEL=str(candidate_channel),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2] == f"--channel {candidate_channel} --channel {same_run} --channel conda-forge"


@pytest.mark.parametrize(
    ("channel", "message"),
    [
        (None, "need RAPIDS_CANDIDATE_CONDA_CHANNEL"),
        ("", "need RAPIDS_CANDIDATE_CONDA_CHANNEL"),
        ("relative/channel", "is not an indexed local Conda channel"),
        ("https://conda.anaconda.org/rapidsai", "is not an indexed local Conda channel"),
        ("{tmp}/missing", "is not an indexed local Conda channel"),
        ("{tmp}/unindexed", "is not an indexed local Conda channel"),
    ],
)
@pytest.mark.parametrize(
    "candidate", [{"RAPIDS_RELEASE_CANDIDATE": "true"}, {"RAPIDS_BUILD_TYPE": "release-candidate"}]
)
def test_rattler_candidate_without_its_channel_fails(tmp_path, channel, message, candidate):
    # Without the frozen candidate channel a candidate build resolved from conda-forge alone and succeeded.
    (tmp_path / "unindexed" / "noarch").mkdir(parents=True)
    updates = dict(candidate)
    if channel is not None:
        updates["RAPIDS_CANDIDATE_CONDA_CHANNEL"] = channel.format(tmp=tmp_path)
    result = _source_rattler(tmp_path, **updates)

    assert result.returncode != 0
    assert message in result.stderr
    # No channel list or rattler arguments were produced, and nothing was logged as in use.
    assert result.stdout == ""


# Prints every _rattler_ variable or function left behind once the sourcing shell exits.
LIST_RATTLER_HELPERS = "trap 'compgen -v _rattler_; declare -F | grep _rattler_; true' EXIT"


def test_rattler_candidate_leaves_no_helpers(tmp_path, candidate_channel):
    result = _source_rattler(
        tmp_path,
        RAPIDS_RELEASE_CANDIDATE="true",
        RAPIDS_CANDIDATE_CONDA_CHANNEL=str(candidate_channel),
        before=LIST_RATTLER_HELPERS,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1].startswith("--experimental")


@pytest.mark.parametrize(
    "updates",
    [
        {"RAPIDS_RELEASE_CANDIDATE": "True"},
        {"RAPIDS_RELEASE_CANDIDATE": "true"},
        {"RAPIDS_RELEASE_CANDIDATE": "true", "RAPIDS_CANDIDATE_CONDA_CHANNEL": "/missing"},
    ],
    ids=["invalid-flag", "no-channel", "unindexed-channel"],
)
def test_rattler_failure_leaves_no_helpers(tmp_path, updates):
    result = _source_rattler(tmp_path, before=LIST_RATTLER_HELPERS, **updates)

    assert result.returncode != 0
    assert result.stderr != ""
    assert result.stdout == ""
