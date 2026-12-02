"""
Tests for scripts/sync-upstream.py --target: syncing upstream sources
into a directory other than the lopper tree.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / 'scripts' / 'sync-upstream.py'
MANIFEST = REPO_ROOT / 'scripts' / 'upstream-manifest.yaml'
IN_TREE = REPO_ROOT / 'lopper' / 'data' / 'upstream'
SOURCE = 'linux-xlnx'

pytestmark = pytest.mark.skipif(
    shutil.which('git') is None, reason="sync-upstream.py needs git")


def _source_files():
    manifest = yaml.safe_load(MANIFEST.read_text())
    files = set()
    for board in manifest['boards'].values():
        files.update((board.get('files') or {}).get(SOURCE) or [])
    return sorted(files), manifest['sources'][SOURCE]


@pytest.fixture
def checkout(tmp_path):
    """A clean git checkout holding every file the manifest lists for SOURCE."""
    files, meta = _source_files()
    src = tmp_path / 'src'
    for rel in files:
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"/* {rel} */\n")
    git = ['git', '-c', 'user.name=test', '-c', 'user.email=test@example.com']
    for args in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'files']):
        subprocess.run(git + args, cwd=src, check=True, capture_output=True)
    return src, files, meta


def _sync(src, meta, *args):
    env = dict(os.environ)
    env[meta['env_var']] = str(src)
    return subprocess.run(
        [sys.executable, str(SCRIPT), '--only', SOURCE, *args],
        capture_output=True, text=True, env=env)


def _snapshot(directory):
    return {p.relative_to(directory): p.read_bytes()
            for p in sorted(directory.rglob('*')) if p.is_file()}


def test_target_receives_the_files_and_the_lopper_tree_is_untouched(
        checkout, tmp_path):
    src, files, meta = checkout
    target = tmp_path / 'data-root' / 'upstream'
    before = _snapshot(IN_TREE)

    result = _sync(src, meta, '--target', str(target))

    assert result.returncode == 0, result.stdout + result.stderr
    synced = target / meta['target_subdir']
    for rel in files:
        assert (synced / rel).read_text() == f"/* {rel} */\n"
    assert (synced / '.source').is_file()
    assert _snapshot(IN_TREE) == before


def test_target_only_replaces_the_subdirectory_of_the_source(checkout, tmp_path):
    src, _files, meta = checkout
    target = tmp_path / 'upstream'
    other = target / 'something-else' / 'keep.txt'
    other.parent.mkdir(parents=True)
    other.write_text('keep')
    stale = target / meta['target_subdir'] / 'stale.txt'
    stale.parent.mkdir(parents=True)
    stale.write_text('stale')

    result = _sync(src, meta, '--target', str(target))

    assert result.returncode == 0, result.stdout + result.stderr
    assert other.read_text() == 'keep'
    assert not stale.exists()


def test_dry_run_with_a_target_writes_nothing(checkout, tmp_path):
    src, _files, meta = checkout
    target = tmp_path / 'upstream'

    result = _sync(src, meta, '--target', str(target), '--dry-run')

    assert result.returncode == 0, result.stdout + result.stderr
    assert str(target) in result.stdout
    assert not target.exists()
