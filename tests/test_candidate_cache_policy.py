# SPDX-FileCopyrightText: Copyright (c) 2026, NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Candidate cache policy must survive inherited compiler settings."""

import os
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"


@pytest.mark.parametrize("policy", [None, "true", "false"])
def test_helper_configures_caching_only_when_allowed(tmp_path, policy):
    configure_dist = tmp_path / "rapids-configure-sccache-dist"
    configure_dist.write_text('touch "${DIST_MARKER}"\n')
    environment = {
        **os.environ,
        "PATH": f"{tmp_path}:{TOOLS}:{os.environ['PATH']}",
        "DIST_MARKER": str(tmp_path / "dist-called"),
        "SCCACHE_DIST_AUTH_TOKEN": "fixture-token",
        "CMAKE_C_COMPILER_LAUNCHER": "inherited-cache",
        "CMAKE_CXX_COMPILER_LAUNCHER": "inherited-cache",
        "CMAKE_CUDA_COMPILER_LAUNCHER": "inherited-cache",
        "RUSTC_WRAPPER": "inherited-cache",
        "PARALLEL_LEVEL": "2",
        "CI": "true",
    }
    environment.pop("RAPIDS_RELEASE_CANDIDATE_SCCACHE", None)
    if policy is not None:
        environment["RAPIDS_RELEASE_CANDIDATE_SCCACHE"] = policy
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -eu; source "$1"; printf "%s\\n" "${RUSTC_WRAPPER-unset}" '
            '"${CMAKE_C_COMPILER_LAUNCHER}" "${CMAKE_CXX_COMPILER_LAUNCHER}" '
            '"${CMAKE_CUDA_COMPILER_LAUNCHER}" "${PARALLEL_LEVEL}" "${SCCACHE_S3_NO_CREDENTIALS-unset}"',
            "fixture",
            str(TOOLS / "rapids-configure-sccache"),
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    exported = dict(
        zip(
            [
                "RUSTC_WRAPPER",
                "CMAKE_C_COMPILER_LAUNCHER",
                "CMAKE_CXX_COMPILER_LAUNCHER",
                "CMAKE_CUDA_COMPILER_LAUNCHER",
                "PARALLEL_LEVEL",
                "SCCACHE_S3_NO_CREDENTIALS",
            ],
            result.stdout.splitlines(),
            strict=True,
        )
    )
    assert exported["PARALLEL_LEVEL"] == "2"
    if policy == "false":
        assert not (tmp_path / "dist-called").exists()
        assert exported["RUSTC_WRAPPER"] == "unset"
        for language in ("C", "CXX", "CUDA"):
            assert exported[f"CMAKE_{language}_COMPILER_LAUNCHER"] == ""
    else:
        assert (tmp_path / "dist-called").exists()
        assert exported["RUSTC_WRAPPER"] == "sccache"
        for language in ("C", "CXX", "CUDA"):
            assert exported[f"CMAKE_{language}_COMPILER_LAUNCHER"] == "sccache"
        assert exported["SCCACHE_S3_NO_CREDENTIALS"] == "false"


def test_distributed_builds_choose_their_own_parallelism(tmp_path):
    """sccache-dist setup computes its much higher PARALLEL_LEVEL only while the variable is still unset."""
    seen = tmp_path / "seen"
    dist = tmp_path / "rapids-configure-sccache-dist"
    dist.write_text(f'echo "${{PARALLEL_LEVEL:-unset}}" >"{seen}"\nexport PARALLEL_LEVEL=5000\n')
    dist.chmod(0o755)
    environment = {key: value for key, value in os.environ.items() if key != "PARALLEL_LEVEL"}
    environment |= {"PATH": f"{tmp_path}:{os.environ['PATH']}", "SCCACHE_DIST_AUTH_TOKEN": "fake"}
    result = subprocess.run(
        ["bash", "-c", f'source "{TOOLS}/rapids-configure-sccache" && echo "$PARALLEL_LEVEL"'],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    assert seen.read_text() == "unset\n"
    assert result.stdout == "5000\n"


@pytest.mark.parametrize(
    ("updates", "no_cache"),
    [
        ({"RAPIDS_BUILD_TYPE": "nightly"}, "unset"),
        # The setting is about release candidates only: it neither stops nor allows caching anywhere else.
        ({"RAPIDS_BUILD_TYPE": "nightly", "RAPIDS_RELEASE_CANDIDATE_SCCACHE": "true"}, "unset"),
        ({"RAPIDS_BUILD_TYPE": "release-candidate"}, "1"),
        ({"RAPIDS_BUILD_TYPE": "release-candidate", "RAPIDS_RELEASE_CANDIDATE_SCCACHE": "True"}, "1"),
        ({"RAPIDS_BUILD_TYPE": "release-candidate", "RAPIDS_RELEASE_CANDIDATE_SCCACHE": "true"}, "unset"),
        ({"RAPIDS_BUILD_TYPE": "branch", "GITHUB_REF": "refs/tags/v26.12.00"}, "1"),
        (
            {
                "RAPIDS_BUILD_TYPE": "branch",
                "GITHUB_REF": "refs/tags/v26.12.00",
                "RAPIDS_RELEASE_CANDIDATE_SCCACHE": "true",
            },
            "1",
        ),
    ],
)
def test_distributed_builds_cache_a_release_candidate_only_when_told_to(tmp_path, updates, no_cache):
    uname = tmp_path / "uname"
    uname.write_text("#!/bin/bash\necho x86_64\n")
    uname.chmod(0o755)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith(("RAPIDS_", "SCCACHE_", "GITHUB_REF"))
    }
    environment |= {
        "PATH": f"{tmp_path}:{TOOLS}:{os.environ['PATH']}",
        "PARALLEL_LEVEL": "2",
        "SCCACHE_ERROR_LOG": str(tmp_path / "log" / "sccache.log"),
        **updates,
    }
    result = subprocess.run(
        ["bash", "-c", f'source "{TOOLS}/rapids-configure-sccache-dist" && echo "${{SCCACHE_NO_CACHE-unset}}"'],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == f"{no_cache}\n"
