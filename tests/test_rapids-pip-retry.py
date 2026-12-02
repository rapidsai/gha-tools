import os
import stat
import subprocess
import tempfile
from os import path

TOOLS_DIR = path.join(path.dirname(path.realpath(__file__)), "..", "tools")

FAKE_PIP = """#!/bin/bash
count=$(cat "$COUNT_FILE" 2>/dev/null || echo 0)
echo $((count + 1)) > "$COUNT_FILE"
if (( count < FAIL_TIMES )); then
    echo "$FAIL_OUTPUT"
    exit 1
fi
exit 0
"""

READ_TIMEOUT_OUTPUT = (
    "pip._vendor.urllib3.exceptions.ReadTimeoutError: HTTPSConnectionPool(host='pypi.org', port=443): Read timed out."
)


def run_rapids_pip_retry(fail_output, fail_times):
    with tempfile.TemporaryDirectory() as d:
        fake_pip = path.join(d, "fake-pip")
        count_file = path.join(d, "count")
        with open(fake_pip, "w") as f:
            f.write(FAKE_PIP)
        os.chmod(fake_pip, os.stat(fake_pip).st_mode | stat.S_IXUSR)

        env = {
            **os.environ,
            "PATH": f"{TOOLS_DIR}:{os.environ['PATH']}",
            "RAPIDS_PIP_EXE": fake_pip,
            "RAPIDS_PIP_RETRY_MAX": "2",
            "RAPIDS_PIP_RETRY_SLEEP": "0",
            "COUNT_FILE": count_file,
            "FAIL_TIMES": str(fail_times),
            "FAIL_OUTPUT": fail_output,
        }
        process = subprocess.run(
            [path.join(TOOLS_DIR, "rapids-pip-retry"), "install", "pkg"],
            env=env,
            text=True,
            capture_output=True,
        )
        with open(count_file) as f:
            return process, int(f.read())


def test_retries_on_read_timeout_error():
    process, calls = run_rapids_pip_retry(READ_TIMEOUT_OUTPUT, fail_times=1)
    assert process.returncode == 0
    assert calls == 2
    assert "Retrying, found 'ReadTimeoutError' in output..." in process.stderr


def test_gives_up_after_max_retries_on_read_timeout_error():
    process, calls = run_rapids_pip_retry(READ_TIMEOUT_OUTPUT, fail_times=100)
    assert process.returncode == 1
    assert calls == 3
    assert "reached max retries" in process.stderr


def test_does_not_retry_on_unrelated_error():
    process, calls = run_rapids_pip_retry("ERROR: No matching distribution found for pkg", fail_times=1)
    assert process.returncode == 1
    assert calls == 1
    assert "no retryable" in process.stderr
