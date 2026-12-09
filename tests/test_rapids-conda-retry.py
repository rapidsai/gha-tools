import os
import stat
import subprocess
import tempfile
from os import path

import pytest

TOOLS_DIR = path.join(path.dirname(path.realpath(__file__)), "..", "tools")

FAKE_CONDA = """#!/bin/bash
count=$(cat "$COUNT_FILE" 2>/dev/null || echo 0)
echo $((count + 1)) > "$COUNT_FILE"
if (( count < FAIL_TIMES )); then
    echo "$FAIL_OUTPUT"
    exit 1
fi
exit 0
"""


def run_rapids_conda_retry(fail_output, fail_times, extra_env=None):
    with tempfile.TemporaryDirectory() as d:
        fake_conda = path.join(d, "fake-conda")
        count_file = path.join(d, "count")
        with open(fake_conda, "w") as f:
            f.write(FAKE_CONDA)
        os.chmod(fake_conda, os.stat(fake_conda).st_mode | stat.S_IXUSR)

        env = {
            **os.environ,
            "PATH": f"{TOOLS_DIR}:{os.environ['PATH']}",
            "RAPIDS_CONDA_EXE": fake_conda,
            "RAPIDS_CONDA_RETRY_MAX": "2",
            "RAPIDS_CONDA_RETRY_SLEEP": "0",
            "RAPIDS_CONDA_RETRY_404_SLEEP": "0",
            "COUNT_FILE": count_file,
            "FAIL_TIMES": str(fail_times),
            "FAIL_OUTPUT": fail_output,
            **(extra_env or {}),
        }
        process = subprocess.run(
            [path.join(TOOLS_DIR, "rapids-conda-retry"), "install", "pkg"],
            env=env,
            text=True,
            capture_output=True,
        )
        with open(count_file) as f:
            return process, int(f.read())


@pytest.mark.parametrize(
    "fail_output",
    [
        "requests.exceptions.HTTPError: 500 Server Error: Internal Server Error for url: https://conda.anaconda.org/x",
        "requests.exceptions.HTTPError: 502 Server Error: Bad Gateway for url: https://conda.anaconda.org/x",
        "requests.exceptions.HTTPError: 503 Server Error: Service Unavailable for url: https://conda.anaconda.org/x",
    ],
)
def test_retries_on_5xx_http_error(fail_output):
    process, calls = run_rapids_conda_retry(fail_output, fail_times=1)
    assert process.returncode == 0
    assert calls == 2
    assert "Retrying, found 'HTTPError:' in output..." in process.stderr


def test_gives_up_after_max_retries_on_http_error():
    output = "requests.exceptions.HTTPError: 502 Server Error: Bad Gateway for url: https://conda.anaconda.org/x"
    process, calls = run_rapids_conda_retry(output, fail_times=100)
    assert process.returncode == 1
    assert calls == 3
    assert "reached max retries" in process.stderr


@pytest.mark.parametrize("status", ["404 Client Error: Not Found", "429 Client Error: Too Many Requests"])
def test_retries_on_4xx_http_error(status):
    output = f"requests.exceptions.HTTPError: {status} for url: https://conda.anaconda.org/x"
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 0
    assert calls == 2


def test_retries_on_mamba_5xx_transfer_status():
    output = (
        "Transfer finalized, status: 503 [https://conda.anaconda.org/rapidsai-nightly/noarch/repodata.json] 19 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 0
    assert calls == 2
    assert "Retrying, found 'Transfer finalized, status: (403|5[0-9]{2})' in output..." in process.stderr


def test_retries_on_mamba_403_transfer_status():
    output = (
        "Transfer finalized, status: 403 "
        "[https://conda.anaconda.org/conda-forge/linux-aarch64/msgpack-python-1.2.4-py312he33898b_1.conda] 5389 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 0
    assert calls == 2
    assert "Retrying, found 'Transfer finalized, status: (403|5[0-9]{2})' in output..." in process.stderr


@pytest.mark.parametrize(
    "package",
    [
        "noarch/filelock-4.4.1-pyh5ded981_0.conda",
        "linux-64/zstd-1.5.6-ha6fb4c9_0.tar.bz2",
    ],
)
def test_retries_on_mamba_package_404_transfer_status(package):
    output = (
        "critical libmamba Transfer finalized, status: 404 "
        f"[https://conda.anaconda.org/conda-forge/{package}] 1714 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 0
    assert calls == 2
    assert "Retrying, found 'Transfer finalized, status: 404' for a package file in output..." in process.stderr


def test_package_404_uses_its_own_sleep_interval():
    output = (
        "critical libmamba Transfer finalized, status: 404 "
        "[https://conda.anaconda.org/conda-forge/noarch/filelock-4.4.1-pyh5ded981_0.conda] 1714 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=1, extra_env={"RAPIDS_CONDA_RETRY_404_SLEEP": "1"})
    assert process.returncode == 0
    assert calls == 2
    assert "sleeping for 1 seconds" in process.stderr


def test_gives_up_after_max_retries_on_package_404():
    output = (
        "critical libmamba Transfer finalized, status: 404 "
        "[https://conda.anaconda.org/conda-forge/noarch/filelock-4.4.1-pyh5ded981_0.conda] 1714 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=100)
    assert process.returncode == 1
    assert calls == 3
    assert "reached max retries" in process.stderr


def test_does_not_retry_on_mamba_repodata_404_transfer_status():
    output = "Transfer finalized, status: 404 [https://conda.anaconda.org/x/noarch/repodata.json] 19 bytes"
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 1
    assert calls == 1


def test_does_not_retry_on_mamba_package_4xx_other_than_404_403():
    output = (
        "Transfer finalized, status: 401 "
        "[https://conda.anaconda.org/conda-forge/noarch/filelock-4.4.1-pyh5ded981_0.conda] 19 bytes"
    )
    process, calls = run_rapids_conda_retry(output, fail_times=1)
    assert process.returncode == 1
    assert calls == 1


def test_does_not_retry_on_unrelated_error():
    process, calls = run_rapids_conda_retry("PackagesNotFoundError: pkg", fail_times=1)
    assert process.returncode == 1
    assert calls == 1
    assert "no retryable" in process.stderr


def test_mamba_retry_consumes_retry_options_and_preserves_arguments(tmp_path):
    fake_mamba = tmp_path / "fake-mamba"
    fake_mamba.write_text(
        "#!/bin/bash\n"
        'if [[ $# -ne 4 || $1 != install || $2 != -p || $3 != "/tmp/env with spaces" || $4 != example ]]; then\n'
        '    printf "Unexpected Mamba arguments: <%s>\\n" "$@" >&2\n'
        "    exit 2\n"
        "fi\n"
    )
    fake_mamba.chmod(0o700)

    result = subprocess.run(
        [
            path.join(TOOLS_DIR, "rapids-mamba-retry"),
            "--mambaretry_max_retries=0",
            "--mambaretry_sleep_interval=0",
            "install",
            "-p",
            "/tmp/env with spaces",
            "example",
        ],
        env={
            **os.environ,
            "PATH": f"{TOOLS_DIR}:{os.environ['PATH']}",
            "RAPIDS_MAMBA_BIN": str(fake_mamba),
        },
        text=True,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stdout + result.stderr
