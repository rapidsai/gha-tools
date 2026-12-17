import shutil
import subprocess
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"


@pytest.mark.parametrize(
    ("gh_mode", "gh_token_env", "sccache_token", "expected_token", "dist_enabled"),
    [
        ("token", "github-token", None, "github-token", "true"),
        ("token", "github-token", "explicit-token", "explicit-token", "true"),
        ("token", None, None, "github-token", "true"),
        ("failure", None, None, "", "false"),
        ("missing", "environment-token", None, "", "false"),
    ],
)
def test_gh_auth_token_configures_dist_auth_and_keeps_local_s3_read_only(
    tmp_path, gh_mode, gh_token_env, sccache_token, expected_token, dist_enabled
):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    dist_helper = fake_bin / "rapids-configure-sccache-dist"
    dist_helper.write_text(
        """export SCCACHE_DIST_AUTH_TYPE="${SCCACHE_DIST_AUTH_TYPE:-token}"
export SCCACHE_DIST_HELPER_SOURCED=true
"""
    )
    dist_helper.chmod(0o755)

    if gh_mode != "missing":
        gh = fake_bin / "gh"
        gh.write_text(
            """#!/bin/bash
if [[ "$1" != "auth" || "$2" != "token" ]]; then
    exit 2
fi
if [[ "$GH_MODE" == "failure" ]]; then
    exit 1
fi
printf '%s' "${GH_TOKEN:-github-token}"
"""
        )
        gh.chmod(0o755)

    result_file = tmp_path / "result"
    capture = (
        'source "${TOOLS_DIR}/rapids-configure-sccache"; '
        'printf "%s\\n%s\\n%s\\n%s\\n" '
        '"${SCCACHE_DIST_AUTH_TOKEN:-}" '
        '"${SCCACHE_DIST_AUTH_TYPE:-}" '
        '"${SCCACHE_DIST_HELPER_SOURCED:-false}" '
        '"${SCCACHE_S3_NO_CREDENTIALS:-false}" > "${RESULT_FILE}"'
    )
    env = {
        "PATH": f"{fake_bin}:{TOOLS_DIR}",
        "TOOLS_DIR": str(TOOLS_DIR),
        "RESULT_FILE": str(result_file),
        "PARALLEL_LEVEL": "2",
        "GH_MODE": gh_mode,
    }
    if gh_token_env is not None:
        env["GH_TOKEN"] = gh_token_env
    if sccache_token is not None:
        env["SCCACHE_DIST_AUTH_TOKEN"] = sccache_token

    subprocess.run([shutil.which("bash"), "-c", capture], check=True, env=env)

    token, auth_type, helper_sourced, s3_no_credentials = result_file.read_text().splitlines()
    assert token == expected_token
    assert auth_type == ("token" if dist_enabled == "true" else "")
    assert helper_sourced == dist_enabled
    assert s3_no_credentials == "true"
