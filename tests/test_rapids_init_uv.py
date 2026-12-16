import base64
import functools
import hashlib
import http.server
import json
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
# Prints every uv setting rapids-init-uv may export, one NAME=value line each.
PRINT_UV = f'for name in {" ".join(UV_NAMES)}; do printf \'%s=%s\\n\' "$name" "${{!name-<unset>}}"; done'
INVALID_VALUES = ["True", "TRUE", "1", "yes", "0", " true", "true "]
# What shared-actions package-escrow-proxy/start.sh exports: one snapshot's PEP 503 index on 127.0.0.1, set for both pip
# and uv, with every extra index cleared.
SNAPSHOT = "5ca49fa907fa8f6b4cf5a6b9e5bdd5429adb743e646e58eda398323ea9a2af3b"
ESCROW_INDEX = f"http://127.0.0.1:41205/pypi/{SNAPSHOT}/simple"
ESCROW = {
    "UV_DEFAULT_INDEX": ESCROW_INDEX,
    "PIP_INDEX_URL": ESCROW_INDEX,
    "UV_EXTRA_INDEX_URL": "",
    "PIP_EXTRA_INDEX_URL": "",
}
# The release train's wheel units. Package names are given as rapids-metadata lists them; wheels carry a CUDA suffix.
TRAIN = {
    "release_units": [
        {
            "id": "wheel:rapid",
            "artifact_family": "wheel",
            "packages": ["librapid", "Missing_Rapid"],
            "matrix": {"cuda": ["12"], "python": ["3.12"]},
        },
        {"id": "conda:rapid", "artifact_family": "conda", "packages": ["conda-only"], "matrix": {"cuda": ["12"]}},
    ]
}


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
    command = f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n' + (after or PRINT_UV)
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


@pytest.fixture
def candidate_inputs(tmp_path):
    """What shared-actions release-candidate-dependencies exports to a wheel candidate row."""
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    constraint = tmp_path / "wheel-constraints.txt"
    constraint.write_text("thirdparty==2.0\n")
    train = tmp_path / "release-train.json"
    train.write_text(json.dumps(TRAIN))
    # mktemp writes the blocking index here, so a test can show that a refused setup left nothing behind.
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    return {
        "PIP_FIND_LINKS": str(wheelhouse),
        "PIP_CONSTRAINT": str(constraint),
        "RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": str(train),
        "TMPDIR": str(temporary),
        "_extra": str(extra),
    }


def _inputs(candidate_inputs, **updates):
    inputs = {key: value for key, value in candidate_inputs.items() if not key.startswith("_")}
    inputs.update(updates)
    return inputs


@pytest.mark.parametrize(
    "candidate",
    [{"RAPIDS_RELEASE_CANDIDATE": "true", "RAPIDS_BUILD_TYPE": "nightly"}, {"RAPIDS_BUILD_TYPE": "release-candidate"}],
)
def test_candidate_uses_the_wheelhouse_and_never_the_nightly_index(candidate_inputs, candidate):
    # A candidate wheel build resolved nightly libucxx-cu12 instead of the train's wheel (release run 46184996552):
    # uv ignored PIP_FIND_LINKS and fell back to the nightly index.
    wheelhouse = candidate_inputs["PIP_FIND_LINKS"]
    extra = candidate_inputs["_extra"]
    exported = _exported(
        _source_init_uv(
            **_inputs(
                candidate_inputs,
                PIP_FIND_LINKS=f"{wheelhouse}  {extra}",
                PIP_INDEX_URL="https://pip-cache.example/simple",
            ),
            **candidate,
        )
    )

    assert exported["UV_FIND_LINKS"] == f"{wheelhouse},{extra}"
    # The only extra index is the local one that hides train-owned names from every other index.
    blocking_index = exported["UV_EXTRA_INDEX_URL"]
    assert blocking_index.startswith("file://")
    assert " " not in blocking_index
    assert "rapidsai" not in blocking_index
    assert exported["UV_INDEX_URL"] == "https://pip-cache.example/simple"
    assert exported["UV_CONSTRAINT"] == candidate_inputs["PIP_CONSTRAINT"]
    assert exported["UV_INDEX_STRATEGY"] == "first-index"


