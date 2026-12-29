"""
Pytest migration of lops_sanity_test() from lopper_sanity.py

This module contains tests for Lopper Operations (lops) - declarative transformation rules.
Tests node/property modifications, additions, deletions, and output operations.
Migrated from lopper_sanity.py lines 2172-2305.

Copyright (c) 2019,2020 Xilinx Inc. All rights reserved.
Copyright (C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.

SPDX-License-Identifier: BSD-3-Clause

Author:
    Bruce Ashfield <bruce.ashfield@amd.com>
"""

import os
import re
import pytest
from pathlib import Path


class TestLopsNodeDeletion:
    """Test lops node deletion operations.

    Reference: lopper_sanity.py:2188-2192
    """

    def test_node_deletion(self, lops_device_tree):
        """Test that lop can delete a node."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            # Node should be deleted (count should be 0)
            count = content.count("anode_to_delete")

        assert count == 0, f"Node 'anode_to_delete' should be deleted, found {count} occurrences"


class TestLopsNodeRename:
    """Test lops node rename operations.

    Reference: lopper_sanity.py:2194-2198
    """

    def test_node_rename(self, lops_device_tree):
        """Test that lop can rename a node."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("cpus_a72")

        assert count == 1, f"Node 'cpus_a72' should exist once, found {count} occurrences"


class TestLopsPropertyRemoval:
    """Test lops property removal operations.

    Reference: lopper_sanity.py:2200-2210
    """

    def test_property_remove(self, lops_device_tree):
        """Test that lop can remove a property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("no-access")

        assert count == 0, f"Property 'no-access' should be removed, found {count} occurrences"

    def test_nested_node_deletion(self, lops_device_tree):
        """Test that lop can delete a nested node."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("nested-node")

        assert count == 0, f"Node 'nested-node' should be deleted, found {count} occurrences"


class TestLopsNodeAddition:
    """Test lops node addition operations.

    Reference: lopper_sanity.py:2212-2220
    """

    def test_node_add(self, lops_device_tree):
        """Test that lop can add a new node."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            zynqmp_rpu_count = content.count("zynqmp-rpu")
            cpu_count = content.count("__cpu__")

        assert zynqmp_rpu_count == 1, f"Node 'zynqmp-rpu' should exist once, found {zynqmp_rpu_count}"
        assert cpu_count == 1, f"Node '__cpu__' should exist once, found {cpu_count}"


class TestLopsPropertyModification:
    """Test lops property modification operations.

    Reference: lopper_sanity.py:2222-2232
    """

    def test_new_node_property_modify(self, lops_device_tree):
        """Test modifying a property on a newly added node."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("lopper-mboxes")

        assert count == 1, f"Property 'lopper-mboxes' should exist once, found {count}"

    def test_root_property_modify(self, lops_device_tree):
        """Test modifying a root node property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count('model = "this is a test"')

        assert count == 1, f"Modified model property should exist once, found {count}"


class TestLopsSelectiveOutput:
    """Test lops selective node output operations.

    Reference: lopper_sanity.py:2234-2244
    """

    def test_node_selective_output(self, lops_device_tree):
        """Test that lop can output specific nodes to a file."""
        # Output files are written to outdir, not /tmp/
        output_file = os.path.join(lops_device_tree.outdir, "openamp-test.dts")

        with open(output_file) as f:
            content = f.read()
            count = content.count("zynqmp-rpu")

        assert count == 1, f"Selective output should contain 'zynqmp-rpu' once, found {count}"

    def test_node_regex_output(self, lops_device_tree):
        """Test that lop can output nodes matching regex pattern."""
        # Output files are written to outdir, not /tmp/
        output_file = os.path.join(lops_device_tree.outdir, "linux-amba.dts")

        with open(output_file) as f:
            content = f.read()
            count = len(re.findall(r".*amba.*{", content))

        assert count == 2, f"Regex output should contain 2 amba nodes, found {count}"


class TestLopsPropertyAddition:
    """Test lops property addition operations.

    Reference: lopper_sanity.py:2246-2256
    """

    def test_property_add(self, lops_device_tree):
        """Test that lop can add a new property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("pnode-id =")

        assert count == 1, f"Property 'pnode-id' should be added once, found {count}"

    def test_property_via_regex_add(self, lops_device_tree):
        """Test that lop can add properties via regex matching."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("lopper-id-regex")

        assert count == 2, f"Regex-added property should exist twice, found {count}"


class TestLopsSubtrees:
    """Test lops subtree operations.

    Reference: lopper_sanity.py:2258-2277
    """

    def test_subtree_write(self, lops_device_tree):
        """Test that subtree is written to file."""
        assert "openamp-test" in lops_device_tree.subtrees, \
            "Subtree 'openamp-test' should exist"

        sub_tree = lops_device_tree.subtrees["openamp-test"]
        # Subtree files are written to outdir
        sub_tree_file = os.path.join(lops_device_tree.outdir, "openamp-test2.dts")

        assert os.path.exists(sub_tree_file), f"Subtree file should exist: {sub_tree_file}"

    def test_subtree_property_modify(self, lops_device_tree):
        """Test modifying properties in a subtree."""
        # Subtree files are written to outdir
        sub_tree_file = os.path.join(lops_device_tree.outdir, "openamp-test2.dts")

        with open(sub_tree_file) as f:
            content = f.read()
            count = content.count("#size-cells = <0x3>;")

        assert count == 1, f"Subtree property modification should exist, found {count}"

    def test_subtree_node_move(self, lops_device_tree):
        """Test moving nodes within a subtree."""
        # Subtree files are written to outdir
        sub_tree_file = os.path.join(lops_device_tree.outdir, "openamp-test2.dts")

        with open(sub_tree_file) as f:
            content = f.read()
            # Check for specific indentation indicating node was moved
            count = content.count("                reserved-memory {")

        assert count == 1, f"Moved node should have specific indentation, found {count}"


class TestLopsListModification:
    """Test lops list property modification operations.

    Reference: lopper_sanity.py:2279-2302
    """

    def test_listval_modify(self, lops_device_tree):
        """Test modifying a list value property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("listval = <0xf 0x5>")

        assert count == 1, f"Modified listval should exist, found {count}"

    def test_liststring_modify(self, lops_device_tree):
        """Test modifying a list string property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count('liststring = "four", "five"')

        assert count == 1, f"Modified liststring should exist, found {count}"

    def test_singlestring_modify(self, lops_device_tree):
        """Test modifying a single string property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count('singlestring = "newcpu"')

        assert count == 1, f"Modified singlestring should exist, found {count}"

    def test_singleval_modify(self, lops_device_tree):
        """Test modifying a single value property."""
        output_file = lops_device_tree.output_file

        with open(output_file) as f:
            content = f.read()
            count = content.count("singleval = <0x5>")

        assert count == 1, f"Modified singleval should exist, found {count}"


