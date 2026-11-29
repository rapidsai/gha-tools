import os
import subprocess
from pathlib import Path

import pytest

TOOLS_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"
NIGHTLY_INDEX = "https://pypi.anaconda.org/rapidsai-wheels-nightly/simple"
UV_NAMES = ("UV_FIND_LINKS", "UV_EXTRA_INDEX_URL", "UV_INDEX_URL", "UV_CONSTRAINT")


def _source_init_uv(**updates: str) -> subprocess.CompletedProcess[str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("UV_", "PIP_", "RAPIDS_", "NV_GHA_RUNNERS_"))
    }
    environment["PATH"] = f"{TOOLS_DIRECTORY}:{environment['PATH']}"
    environment.update(updates)
    names = " ".join(UV_NAMES)
    command = (
        f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n'
        f'for name in {names}; do printf \'%s=%s\\n\' "$name" "${{!name-<unset>}}"; done'
    )
    return subprocess.run(  # noqa: S603 - fixed bash command with a test-controlled environment
        ["/bin/bash", "-c", command],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )


def _exported(result: subprocess.CompletedProcess[str]) -> dict[str, str]:
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


@pytest.mark.parametrize(
    "candidate",
    [{"RAPIDS_RELEASE_CANDIDATE": "true", "RAPIDS_BUILD_TYPE": "nightly"}, {"RAPIDS_BUILD_TYPE": "release-candidate"}],
)
def test_candidate_uses_the_wheelhouse_and_never_the_nightly_index(candidate):
    # A candidate wheel build resolved nightly libucxx-cu12 instead of the train's wheel (release run 46184996552):
    # uv ignored PIP_FIND_LINKS and fell back to the nightly index.
    exported = _exported(
        _source_init_uv(
            **candidate,
            PIP_FIND_LINKS="/w/wheelhouse  /w/extra",
            PIP_INDEX_URL="https://pip-cache.example/simple",
            PIP_CONSTRAINT="/w/wheel-constraints.txt",
        )
    )

    assert exported["UV_FIND_LINKS"] == "/w/wheelhouse,/w/extra"
    assert exported["UV_EXTRA_INDEX_URL"] == "<unset>"
    assert exported["UV_INDEX_URL"] == "https://pip-cache.example/simple"
    assert exported["UV_CONSTRAINT"] == "/w/wheel-constraints.txt"


def test_candidate_keeps_an_explicit_non_rapids_extra_index():
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true",
            PIP_FIND_LINKS="/w/wheelhouse",
            PIP_EXTRA_INDEX_URL="https://pypi.nvidia.com",
        )
    )

    assert exported["UV_EXTRA_INDEX_URL"] == "https://pypi.nvidia.com"


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({}, "candidate wheel builds need PIP_FIND_LINKS or UV_FIND_LINKS"),
        ({"PIP_FIND_LINKS": "/w/wheel,house"}, "contains a comma"),
        ({"PIP_FIND_LINKS": "/w/wheelhouse", "PIP_EXTRA_INDEX_URL": NIGHTLY_INDEX}, "must not use a public RAPIDS"),
        ({"PIP_FIND_LINKS": "/w/wheelhouse", "UV_EXTRA_INDEX_URL": NIGHTLY_INDEX}, "must not use a public RAPIDS"),
        (
            {"PIP_FIND_LINKS": "/w/wheelhouse", "UV_INDEX_URL": "https://pypi.anaconda.org/rapidsai-wheels/simple"},
            "must not use a public RAPIDS",
        ),
    ],
)
def test_candidate_refuses_missing_wheelhouse_or_public_rapids_index(updates, message):
    result = _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", **updates)

    assert result.returncode != 0
    assert message in result.stderr
    assert result.stdout == ""


def test_non_candidate_maps_find_links_and_keeps_the_nightly_default():
    exported = _exported(_source_init_uv(PIP_FIND_LINKS="/local/wheels"))

    assert exported["UV_FIND_LINKS"] == "/local/wheels"
    assert exported["UV_EXTRA_INDEX_URL"] == NIGHTLY_INDEX


def test_explicit_uv_find_links_wins():
    exported = _exported(
        _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", PIP_FIND_LINKS="/w/wheelhouse", UV_FIND_LINKS="/chosen")
    )

    assert exported["UV_FIND_LINKS"] == "/chosen"


@pytest.mark.parametrize(
    "find_links",
    ["/w/wheelhouse\n/w/extra", "/w/wheelhouse\n\n  /w/extra\n", "/w/wheelhouse /w/extra\n/w/third\t/w/fourth"],
)
def test_find_links_split_on_any_whitespace_including_newlines(find_links):
    # `read -r -a` consumed one line, so every location after the first newline was silently dropped.
    exported = _exported(_source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", PIP_FIND_LINKS=find_links))

    assert exported["UV_FIND_LINKS"] == ",".join(find_links.split())


def test_find_links_comma_on_a_later_line_is_refused():
    result = _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", PIP_FIND_LINKS="/w/wheelhouse\n/w/ex,tra")

    assert result.returncode != 0
    assert "/w/ex,tra contains a comma" in result.stderr
    assert result.stdout == ""
