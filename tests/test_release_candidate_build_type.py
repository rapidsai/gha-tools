import os
import subprocess
from pathlib import Path

import pytest

TOOLS_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"


def _environment(**updates: str) -> dict[str, str]:
    environment = os.environ.copy()
    environment["PATH"] = f"{TOOLS_DIRECTORY}:{environment['PATH']}"
    environment.update(updates)
    return environment


def test_release_candidate_is_a_release_build():
    result = subprocess.run(
        [TOOLS_DIRECTORY / "rapids-is-release-build"],
        env=_environment(RAPIDS_BUILD_TYPE="release-candidate", GITHUB_REF="refs/heads/main"),
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "is release build" in result.stderr


@pytest.mark.parametrize(
    "candidate",
    [
        {"RAPIDS_BUILD_TYPE": "release-candidate"},
        # Candidate workflows run the projects' scripts as nightly builds with this flag (release run 46184996552
        # listed rapidsai-nightly among a candidate conda build's channels).
        {"RAPIDS_BUILD_TYPE": "nightly", "RAPIDS_RELEASE_CANDIDATE": "true"},
    ],
)
def test_release_candidate_rattler_channels_exclude_public_rapids_channels(tmp_path, candidate):
    channel = tmp_path / "candidate-channel"
    (channel / "noarch").mkdir(parents=True)
    (channel / "noarch" / "repodata.json").write_text("{}")
    command = f'source "{TOOLS_DIRECTORY / "rapids-rattler-channel-string"}"; printf "%s\\n" "${{RATTLER_CHANNELS[*]}}"'
    result = subprocess.run(
        ["bash", "-c", command],
        env=_environment(
            **candidate,
            RAPIDS_CANDIDATE_CONDA_CHANNEL=str(channel),
            GITHUB_REF="refs/heads/main",
            RAPIDS_CONDA_BLD_OUTPUT_DIR=str(tmp_path / "conda-output"),
        ),
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == f"--channel {channel} --channel conda-forge"
    assert "rapidsai" not in result.stdout
