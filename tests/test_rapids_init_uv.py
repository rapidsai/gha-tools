import base64
import functools
import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest

TOOLS_DIRECTORY = Path(__file__).resolve().parents[1] / "tools"
NIGHTLY_INDEX = "https://pypi.anaconda.org/rapidsai-wheels-nightly/simple"
UV_NAMES = (
    "UV_FIND_LINKS",
    "UV_EXTRA_INDEX_URL",
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_INDEX",
    "UV_CONSTRAINT",
    "UV_INDEX_STRATEGY",
)


def _environment(**updates: str) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("UV_", "PIP_", "RAPIDS_", "NV_GHA_RUNNERS_", "VIRTUAL_ENV"))
    }
    environment["PATH"] = f"{TOOLS_DIRECTORY}:{environment['PATH']}"
    environment.update(updates)
    return environment


def _source_init_uv(*, cwd: Path | None = None, after: str | None = None, **updates: str):
    names = " ".join(UV_NAMES)
    command = f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n' + (
        after or f'for name in {names}; do printf \'%s=%s\\n\' "$name" "${{!name-<unset>}}"; done'
    )
    return subprocess.run(  # noqa: S603 - fixed bash command with a test-controlled environment
        ["/bin/bash", "-c", command],
        env=_environment(**updates),
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )


def _exported(result: subprocess.CompletedProcess[str]) -> dict[str, str]:
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def test_non_candidate_maps_find_links_and_keeps_the_nightly_default():
    exported = _exported(_source_init_uv(PIP_FIND_LINKS="/local/wheels"))

    assert exported["UV_FIND_LINKS"] == "/local/wheels"
    assert exported["UV_EXTRA_INDEX_URL"] == NIGHTLY_INDEX
    assert exported["UV_INDEX_URL"] == "https://pypi.org/simple"
    assert exported["UV_INDEX_STRATEGY"] == "unsafe-best-match"
    assert exported["UV_CONSTRAINT"] == "<unset>"


def test_non_candidate_needs_no_wheelhouse_constraints_or_train():
    exported = _exported(_source_init_uv(UV_INDEX="https://pypi.org/simple", UV_INDEX_STRATEGY="first-index"))

    assert exported["UV_FIND_LINKS"] == "<unset>"
    assert exported["UV_INDEX_STRATEGY"] == "first-index"


def test_explicit_uv_find_links_wins():
    exported = _exported(_source_init_uv(PIP_FIND_LINKS="/pip/wheels", UV_FIND_LINKS="/uv/wheels"))

    assert exported["UV_FIND_LINKS"] == "/uv/wheels"


@pytest.mark.parametrize("separator", ["\n", "\n\n  ", " ", "\t"])
def test_find_links_split_on_any_whitespace_including_newlines(separator):
    exported = _exported(_source_init_uv(PIP_FIND_LINKS=f"/w/one{separator}/w/two\n"))

    assert exported["UV_FIND_LINKS"] == "/w/one,/w/two"


def test_find_links_comma_is_refused():
    result = _source_init_uv(PIP_FIND_LINKS="/w/one\n/w/ex,tra")

    assert result.returncode != 0
    assert "/w/ex,tra contains a comma" in result.stderr
    assert result.stdout == ""


def test_init_uv_leaves_no_helpers_in_the_caller():
    after = "declare -F | grep -c rapids_init_uv || true\nprintf '%s\\n' \"${_rapids_init_uv_status-<unset>}\""
    result = _source_init_uv(after=after)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["0", "<unset>"]


# Real uv resolutions. A fake "PyPI" is served over HTTP from a local directory; the wheelhouse is a local
# find-links directory. Each wheel records where it came from.


def _wheel(directory: Path, name: str, version: str, origin: str) -> Path:
    distribution = name.replace("-", "_")
    info = f"{distribution}-{version}.dist-info"
    files = {
        f"{distribution}_origin.py": f"ORIGIN = {origin!r}\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = []
    for path, content in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(content.encode()).digest()).rstrip(b"=").decode()
        record.append(f"{path},sha256={digest},{len(content)}")
    record.append(f"{info}/RECORD,,")
    files[f"{info}/RECORD"] = "\n".join(record) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    wheel = directory / f"{distribution}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return wheel


def _simple_index(root: Path, wheels: list[Path]) -> None:
    for wheel in wheels:
        project = wheel.name.split("-")[0].replace("_", "-").lower()
        page = root / "simple" / project / "index.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        links = page.read_text() if page.exists() else ""
        page.write_text(links + f'<a href="../../files/{wheel.name}">{wheel.name}</a>\n')


@pytest.fixture
def uv_binary():
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("these tests run real uv resolutions; install uv (CI installs the CI images' pinned version)")
    return uv


@pytest.fixture
def fake_pypi(tmp_path):
    root = tmp_path / "pypi"
    files = root / "files"
    wheels = [
        _wheel(files, "librapid-cu12", "1.0", "pypi"),
        # A newer public release of a train-owned package, as when PyPI already has the release being rebuilt.
        _wheel(files, "librapid-cu12", "1.1", "pypi"),
        _wheel(files, "missing-rapid-cu12", "1.0", "pypi"),
        _wheel(files, "thirdparty", "2.0", "pypi"),
    ]
    _simple_index(root, wheels)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *_: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/simple"
    server.shutdown()
    server.server_close()


def _install(tmp_path, uv_binary, requirement, **updates):
    environment = tmp_path / "venv"
    name = requirement.split("=")[0]
    after = (
        f'"{uv_binary}" venv -q --python "{sys.executable}" "{environment}" || exit 90\n'
        f'"{uv_binary}" pip install --python "{environment}/bin/python" "{requirement}" || exit $?\n'
        f'"{environment}/bin/python" -c "import importlib, importlib.metadata, sys; '
        'print(importlib.import_module(sys.argv[1]).ORIGIN, importlib.metadata.version(sys.argv[2]))" '
        f'"{name.replace("-", "_")}_origin" "{name}"'
    )
    result = _source_init_uv(cwd=tmp_path, after=after, UV_NO_CACHE="1", UV_PYTHON_DOWNLOADS="never", **updates)
    installed = list((environment / "lib").glob("python*/site-packages/*_origin.py"))
    return result, installed


def test_uv_takes_a_wheel_only_find_links_has(tmp_path, uv_binary, fake_pypi):
    # uv ignores PIP_FIND_LINKS, so without the mapping this package cannot be found at all.
    wheelhouse = tmp_path / "wheelhouse"
    _wheel(wheelhouse, "local-only", "1.0", "wheelhouse")

    result, _ = _install(
        tmp_path,
        uv_binary,
        "local-only",
        PIP_FIND_LINKS=str(wheelhouse),
        PIP_INDEX_URL=fake_pypi,
        PIP_EXTRA_INDEX_URL=fake_pypi,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["wheelhouse", "1.0"]


def test_uv_non_candidate_still_takes_the_best_version_across_sources(tmp_path, uv_binary, fake_pypi):
    wheelhouse = tmp_path / "wheelhouse"
    _wheel(wheelhouse, "librapid-cu12", "1.0", "wheelhouse")

    result, _ = _install(
        tmp_path,
        uv_binary,
        "librapid-cu12",
        PIP_FIND_LINKS=str(wheelhouse),
        PIP_INDEX_URL=fake_pypi,
        PIP_EXTRA_INDEX_URL=fake_pypi,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["pypi", "1.1"]