def test_candidate_keeps_an_explicit_non_rapids_extra_index_behind_the_blocking_index(candidate_inputs):
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true",
            **_inputs(candidate_inputs, PIP_EXTRA_INDEX_URL="https://pypi.nvidia.com"),
        )
    )

    blocking_index, nvidia = exported["UV_EXTRA_INDEX_URL"].split(" ")
    assert blocking_index.startswith("file://")
    assert nvidia == "https://pypi.nvidia.com"


def test_candidate_blocking_index_lists_exactly_the_train_wheel_packages(candidate_inputs):
    exported = _exported(_source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", **_inputs(candidate_inputs)))

    root = Path(exported["UV_EXTRA_INDEX_URL"].removeprefix("file://"))
    # Names are normalized as PEP 503 requires; conda-only train packages are not wheel names.
    assert sorted(path.name for path in root.iterdir()) == [
        "librapid",
        "librapid-cu12",
        "missing-rapid",
        "missing-rapid-cu12",
    ]
    for page in root.glob("*/index.html"):
        assert "<a " not in page.read_text()


def test_candidate_blocking_index_tolerates_names_that_already_carry_a_cuda_suffix(tmp_path, candidate_inputs):
    train = tmp_path / "suffixed-train.json"
    train.write_text(
        json.dumps(
            {
                "release_units": [
                    {"artifact_family": "wheel", "packages": ["x", "x-cu12"], "matrix": {"cuda": ["12.9", "13"]}}
                ]
            }
        )
    )
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true", **_inputs(candidate_inputs, RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE=str(train))
        )
    )

    root = Path(exported["UV_EXTRA_INDEX_URL"].removeprefix("file://"))
    assert {"x", "x-cu12", "x-cu13"} <= {path.name for path in root.iterdir()}


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"PIP_FIND_LINKS": None}, "candidate wheel builds need PIP_FIND_LINKS or UV_FIND_LINKS"),
        ({"PIP_FIND_LINKS": "/w/wheel,house"}, "contains a comma"),
        ({"PIP_FIND_LINKS": "/nonexistent/wheelhouse"}, "is not a local directory"),
        ({"PIP_FIND_LINKS": "https://example.com/wheels"}, "is not a local directory"),
        ({"PIP_EXTRA_INDEX_URL": NIGHTLY_INDEX}, "must not use a public RAPIDS"),
        ({"UV_EXTRA_INDEX_URL": NIGHTLY_INDEX}, "must not use a public RAPIDS"),
        ({"UV_INDEX_URL": "https://pypi.anaconda.org/rapidsai-wheels/simple"}, "must not use a public RAPIDS"),
        ({"PIP_CONSTRAINT": None}, "need PIP_CONSTRAINT or UV_CONSTRAINT"),
        ({"PIP_CONSTRAINT": "/nonexistent/constraints.txt"}, "is missing or empty"),
        ({"PIP_CONSTRAINT": "@empty"}, "is missing or empty"),
        ({"RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": None}, "need RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE"),
        ({"RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": "/nonexistent/train.json"}, "cannot read the release train"),
        ({"RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": '{"release_units": 3}'}, "cannot read the release train"),
        (
            {"RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": json.dumps({"release_units": [{"artifact_family": "conda"}]})},
            "names no wheel packages",
        ),
        (
            {
                "RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": json.dumps(
                    {"release_units": [{"artifact_family": "wheel", "packages": ["../escape"], "matrix": {}}]}
                )
            },
            "invalid wheel package name",
        ),
        (
            {
                "RAPIDS_RELEASE_CANDIDATE_TRAIN_FILE": json.dumps(
                    {"release_units": [{"artifact_family": "wheel", "packages": ["ok"], "matrix": {"cuda": ["x/y"]}}]}
                )
            },
            "invalid CUDA version",
        ),
        ({"UV_INDEX_STRATEGY": "unsafe-best-match"}, "need UV_INDEX_STRATEGY=first-index"),
        # UV_DEFAULT_INDEX and UV_INDEX are allowed, but not as a way around the public RAPIDS index rule.
        ({"UV_DEFAULT_INDEX": NIGHTLY_INDEX}, "must not use a public RAPIDS wheel index"),
        ({"UV_INDEX": NIGHTLY_INDEX}, "must not use a public RAPIDS wheel index"),
    ],
)
def test_candidate_refuses_incomplete_or_unsafe_inputs(tmp_path, candidate_inputs, updates, message):
    inputs = _inputs(candidate_inputs)
    for key, value in updates.items():
        if value is None:
            inputs.pop(key, None)
        elif value == "@empty":
            empty = tmp_path / "empty.txt"
            empty.touch()
            inputs[key] = str(empty)
        elif value.startswith("{"):
            train = tmp_path / "bad-train.json"
            train.write_text(value)
            inputs[key] = str(train)
        else:
            inputs[key] = value

    result = _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", **inputs)

    assert result.returncode != 0
    assert message in result.stderr
    # Nothing was exported and no blocking index was written.
    assert result.stdout == ""
    assert list(Path(inputs["TMPDIR"]).iterdir()) == []