class TestNoexecConditional:
    """Test noexec conditional expression support.

    Tests the noexec property with Python expression evaluation for
    conditional lop execution based on __selected__ state.
    """

    def test_noexec_skips_when_no_selection(self, test_outdir):
        """Test that noexec='not __selected__' skips lop when nothing selected."""
        import tempfile
        from lopper import LopperSDT

        # Create a minimal test DTS
        test_dts = """
/dts-v1/;

/ {
    compatible = "test";
    model = "test-device";

    test_node {
        compatible = "test-node";
        some-property = <0x1>;
    };
};
"""
        # Create a lop that selects non-existent property and tries to modify
        test_lop = """
/dts-v1/;

/ {
    compatible = "system-device-tree-v1,lop";
    lops {
        compatible = "system-device-tree-v1,lop";

        lop_1 {
            compatible = "system-device-tree-v1,lop,select-v1";
            select_1;
            select_2 = "/.*:nonexistent-property-xyz:.*";
        };

        lop_2 {
            compatible = "system-device-tree-v1,lop,modify";
            noexec = "not __selected__";
            modify = ":nonexistent-property-xyz:foo";
        };

        lop_3 {
            compatible = "system-device-tree-v1,lop,code-v1";
            code = "node['noexec-test-passed'] = [1]; return True";
        };
    };
};
"""
        # Write test files
        dts_file = os.path.join(test_outdir, "noexec-test.dts")
        lop_file = os.path.join(test_outdir, "noexec-test-lop.dts")
        output_file = os.path.join(test_outdir, "noexec-output.dts")

        with open(dts_file, 'w') as f:
            f.write(test_dts)
        with open(lop_file, 'w') as f:
            f.write(test_lop)

        # Run lopper - should not produce warning about "no nodes supplied to modify"
        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False
        sdt.werror = True  # Treat warnings as errors - would fail if noexec didn't work

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        # Check that output was generated (lop_3 ran successfully)
        with open(output_file) as f:
            content = f.read()
            assert "noexec-test-passed" in content, \
                "Code lop should have run and added property"

    def test_noexec_runs_when_selection_exists(self, test_outdir):
        """Test that noexec='not __selected__' runs lop when nodes are selected."""
        from lopper import LopperSDT

        # Create a test DTS with a property we'll select
        test_dts = """
/dts-v1/;

/ {
    compatible = "test";
    model = "test-device";

    test_node {
        compatible = "test-node";
        target-property = <0x1>;
    };
};
"""
        # Create a lop that selects existing property
        test_lop = """
/dts-v1/;

/ {
    compatible = "system-device-tree-v1,lop";
    lops {
        compatible = "system-device-tree-v1,lop";

        lop_1 {
            compatible = "system-device-tree-v1,lop,select-v1";
            select_1;
            select_2 = "/.*:target-property:.*";
        };

        lop_2 {
            compatible = "system-device-tree-v1,lop,code-v1";
            noexec = "not __selected__";
            code = "node['selection-ran'] = [1]; return True";
        };
    };
};
"""
        # Write test files
        dts_file = os.path.join(test_outdir, "noexec-test2.dts")
        lop_file = os.path.join(test_outdir, "noexec-test2-lop.dts")
        output_file = os.path.join(test_outdir, "noexec-output2.dts")

        with open(dts_file, 'w') as f:
            f.write(test_dts)
        with open(lop_file, 'w') as f:
            f.write(test_lop)

        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        # Check that the code lop ran (noexec was False because nodes were selected)
        with open(output_file) as f:
            content = f.read()
            assert "selection-ran" in content, \
                "Code lop should have run when nodes were selected"

    def test_noexec_expression_skip_when_selected(self, test_outdir):
        """Test that noexec='__selected__' skips lop when nodes ARE selected."""
        from lopper import LopperSDT

        test_dts = """
/dts-v1/;

/ {
    compatible = "test";
    test_node {
        compatible = "test-node";
        has-property = <0x1>;
    };
};
"""
        test_lop = """
/dts-v1/;

/ {
    compatible = "system-device-tree-v1,lop";
    lops {
        compatible = "system-device-tree-v1,lop";

        lop_1 {
            compatible = "system-device-tree-v1,lop,select-v1";
            select_1;
            select_2 = "/.*:has-property:.*";
        };

        lop_2 {
            compatible = "system-device-tree-v1,lop,code-v1";
            noexec = "__selected__";
            code = "node['should-not-run'] = [1]; return True";
        };

        lop_3 {
            compatible = "system-device-tree-v1,lop,code-v1";
            code = "node['final-marker'] = [1]; return True";
        };
    };
};
"""
        dts_file = os.path.join(test_outdir, "noexec-test3.dts")
        lop_file = os.path.join(test_outdir, "noexec-test3-lop.dts")
        output_file = os.path.join(test_outdir, "noexec-output3.dts")

        with open(dts_file, 'w') as f:
            f.write(test_dts)
        with open(lop_file, 'w') as f:
            f.write(test_lop)

        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        with open(output_file) as f:
            content = f.read()
            assert "should-not-run" not in content, \
                "Lop with noexec='__selected__' should be skipped when nodes selected"
            assert "final-marker" in content, \
                "Final lop should have run"


