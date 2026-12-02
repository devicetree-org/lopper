"""
Tests for the input search directories: -I, --input-dirs and
LOPPER_INPUT_DIRS all name directories that input files are found in.

-A and --assist-paths name directories as well. They are documented for
assists, but lopper combines every search directory into one list, so an
input file is found through them too. That is what these tests use to
show the option was taken.
"""

import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SDT = """\
/dts-v1/;
/ {
	#address-cells = <1>;
	#size-cells = <1>;
	model = "before";
};
"""

LOP = """\
/dts-v1/;
/ {
	compatible = "system-device-tree-v1,lop";
	lops {
		lop_0 {
			compatible = "system-device-tree-v1,lop,modify";
			modify = "/:model:after";
		};
	};
};
"""


@pytest.fixture
def inputs(tmp_path):
    """An SDT, and a lop that lives in a directory lopper is not run from."""
    sdt = tmp_path / "sdt.dts"
    sdt.write_text(SDT)
    ext = tmp_path / "ext"
    ext.mkdir()
    (ext / "set-model.dts").write_text(LOP)
    return sdt, ext, tmp_path / "out.dts"


def _run(sdt, out, *args, env=None):
    run_env = dict(os.environ)
    run_env.pop("LOPPER_INPUT_DIRS", None)
    run_env.update(env or {})
    return subprocess.run(
        [sys.executable, os.path.join(REPO, "lopper.py"), "-f", *args,
         "-i", "set-model.dts", str(sdt), str(out)],
        capture_output=True, text=True, cwd=REPO, env=run_env)


def _lop_applied(out):
    return out.exists() and 'model = "after"' in out.read_text()


def test_lop_is_not_found_without_a_search_directory(inputs):
    sdt, _ext, out = inputs
    result = _run(sdt, out)
    assert result.returncode != 0
    assert not _lop_applied(out)


def test_short_option(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, "-I", str(ext))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_long_option_with_equals(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, f"--input-dirs={ext}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_long_option_with_separate_argument(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, "--input-dirs", str(ext))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_environment_variable(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, env={"LOPPER_INPUT_DIRS": str(ext)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_assist_paths_short_option(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, "-A", str(ext))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_assist_paths_long_option_with_equals(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, f"--assist-paths={ext}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)


def test_assist_paths_long_option_with_separate_argument(inputs):
    sdt, ext, out = inputs
    result = _run(sdt, out, "--assist-paths", str(ext))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _lop_applied(out)
