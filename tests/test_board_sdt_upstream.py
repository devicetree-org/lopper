"""
Tests for where scripts/build-board-sdt.py finds upstream sources.

A board's source.yaml names upstream files by their path in the lopper
tree. They may also live in the `upstream` directory of a lopper data
root, so that they do not have to be carried in the lopper tree.
"""

import importlib.util
import shutil
from pathlib import Path

import pytest

import lopper.datapath as datapath

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / 'scripts' / 'build-board-sdt.py'
XILINX_DTS = 'linux-xlnx/arch/arm64/boot/dts/xilinx'
PREFIX = 'lopper/data/upstream/'

needs_tools = pytest.mark.skipif(
    shutil.which('cpp') is None or shutil.which('dtc') is None,
    reason="flattening a board input requires cpp and dtc")


@pytest.fixture(scope='module')
def script():
    """The script as a module. Its name has hyphens, so it is loaded by path."""
    spec = importlib.util.spec_from_file_location('build_board_sdt', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def no_roots(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg-empty'))
    monkeypatch.delenv(datapath.DATA_PATH_ENV, raising=False)
    datapath.clear_data_roots()


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A data root with an (empty) upstream directory, named in the environment."""
    r = tmp_path / 'root'
    (r / 'upstream').mkdir(parents=True)
    monkeypatch.setenv(datapath.DATA_PATH_ENV, str(r))
    return r.resolve()


def _put(root, rel, text):
    path = root / 'upstream' / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestResolveInput:
    def test_lopper_tree_copy_when_there_are_no_roots(self, script):
        name = f'{PREFIX}{XILINX_DTS}/versal-vck190-revA.dts'
        path, _ = script._resolve_input(name)
        assert path == REPO_ROOT / name
        assert path.is_file()

    def test_data_root_copy_overrides_the_lopper_tree(self, script, root):
        rel = f'{XILINX_DTS}/versal-vck190-revA.dts'
        external = _put(root, rel, '/dts-v1/; / { };\n')
        path, _ = script._resolve_input(PREFIX + rel)
        assert path == external

    def test_file_that_only_a_data_root_carries(self, script, root):
        rel = f'{XILINX_DTS}/only-external.dts'
        external = _put(root, rel, '/dts-v1/; / { };\n')
        path, _ = script._resolve_input(PREFIX + rel)
        assert path == external

    def test_missing_file_reports_everywhere_it_looked(self, script, root):
        path, searched = script._resolve_input(f'{PREFIX}{XILINX_DTS}/nope.dts')
        assert not path.is_file()
        assert searched == [root / 'upstream', script.UPSTREAM_ROOT]

    def test_path_outside_upstream_is_left_alone(self, script, root):
        name = 'lopper/data/boards/versal-vck190/zephyr-input.dts'
        path, _ = script._resolve_input(name)
        assert path == REPO_ROOT / name


class TestResolveInclude:
    def test_lopper_tree_directory_when_there_are_no_roots(self, script):
        name = f'{PREFIX}linux/include'
        assert script._resolve_include(name) == [REPO_ROOT / name]

    def test_split_directory_gives_every_copy_highest_priority_first(self, script, root):
        _put(root, 'linux/include/dt-bindings/x.h', '')
        name = f'{PREFIX}linux/include'
        assert script._resolve_include(name) == [
            root / 'upstream' / 'linux' / 'include', REPO_ROOT / name]

    def test_directory_that_exists_nowhere_is_passed_through(self, script, root):
        name = f'{PREFIX}linux-xlnx/no-such-dir'
        assert script._resolve_include(name) == [REPO_ROOT / name]

    def test_path_outside_upstream_is_left_alone(self, script, root):
        name = 'lopper/data/boards/zephyr-shims'
        assert script._resolve_include(name) == [REPO_ROOT / name]


@needs_tools
class TestFlatten:
    def test_input_and_header_kept_only_in_a_data_root(self, script, root, tmp_path):
        """What relocating a file out of the lopper tree looks like.

        The input and one header exist only in the data root. A second
        header is still in the lopper tree. Both include directories are
        the same source.yaml entry.
        """
        _put(root, 'linux/include/dt-bindings/relocated.h',
             '#define RELOCATED_VALUE 0x5a\n')
        _put(root, f'{XILINX_DTS}/relocated.dts',
             '/dts-v1/;\n'
             '#include <dt-bindings/relocated.h>\n'
             '#include <dt-bindings/gpio/gpio.h>\n'
             '/ {\n'
             '\tmoved = <RELOCATED_VALUE>;\n'
             '\tkept = <GPIO_ACTIVE_LOW>;\n'
             '};\n')
        block = {
            'input': f'{PREFIX}{XILINX_DTS}/relocated.dts',
            'include_paths': [f'{PREFIX}linux/include'],
        }
        out = tmp_path / 'out'
        out.mkdir()

        flat = script._flatten(block, 'relocated', 'linux', out, False)

        text = flat.read_text()
        assert 'moved = <0x5a>' in text
        assert 'kept = <0x01>' in text

    def test_missing_input_names_the_data_path(self, script, tmp_path):
        block = {
            'input': f'{PREFIX}{XILINX_DTS}/nope.dts',
            'include_paths': [],
        }
        with pytest.raises(script.PipelineError) as err:
            script._flatten(block, 'nope', 'linux', tmp_path, False)
        assert 'LOPPER_DATA_PATH' in str(err.value)
        assert str(script.UPSTREAM_ROOT) in str(err.value)