class TestLopDomainChosen:
    """Test lop-domain-chosen for copying domain chosen nodes to root /chosen.

    Tests both domain name and absolute path targeting.
    """

    # DTS with domains that have chosen subnodes
    TEST_DTS = """\
/dts-v1/;

/ {
    #address-cells = <2>;
    #size-cells = <2>;

    chosen {
        stdout-path = "original-stdout-path";
    };

    domains {
        domain_apu: domain_apu {
            compatible = "openamp,domain-v1";
            chosen {
                bootargs = "console=ttyPS0,115200";
                stdout-path = "serial0:115200n8";
            };
        };

        domain_rpu: domain_rpu {
            compatible = "openamp,domain-v1";
            chosen {
                bootargs = "rpu-bootargs";
            };
        };
    };
};
"""

    @pytest.fixture
    def domain_chosen_files(self, test_outdir):
        """Create test DTS file for domain chosen tests."""
        dts_file = os.path.join(test_outdir, "domain-chosen-test.dts")
        with open(dts_file, 'w') as f:
            f.write(self.TEST_DTS)
        return dts_file

    def test_domain_chosen_with_domain_name(self, test_outdir, domain_chosen_files):
        """Test lop-domain-chosen with domain name target (-t domain_apu)."""
        from lopper import LopperSDT

        dts_file = domain_chosen_files
        lop_file = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "lopper", "lops", "lop-domain-chosen.dts"
        )
        output_file = os.path.join(test_outdir, "domain-chosen-output-name.dts")

        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False
        sdt.target_domain = "domain_apu"

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        with open(output_file) as f:
            content = f.read()

        # The root /chosen should now have bootargs from domain_apu
        # Using regex to match the root chosen node (not nested in domains)
        import re
        # Find root level chosen node content
        root_chosen_match = re.search(r'^\s*chosen\s*\{([^}]*)\}', content, re.MULTILINE)
        assert root_chosen_match, "Root /chosen node should exist"
        root_chosen_content = root_chosen_match.group(1)

        assert "console=ttyPS0,115200" in root_chosen_content, \
            "Root /chosen should have bootargs from domain_apu"
        assert "serial0:115200n8" in root_chosen_content, \
            "Root /chosen should have stdout-path from domain_apu"
        assert "rpu-bootargs" not in root_chosen_content, \
            "Root /chosen should NOT have bootargs from domain_rpu"

    def test_domain_chosen_with_absolute_path(self, test_outdir, domain_chosen_files):
        """Test lop-domain-chosen with absolute path target (-t /domains/domain_rpu)."""
        from lopper import LopperSDT

        dts_file = domain_chosen_files
        lop_file = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "lopper", "lops", "lop-domain-chosen.dts"
        )
        output_file = os.path.join(test_outdir, "domain-chosen-output-path.dts")

        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False
        # Use absolute path to target the RPU domain
        sdt.target_domain = "/domains/domain_rpu"

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        with open(output_file) as f:
            content = f.read()

        # The root /chosen should now have bootargs from domain_rpu
        import re
        root_chosen_match = re.search(r'^\s*chosen\s*\{([^}]*)\}', content, re.MULTILINE)
        assert root_chosen_match, "Root /chosen node should exist"
        root_chosen_content = root_chosen_match.group(1)

        assert "rpu-bootargs" in root_chosen_content, \
            "Root /chosen should have bootargs from domain_rpu"
        # APU's bootargs should NOT be present when targeting RPU
        assert "console=ttyPS0,115200" not in root_chosen_content, \
            "Root /chosen should NOT have bootargs from domain_apu"

    def test_domain_chosen_no_target(self, test_outdir, domain_chosen_files):
        """Test lop-domain-chosen without target - all domain chosen nodes merged."""
        from lopper import LopperSDT

        dts_file = domain_chosen_files
        lop_file = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "lopper", "lops", "lop-domain-chosen.dts"
        )
        output_file = os.path.join(test_outdir, "domain-chosen-output-all.dts")

        sdt = LopperSDT(dts_file)
        sdt.outdir = test_outdir
        sdt.output_file = output_file
        sdt.cleanup_flag = True
        sdt.dryrun = False
        # No target_domain set - all should be processed

        sdt.setup(dts_file, [lop_file], "", force=True)
        sdt.perform_lops()
        sdt.write()

        with open(output_file) as f:
            content = f.read()

        # The root /chosen should have properties merged (last wins)
        import re
        root_chosen_match = re.search(r'^\s*chosen\s*\{([^}]*)\}', content, re.MULTILINE)
        assert root_chosen_match, "Root /chosen node should exist"
        root_chosen_content = root_chosen_match.group(1)

        # At least one domain's bootargs should be present
        assert "bootargs" in root_chosen_content, \
            "Root /chosen should have bootargs from at least one domain"


