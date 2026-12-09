"""
Tests for --list-assists and --list-lops: what lopper can find, and what
each item says about itself.

The rules being held to: an entry comes from what a file declares, never
from what it is called; nothing is required of an assist or a lop for it
to be listed; and what is missing is left empty, not treated as an error.
"""

import json
import os
import subprocess
import sys

import pytest

import lopper
from lopper import listing

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOPPER_DIR = os.path.dirname(lopper.__file__)

ASSIST = '''\
"""Does a thing to a tree.

More detail that is not the summary.
"""
import re

def usage():
    print("Usage: thing [OPTION]")
    print("  -x   do it harder")

def is_compat(node, compat_string_to_test):
    if re.search("vendor,thing-v1", compat_string_to_test):
        return thing
    if re.search("module,thing", compat_string_to_test):
        return thing
    return ""

def thing(tgt_node, sdt, options):
    return True
'''

BARE_ASSIST = '''\
import re

def is_compat(node, compat_string_to_test):
    if re.search("module,bare", compat_string_to_test):
        return run
    return ""

def run(tgt_node, sdt, options):
    return True
'''

# shares the name, answers yes or no, and is not an assist
LIBRARY = '''\
def is_compat(node, compat_string):
    if compat_string in node.type:
        return True
    return False
'''


def _write(directory, name, text):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text)
    return path


def _by_name(entries):
    return {e["name"]: e for e in entries}