@pytest.mark.parametrize("index", [ESCROW_INDEX, f"{ESCROW_INDEX}/"])
def test_candidate_resolves_from_the_package_escrow_index(candidate_inputs, index):
    # cudf's java rows in candidate builds 48895872580 and 49264294304 stopped here: the escrow proxy sets
    # UV_DEFAULT_INDEX, and a guard refused it.
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true",
            **_inputs(candidate_inputs, **{**ESCROW, "UV_DEFAULT_INDEX": index, "PIP_INDEX_URL": index}),
        )
    )

    # The escrow becomes the one index uv falls back to, set one way only, and the local index that hides train-owned
    # names stays first and alone among the extra indexes, so nothing public is added beside the escrow.
    assert exported["UV_INDEX_URL"] == index
    assert exported["UV_DEFAULT_INDEX"] == "<unset>"
    blocking_index = exported["UV_EXTRA_INDEX_URL"]
    assert blocking_index.startswith("file://") and " " not in blocking_index
    assert exported["UV_INDEX_STRATEGY"] == "first-index"
    assert exported["UV_FIND_LINKS"] == candidate_inputs["PIP_FIND_LINKS"]
    assert exported["UV_CONSTRAINT"] == candidate_inputs["PIP_CONSTRAINT"]


def test_candidate_accepts_any_default_index_and_extra_indexes(candidate_inputs):
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true",
            **_inputs(
                candidate_inputs,
                UV_DEFAULT_INDEX="https://mirror.example/simple",
                PIP_INDEX_URL="https://pypi.org/simple",
                UV_EXTRA_INDEX_URL="https://extra.example/simple",
            ),
        )
    )

    # UV_DEFAULT_INDEX wins over the pip setting and is exported one way only. The local index that hides train-owned
    # names is still first among the extra indexes.
    assert exported["UV_INDEX_URL"] == "https://mirror.example/simple"
    assert exported["UV_DEFAULT_INDEX"] == "<unset>"
    blocking_index, extra = exported["UV_EXTRA_INDEX_URL"].split(" ")
    assert blocking_index.startswith("file://")
    assert extra == "https://extra.example/simple"
    assert exported["UV_INDEX_STRATEGY"] == "first-index"


def test_candidate_leaves_uv_index_alone(candidate_inputs):
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true", **_inputs(candidate_inputs, UV_INDEX="https://named.example/simple")
        )
    )

    assert exported["UV_INDEX"] == "https://named.example/simple"
    assert exported["UV_EXTRA_INDEX_URL"].startswith("file://")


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


def test_explicit_uv_find_links_wins(candidate_inputs):
    exported = _exported(
        _source_init_uv(
            RAPIDS_RELEASE_CANDIDATE="true", **_inputs(candidate_inputs, UV_FIND_LINKS=candidate_inputs["_extra"])
        )
    )

    assert exported["UV_FIND_LINKS"] == candidate_inputs["_extra"]


@pytest.mark.parametrize("separator", ["\n", "\n\n  ", " ", "\t"])
def test_find_links_split_on_any_whitespace_including_newlines(candidate_inputs, separator):
    # `read -r -a` consumed one line, so every location after the first newline was silently dropped.
    find_links = f"{candidate_inputs['PIP_FIND_LINKS']}{separator}{candidate_inputs['_extra']}\n"
    exported = _exported(
        _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", **_inputs(candidate_inputs, PIP_FIND_LINKS=find_links))
    )

    assert exported["UV_FIND_LINKS"] == ",".join(find_links.split())


def test_find_links_comma_on_a_later_line_is_refused(candidate_inputs):
    result = _source_init_uv(
        RAPIDS_RELEASE_CANDIDATE="true",
        **_inputs(candidate_inputs, PIP_FIND_LINKS=f"{candidate_inputs['PIP_FIND_LINKS']}\n/w/ex,tra"),
    )

    assert result.returncode != 0
    assert "/w/ex,tra contains a comma" in result.stderr
    assert result.stdout == ""


