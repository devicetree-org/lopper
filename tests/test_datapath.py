"""
Tests for lopper.datapath: the ordered search path for data that lives
outside the lopper repository.
"""

import os
import subprocess
import sys

import pytest

import lopper.datapath as datapath


@pytest.fixture(autouse=True)
def isolated_roots(tmp_path, monkeypatch):
    """Start every test with no roots: empty XDG dir, no env, none registered."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg-empty'))
    monkeypatch.delenv(datapath.DATA_PATH_ENV, raising=False)
    datapath.clear_data_roots()
    yield
    datapath.clear_data_roots()


def _mkroot(tmp_path, name, subdir=None, files=()):
    root = tmp_path / name
    target = root / subdir if subdir else root
    target.mkdir(parents=True)
    for f in files:
        (target / f).write_text(name)
    return str(root)


class TestDataRoots:
    def test_no_roots_by_default(self):
        assert datapath.data_roots() == []

    def test_user_directory_is_a_root_when_present(self, tmp_path, monkeypatch):
        xdg = tmp_path / 'xdg'
        (xdg / 'lopper').mkdir(parents=True)
        monkeypatch.setenv('XDG_CONFIG_HOME', str(xdg))
        assert datapath.data_roots() == [os.path.realpath(xdg / 'lopper')]

    def test_env_roots_in_order(self, tmp_path, monkeypatch):
        a = _mkroot(tmp_path, 'a')
        b = _mkroot(tmp_path, 'b')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, f"{a}:{b}")
        assert datapath.data_roots() == [os.path.realpath(a), os.path.realpath(b)]

    def test_priority_is_user_then_env_then_registered(self, tmp_path, monkeypatch):
        xdg = tmp_path / 'xdg'
        (xdg / 'lopper').mkdir(parents=True)
        monkeypatch.setenv('XDG_CONFIG_HOME', str(xdg))
        env = _mkroot(tmp_path, 'env')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, env)
        reg = _mkroot(tmp_path, 'reg')
        datapath.add_data_root(reg)
        assert datapath.data_roots() == [
            os.path.realpath(xdg / 'lopper'),
            os.path.realpath(env),
            os.path.realpath(reg),
        ]

    def test_missing_env_root_is_skipped(self, tmp_path, monkeypatch):
        a = _mkroot(tmp_path, 'a')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, f"{tmp_path / 'nope'}:{a}")
        assert datapath.data_roots() == [os.path.realpath(a)]

    def test_missing_registered_root_is_not_registered(self, tmp_path):
        datapath.add_data_root(str(tmp_path / 'nope'))
        assert datapath.data_roots() == []

    def test_repeated_root_keeps_highest_priority_position(self, tmp_path, monkeypatch):
        a = _mkroot(tmp_path, 'a')
        b = _mkroot(tmp_path, 'b')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, f"{a}:{b}")
        datapath.add_data_root(a)
        assert datapath.data_roots() == [os.path.realpath(b), os.path.realpath(a)]


class TestDataDirs:
    def test_bundled_only_when_no_roots(self, tmp_path):
        bundled = _mkroot(tmp_path, 'bundled')
        assert datapath.data_dirs('bindings', bundled) == [os.path.realpath(bundled)]

    def test_bundled_is_lowest_priority(self, tmp_path, monkeypatch):
        bundled = _mkroot(tmp_path, 'bundled')
        ext = _mkroot(tmp_path, 'ext', 'bindings')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, ext)
        assert datapath.data_dirs('bindings', bundled) == [
            os.path.realpath(bundled),
            os.path.realpath(os.path.join(ext, 'bindings')),
        ]

    def test_root_without_the_collection_is_skipped(self, tmp_path, monkeypatch):
        ext = _mkroot(tmp_path, 'ext', 'upstream')
        monkeypatch.setenv(datapath.DATA_PATH_ENV, ext)
        assert datapath.data_dirs('bindings') == []

    def test_missing_bundled_directory_is_skipped(self, tmp_path):
        assert datapath.data_dirs('bindings', str(tmp_path / 'nope')) == []


class TestDataFind:
    def test_external_copy_overrides_bundled(self, tmp_path, monkeypatch):
        bundled = _mkroot(tmp_path, 'bundled', files=['x.yaml'])
        ext = _mkroot(tmp_path, 'ext', 'bindings', files=['x.yaml'])
        monkeypatch.setenv(datapath.DATA_PATH_ENV, ext)
        found = datapath.data_find('x.yaml', 'bindings', bundled)
        assert found == os.path.join(os.path.realpath(ext), 'bindings', 'x.yaml')

    def test_falls_back_to_bundled(self, tmp_path, monkeypatch):
        bundled = _mkroot(tmp_path, 'bundled', files=['x.yaml'])
        ext = _mkroot(tmp_path, 'ext', 'bindings', files=['other.yaml'])
        monkeypatch.setenv(datapath.DATA_PATH_ENV, ext)
        found = datapath.data_find('x.yaml', 'bindings', bundled)
        assert found == os.path.join(os.path.realpath(bundled), 'x.yaml')

    def test_later_root_wins(self, tmp_path, monkeypatch):
        a = _mkroot(tmp_path, 'a', 'bindings', files=['x.yaml'])
        b = _mkroot(tmp_path, 'b', 'bindings', files=['x.yaml'])
        monkeypatch.setenv(datapath.DATA_PATH_ENV, f"{a}:{b}")
        found = datapath.data_find('x.yaml', 'bindings')
        assert found == os.path.join(os.path.realpath(b), 'bindings', 'x.yaml')

    def test_not_found_anywhere(self, tmp_path):
        assert datapath.data_find('x.yaml', 'bindings') is None


class TestDataDirOption:
    """--data-dir registers a root; a missing one warns and the run goes on."""

    def _run(self, *args):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return subprocess.run(
            [sys.executable, os.path.join(repo, 'lopper.py'), *args],
            capture_output=True, text=True, cwd=repo)

    def test_option_is_accepted(self, tmp_path):
        root = _mkroot(tmp_path, 'root')
        result = self._run('--data-dir', root, '--help')
        assert result.returncode == 0
        assert '--data-dir' in result.stdout

    def test_missing_directory_warns(self, tmp_path):
        result = self._run('--data-dir', str(tmp_path / 'nope'), '--help')
        assert result.returncode == 0
        assert 'not found' in (result.stdout + result.stderr)
