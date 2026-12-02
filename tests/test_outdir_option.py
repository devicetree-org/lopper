"""
Tests for the output directory option: -O and --outdir both name the
directory output files are written to.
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
	model = "outdir";
};
"""


@pytest.fixture
def layout(tmp_path):
    """An SDT, a directory to run from, and a separate output directory."""
    sdt = tmp_path / "sdt.dts"
    sdt.write_text(SDT)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    outdir = tmp_path / "out"
    outdir.mkdir()
    return sdt, cwd, outdir


def _run(sdt, cwd, *args):
    return subprocess.run(
        [sys.executable, os.path.join(REPO, "lopper.py"), "-f", *args,
         str(sdt), "result.dts"],
        capture_output=True, text=True, cwd=cwd)


def _written_to(outdir, cwd):
    return (outdir / "result.dts").is_file() and not (cwd / "result.dts").exists()


def test_output_goes_to_the_current_directory_by_default(layout):
    sdt, cwd, outdir = layout
    result = _run(sdt, cwd)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (cwd / "result.dts").is_file()
    assert not (outdir / "result.dts").exists()


def test_short_option(layout):
    sdt, cwd, outdir = layout
    result = _run(sdt, cwd, "-O", str(outdir))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _written_to(outdir, cwd)


def test_long_option_with_equals(layout):
    sdt, cwd, outdir = layout
    result = _run(sdt, cwd, f"--outdir={outdir}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _written_to(outdir, cwd)


def test_long_option_with_separate_argument(layout):
    sdt, cwd, outdir = layout
    result = _run(sdt, cwd, "--outdir", str(outdir))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _written_to(outdir, cwd)