def test_sourcing_twice_keeps_one_working_configuration(candidate_inputs):
    twice = f'source "{TOOLS_DIRECTORY / "rapids-init-uv"}" || exit $?\n{PRINT_UV}'
    exported = _exported(_source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", after=twice, **_inputs(candidate_inputs)))

    assert exported["UV_INDEX_STRATEGY"] == "first-index"
    assert all(index.startswith("file://") for index in exported["UV_EXTRA_INDEX_URL"].split(" "))


@pytest.mark.parametrize("value", INVALID_VALUES)
def test_invalid_candidate_flag_stops_before_exporting_anything(candidate_inputs, value):
    result = _source_init_uv(RAPIDS_RELEASE_CANDIDATE=value, **_inputs(candidate_inputs))

    assert result.returncode != 0
    assert "invalid RAPIDS_RELEASE_CANDIDATE" in result.stderr
    # Nothing was exported, so the caller never reached a nightly-indexed uv.
    assert result.stdout == ""


def test_sourcing_does_not_leak_helpers_into_the_caller(candidate_inputs):
    leaked = 'declare -F | grep -c rapids_init_uv || true\nprintf "%s\\n" "${_rapids_init_uv_status-<unset>}"'
    result = _source_init_uv(RAPIDS_RELEASE_CANDIDATE="true", after=leaked, **_inputs(candidate_inputs))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["0", "<unset>"]


# Real uv resolutions. A fake "PyPI" is served over HTTP from a local directory; the train's wheelhouse is a local
# find-links directory, as in a candidate row. Each wheel records where it came from.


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


def _candidate(candidate_inputs, fake_pypi, **updates):
    return {"RAPIDS_RELEASE_CANDIDATE": "true", **_inputs(candidate_inputs, PIP_INDEX_URL=fake_pypi), **updates}


def test_uv_candidate_takes_a_train_package_from_the_wheelhouse_not_a_newer_index_release(
    tmp_path, uv_binary, fake_pypi, candidate_inputs
):
    _wheel(Path(candidate_inputs["PIP_FIND_LINKS"]), "librapid-cu12", "1.0", "wheelhouse")

    result, _ = _install(tmp_path, uv_binary, "librapid-cu12", **_candidate(candidate_inputs, fake_pypi))

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["wheelhouse", "1.0"]


def test_uv_candidate_takes_a_same_version_train_package_from_the_wheelhouse(
    tmp_path, uv_binary, fake_pypi, candidate_inputs
):
    _wheel(Path(candidate_inputs["PIP_FIND_LINKS"]), "librapid-cu12", "1.0", "wheelhouse")

    result, _ = _install(tmp_path, uv_binary, "librapid-cu12==1.0", **_candidate(candidate_inputs, fake_pypi))

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["wheelhouse", "1.0"]


def test_uv_candidate_fails_for_a_train_package_missing_from_the_wheelhouse(
    tmp_path, uv_binary, fake_pypi, candidate_inputs
):
    result, installed = _install(tmp_path, uv_binary, "missing-rapid-cu12", **_candidate(candidate_inputs, fake_pypi))

    assert result.returncode != 0
    assert "missing-rapid-cu12" in result.stderr
    assert "unsatisfiable" in result.stderr
    assert installed == []


def test_uv_candidate_still_takes_third_party_packages_from_the_index(tmp_path, uv_binary, fake_pypi, candidate_inputs):
    result, _ = _install(tmp_path, uv_binary, "thirdparty", **_candidate(candidate_inputs, fake_pypi))

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["pypi", "2.0"]


def test_uv_candidate_accepts_a_same_run_wheel_named_by_a_url_constraint(
    tmp_path, uv_binary, fake_pypi, candidate_inputs
):
    # Projects pin wheels built earlier in the same run with `name @ file://...` lines in PIP_CONSTRAINT.
    same_run = _wheel(tmp_path / "same-run", "missing-rapid-cu12", "1.0", "same-run")
    with open(candidate_inputs["PIP_CONSTRAINT"], "a") as constraints:
        constraints.write(f"missing-rapid-cu12 @ {same_run.as_uri()}\n")

    result, _ = _install(tmp_path, uv_binary, "missing-rapid-cu12", **_candidate(candidate_inputs, fake_pypi))

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["same-run", "1.0"]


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