class TestAssists:
    def test_entry_is_built_from_what_the_file_declares(self, tmp_path):
        _write(tmp_path, "thing.py", ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["name"] == "thing"
        assert entry["ids"] == ["vendor,thing-v1", "module,thing"]
        assert entry["description"] == "Does a thing to a tree."
        assert entry["has_usage"] is True
        assert entry["usage"] == "Usage: thing [OPTION]\n  -x   do it harder"
        assert entry["error"] is None

    def test_the_file_name_decides_nothing(self, tmp_path):
        """Named for something else entirely, it is listed by what it declares."""
        _write(tmp_path, "unrelated_name.py", ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["name"] == "unrelated_name"
        assert entry["ids"] == ["vendor,thing-v1", "module,thing"]

    def test_nothing_is_required_of_an_assist(self, tmp_path):
        """No docstring and no usage(): listed, with those fields empty."""
        _write(tmp_path, "bare.py", BARE_ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["ids"] == ["module,bare"]
        assert entry["description"] == ""
        assert entry["has_usage"] is False
        assert entry["usage"] is None
        assert entry["error"] is None

    def test_a_helper_that_shares_the_name_is_not_an_assist(self, tmp_path):
        _write(tmp_path, "helpers.py", LIBRARY)
        _write(tmp_path, "plain.py", "def something():\n    pass\n")

        assert listing.list_assists([str(tmp_path)]) == []

    def test_ids_built_at_run_time_are_not_guessed(self, tmp_path):
        _write(tmp_path, "dynamic.py",
               "import re\nPREFIX = 'vendor'\n"
               "def is_compat(node, c):\n"
               "    if re.search(PREFIX + ',dyn', c):\n"
               "        return run\n"
               "    return ''\n"
               "def run(t, s, o):\n    return True\n")
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["name"] == "dynamic"
        assert entry["ids"] == []
        assert "(none declared as literals)" in listing.format_text([entry])

    def test_an_assist_that_cannot_be_loaded_is_still_listed(self, tmp_path):
        _write(tmp_path, "needs.py",
               "import a_module_that_is_not_installed_anywhere\n" + ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["ids"] == ["vendor,thing-v1", "module,thing"]
        assert entry["usage"] is None
        assert "could not be loaded" in entry["error"]
        assert "a_module_that_is_not_installed_anywhere" in entry["error"]

    def test_an_outside_assist_can_use_lopper_libraries_by_bare_name(self, tmp_path):
        """Loaded with the same search path lopper gives an assist it runs.

        Assists import lopper's libraries without a package prefix, which
        works because lopper adds its own directories before loading one.
        An assist kept elsewhere has to load here on the same terms.
        """
        _write(tmp_path, "outside.py", "import common_utils\n" + ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["error"] is None
        assert entry["usage"].startswith("Usage: thing [OPTION]")

    def test_listing_leaves_the_calling_process_alone(self, tmp_path):
        """Loading an assist runs it, so it is not done in this process.

        Assists change the module search path and register loggers as they
        are imported. A process that asked for a listing must come out of
        it as it went in.
        """
        import logging
        _write(tmp_path, "thing.py",
               "import logging, sys\n"
               "logging.getLogger('listing-test-logger').propagate = False\n"
               "sys.path.append('/listing-test-path')\n" + ASSIST)
        path_before = list(sys.path)
        modules_before = set(sys.modules)

        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["usage"].startswith("Usage: thing [OPTION]")
        assert sys.path == path_before
        assert set(sys.modules) == modules_before
        assert "listing-test-logger" not in logging.root.manager.loggerDict

    def test_an_assist_that_ends_the_loader_does_not_end_the_listing(self, tmp_path):
        _write(tmp_path, "a_fine.py", ASSIST)
        _write(tmp_path, "b_dies.py", "import os\nos._exit(3)\n" + ASSIST)
        _write(tmp_path, "c_after.py", ASSIST)

        entries = _by_name(listing.list_assists([str(tmp_path)]))

        assert sorted(entries) == ["a_fine", "b_dies", "c_after"]
        assert all(e["ids"] == ["vendor,thing-v1", "module,thing"] for e in entries.values())
        assert entries["a_fine"]["usage"].startswith("Usage: thing [OPTION]")
        assert entries["a_fine"]["error"] is None
        assert "the loader exited (3)" in entries["b_dies"]["error"]
        assert "the loader exited (3)" in entries["c_after"]["error"]

    def test_a_usage_that_exits_still_gives_its_text(self, tmp_path):
        _write(tmp_path, "exits.py",
               ASSIST.replace('print("  -x   do it harder")',
                              'print("  -x   do it harder")\n    import sys\n    sys.exit(1)'))
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["usage"].startswith("Usage: thing [OPTION]")
        assert entry["error"] is None

    def test_a_file_that_does_not_parse_is_listed_with_the_reason(self, tmp_path):
        _write(tmp_path, "broken.py", "def is_compat(node, c):\n    return (\n")
        (entry,) = listing.list_assists([str(tmp_path)])

        assert entry["name"] == "broken"
        assert "could not be read" in entry["error"]

    def test_nothing_is_run_when_loading_is_turned_off(self, tmp_path):
        marker = tmp_path / "was-run"
        _write(tmp_path, "thing.py",
               f"open({str(marker)!r}, 'w').close()\n" + ASSIST)
        (entry,) = listing.list_assists([str(tmp_path)], load=False)

        assert not marker.exists()
        assert entry["ids"] == ["vendor,thing-v1", "module,thing"]
        assert entry["has_usage"] is True
        assert entry["usage"] is None

    def test_an_assist_without_usage_is_never_loaded(self, tmp_path):
        marker = tmp_path / "was-run"
        _write(tmp_path, "bare.py",
               f"open({str(marker)!r}, 'w').close()\n" + BARE_ASSIST)
        listing.list_assists([str(tmp_path)])

        assert not marker.exists()

    def test_first_directory_wins_as_it_does_when_lopper_runs_one(self, tmp_path):
        _write(tmp_path / "first", "thing.py", ASSIST.replace("vendor,thing-v1", "vendor,first"))
        _write(tmp_path / "second", "thing.py", ASSIST.replace("vendor,thing-v1", "vendor,second"))
        _write(tmp_path / "second", "bare.py", BARE_ASSIST)

        entries = _by_name(listing.list_assists(
            [str(tmp_path / "first"), str(tmp_path / "second")]))

        assert sorted(entries) == ["bare", "thing"]
        assert entries["thing"]["ids"][0] == "vendor,first"

    def test_missing_directories_are_ignored(self, tmp_path):
        _write(tmp_path, "bare.py", BARE_ASSIST)
        entries = listing.list_assists([str(tmp_path / "nope"), "", str(tmp_path)])

        assert [e["name"] for e in entries] == ["bare"]


class TestShippedAssists:
    @pytest.fixture(scope="class")
    def shipped(self):
        return _by_name(listing.list_assists(
            [LOPPER_DIR, os.path.join(LOPPER_DIR, "assists")]))

    def test_the_library_is_not_listed(self, shipped):
        assert "lopper_lib" not in shipped
        assert "common_utils" not in shipped

    def test_semantic_and_module_ids(self, shipped):
        assert shipped["domain_access"]["ids"] == [
            "access-domain,domain-v1", "module,.*domain_access"]
        assert shipped["grep"]["ids"] == ["module,grep"]

    def test_every_shipped_assist_declares_its_ids_as_literals(self, shipped):
        assert [n for n, e in shipped.items() if not e["ids"]] == []

    def test_usage_is_captured_where_there_is_one(self, shipped):
        entry = shipped["sdt_devices"]
        assert entry["usage"].startswith("Usage: sdt_devices")
        assert entry["description"]


LOP_DTS = """\
/*
 * Copyright (c) 2026 Somebody.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 *
 * @brief lop behavior summary
 *
 * Description:
 * - Renames the widget node and
 *   points its users at the new one.
 *
 * Key Operations:
 * - modify, select-v1
 */

/dts-v1/;

/ {
        compatible = "system-device-tree-v1,lop";
        lops {
                compatible = "system-device-tree-v1,lop";
                lop_0 {
                        compatible = "system-device-tree-v1,lop,select-v1";
                };
                lop_1 {
                        compatible = "system-device-tree-v1,lop,modify";
                };
                lop_2 {
                        compatible = "system-device-tree-v1,lop,modify";
                };
        };
};
"""

LOP_YAML = """\
# Description: Sets the model from yaml.
compatible: [ "system-device-tree-v1,lop" ]
lops:
  lop_0:
    compatible: [ "system-device-tree-v1,lop,modify" ]
"""


class TestLops:
    def test_entry_is_built_from_the_content(self, tmp_path):
        _write(tmp_path, "rename-widget.dts", LOP_DTS)
        (entry,) = listing.list_lops([str(tmp_path)])

        assert entry["name"] == "rename-widget.dts"
        assert entry["operations"] == ["modify", "select-v1"]
        assert entry["description"] == \
            "Renames the widget node and points its users at the new one."

    def test_a_lop_is_a_lop_by_content_whatever_its_format(self, tmp_path):
        _write(tmp_path, "anything.yaml", LOP_YAML)
        _write(tmp_path, "board.dts", "/dts-v1/;\n/ { model = \"a board\"; };\n")
        _write(tmp_path, "notes.yaml", "domains:\n  d:\n    compatible: openamp,domain-v1\n")

        (entry,) = listing.list_lops([str(tmp_path)])

        assert entry["name"] == "anything.yaml"
        assert entry["operations"] == ["modify"]
        assert entry["description"] == "Sets the model from yaml."

    def test_nothing_is_required_of_a_lop(self, tmp_path):
        _write(tmp_path, "plain.dts",
               '/dts-v1/;\n/ { compatible = "system-device-tree-v1,lop"; };\n')
        (entry,) = listing.list_lops([str(tmp_path)])

        assert entry["operations"] == []
        assert entry["description"] == ""

    def test_shipped_lops(self):
        entries = _by_name(listing.list_lops([os.path.join(LOPPER_DIR, "lops")]))

        assert "README" not in entries
        assert "%.yaml.lop" in entries
        assert "assist-v1" in entries["lop-a72-imux.dts"]["operations"]
        assert entries["lop-a72-imux.dts"]["description"].startswith("Adjusts A72")


def _lopper(*args, env=None):
    run_env = dict(os.environ)
    run_env.pop("LOPPER_INPUT_DIRS", None)
    run_env.update(env or {})
    return subprocess.run([sys.executable, os.path.join(REPO, "lopper.py"), *args],
                          capture_output=True, text=True, cwd=REPO, env=run_env)


class TestCommandLine:
    def test_no_system_device_tree_is_needed(self):
        result = _lopper("--list-assists")

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.startswith("assists (")
        assert "\n  domain_access\n" in result.stdout
        assert "answers: access-domain,domain-v1, module,.*domain_access" in result.stdout
        assert "lopper_lib" not in result.stdout

    def test_lops(self):
        result = _lopper("--list-lops")

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.startswith("lops (")
        assert "lop-a72-imux.dts" in result.stdout
        assert "assists (" not in result.stdout

    def test_both_as_json(self):
        result = _lopper("--list-assists", "--list-lops", "--list-format", "json")

        assert result.returncode == 0, result.stdout + result.stderr
        data = json.loads(result.stdout)
        assert set(data) == {"assists", "lops"}
        assert {"name", "path", "ids", "description", "has_usage", "usage",
                "error"} == set(data["assists"][0])
        assert {"name", "path", "operations", "description"} == set(data["lops"][0])

    def test_json_holds_only_what_was_asked_for(self):
        data = json.loads(_lopper("--list-lops", "--list-format=json").stdout)
        assert set(data) == {"lops"}

    def test_assists_and_lops_outside_lopper_are_found(self, tmp_path):
        _write(tmp_path / "mine", "thing.py", ASSIST)
        _write(tmp_path / "mine", "rename-widget.dts", LOP_DTS)

        for args, env in ((("-A", str(tmp_path / "mine")), None),
                          (("-I", str(tmp_path / "mine")), None),
                          ((), {"LOPPER_INPUT_DIRS": str(tmp_path / "mine")})):
            data = json.loads(_lopper(*args, "--list-assists", "--list-lops",
                                      "--list-format", "json", env=env).stdout)
            assert "thing" in _by_name(data["assists"]), args
            assert "rename-widget.dts" in _by_name(data["lops"]), args

    def test_unknown_format_is_refused(self):
        result = _lopper("--list-assists", "--list-format", "xml")

        assert result.returncode != 0
        assert '"text" or "json"' in result.stdout + result.stderr