class TestLopsNestedRename:
    """Renaming a node that is not at the root.

    Every rename in the suite and in the shipped lops happens to act on a node
    whose parent is "/", where a bare destination name and a rename-in-place
    mean the same thing. Nested renames were broken in two different ways
    because nothing exercised them.
    """

    BASE = """\
/dts-v1/;
/ {
\t#address-cells = <1>;
\t#size-cells = <1>;
\tcompatible = "test,base";

\tbus {
\t\tholder {
\t\t\tcompatible = "test,holder";

\t\t\tincoming {
\t\t\t\tcompatible = "test,new";
\t\t\t};

\t\t\toutgoing {
\t\t\t\tcompatible = "test,old";
\t\t\t};
\t\t};
\t};
};
"""

    LOP = """\
/dts-v1/;
/ {
\tcompatible = "system-device-tree-v1";
\tlops {
\t\tlop_1 {
\t\t\tcompatible = "system-device-tree-v1,lop,modify";
\t\t\tmodify = "%s";
\t\t};
\t};
};
"""

    def _run(self, tmp_path, operand):
        import subprocess, sys
        repo = Path(__file__).resolve().parent.parent
        base = tmp_path / "base.dts"
        base.write_text(self.BASE)
        lop = tmp_path / "lop.dts"
        lop.write_text(self.LOP % operand)
        out = tmp_path / "out.dts"

        r = subprocess.run(
            [sys.executable, str(repo / "lopper.py"), "-f", "--permissive",
             "-O", str(tmp_path), "-i", str(lop), str(base), str(out)],
            cwd=str(repo), capture_output=True, text=True)
        assert r.returncode == 0, f"lopper failed:\n{r.stdout}\n{r.stderr}"
        return out.read_text()

    def test_rename_in_place_with_a_full_path(self, tmp_path):
        """A path destination names where the node ends up.

        Stripping '/' from it turned the whole path into one run-on node name,
        e.g. 'busholderrenamed'.
        """
        content = self._run(tmp_path, "/bus/holder/incoming::/bus/holder/renamed")

        assert "renamed {" in content
        assert "incoming" not in content
        assert "busholderrenamed" not in content, "path was flattened into a name"

    def test_rename_in_place_with_a_bare_name(self, tmp_path):
        """A bare name keeps the node where it is.

        This used to raise RecursionError: the un-normalised operand was
        assigned as abs_path, and a relative abs_path sends tree.add() into
        infinite recursion.
        """
        content = self._run(tmp_path, "/bus/holder/incoming::renamed")

        assert "renamed {" in content
        assert "incoming" not in content
        # it must not have been lifted out to the root
        assert re.search(r"^ {8}renamed \{", content, re.M) is None, \
            "bare name moved the node to the root instead of renaming in place"

    def test_a_move_to_another_parent_still_works(self, tmp_path):
        """The shipped imux lops rely on this form."""
        content = self._run(tmp_path, "/bus/holder/incoming::/bus/incoming")

        assert "incoming" in content
        holder = content.split("holder")[1]
        assert "incoming" not in holder.split("};")[0], \
            "node should have left the holder"

    def test_renaming_onto_an_occupied_name_replaces_it(self, tmp_path):
        """What makes a replacement expressible at all: the node already at the
        destination is removed so the rename can proceed.
        """
        content = self._run(tmp_path, "/bus/holder/incoming::/bus/holder/outgoing")

        # the exact name, not a substring: a flattened path such as
        # "busholderoutgoing" still contains "outgoing" and would satisfy a
        # looser check while being entirely wrong.
        assert re.search(r"^\s+outgoing \{", content, re.M), "no node named exactly 'outgoing'"
        assert "busholderoutgoing" not in content
        assert "incoming" not in content
        assert "test,new" in content, "the surviving node should be the renamed one"
        assert "test,old" not in content, "the displaced node should be gone"

    def _run_with_windows_paths(self, tmp_path, operand):
        """Run the lop with lopper's Path being the Windows flavour.

        That is what "from pathlib import Path" gives on a Windows host, and
        str() of it is '\\' separated. A node path is a device tree path and
        must come out '/' separated on every host, so this run has to give the
        same tree as any other.
        """
        from pathlib import PureWindowsPath
        import lopper
        from lopper import LopperSDT

        base = tmp_path / "base.dts"
        base.write_text(self.BASE)
        lop = tmp_path / "lop.dts"
        lop.write_text(self.LOP % operand)
        out = tmp_path / "out.dts"

        sdt = LopperSDT(str(base))
        sdt.outdir = str(tmp_path)
        sdt.output_file = str(out)
        sdt.cleanup_flag = True
        sdt.dryrun = False
        sdt.setup(str(base), [str(lop)], "", force=True)

        real_path = lopper.Path
        lopper.Path = PureWindowsPath
        try:
            sdt.perform_lops()
        finally:
            lopper.Path = real_path

        sdt.write()
        return out.read_text()

    def test_a_move_does_not_depend_on_the_host_path_separator(self, tmp_path):
        """On Windows the destination became '\\bus\\incoming', which tree.add()
        cannot walk up from: it recursed until the interpreter gave up.
        """
        content = self._run_with_windows_paths(
            tmp_path, "/bus/holder/incoming::/bus/incoming")

        assert "incoming" in content
        holder = content.split("holder")[1]
        assert "incoming" not in holder.split("};")[0], \
            "node should have left the holder"

    def test_a_displacing_rename_does_not_depend_on_the_host_path_separator(self, tmp_path):
        """On Windows the lookup of the node already at the destination used a
        '\\' separated path, found nothing, and said nothing. The node that
        should have been displaced was left in the tree.
        """
        content = self._run_with_windows_paths(
            tmp_path, "/bus/holder/incoming::/bus/holder/outgoing")

        assert re.search(r"^\s+outgoing \{", content, re.M), "no node named exactly 'outgoing'"
        assert "test,new" in content, "the surviving node should be the renamed one"
        assert "test,old" not in content, "the displaced node should be gone"
