"""
Tests for the "<<dts" directive: device tree content in a YAML input that
is compiled with the system device tree instead of joined to it afterwards.

The case it exists for is a reference in the system device tree's own dts
to a label that only a YAML input defines. dtc resolves the tree's
references when it compiles it, which is before any YAML is joined, so
such a label has to be in the same compile.
"""

import os
import re
import subprocess
import sys

import pytest

from lopper.yaml import LopperYAML, DTS_CONTENT_KEY

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# pl-style content: a node that refers to labels the SDT does not define.
SDT = """\
/dts-v1/;
/ {
	#address-cells = <2>;
	#size-cells = <2>;
	sdtlabel: sdtnode@0 {
		compatible = "vendor,sdt";
	};
	consumer {
		compatible = "vendor,consumer";
		memory-region = <&cma_reserved>, <&pool_b>;
	};
};
"""

DOMAIN = """
domains:
  dom0:
    compatible: openamp,domain-v1
"""

RESERVED = """\
  reserved-memory:
    "#address-cells": 2
    "#size-cells": 2
    ranges: true
    cma_reserved@800000000:
      <<label: cma_reserved
      compatible: shared-dma-pool
      start: 0x800000000
      size: 2GB
    pool_b@50000000000:
      <<label: pool_b
      compatible: vendor,pool
      reg: [0x500, 0x0, 0x1, 0x0]
"""


def _lopper(tmp_path, yaml_text, sdt_text=SDT, extra=()):
    sdt = tmp_path / "sdt.dts"
    sdt.write_text(sdt_text)
    y = tmp_path / "in.yaml"
    y.write_text(yaml_text)
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "xdg-empty"))
    return subprocess.run(
        [sys.executable, os.path.join(REPO, "lopper.py"), "-O", str(tmp_path),
         "-f", "--enhanced", *extra, "-i", str(y), str(sdt), "out.dts"],
        capture_output=True, text=True, cwd=tmp_path, env=env)


def _lift(tmp_path, yaml_text):
    """Run only the front end. Returns (tree, lifted dts text or None)."""
    y = tmp_path / "in.yaml"
    y.write_text(yaml_text)
    tree = LopperYAML(str(y)).to_tree()
    return tree, tree._metadata.get(DTS_CONTENT_KEY)


class TestCompiledWithTheTree:
    def test_tree_reference_to_a_yaml_label_resolves(self, tmp_path):
        result = _lopper(tmp_path, "<<dts:\n" + RESERVED + DOMAIN)
        assert result.returncode == 0, result.stdout + result.stderr
        out = (tmp_path / "out.dts").read_text()

        assert re.search(r"memory-region = <&cma_reserved>,\s*<&pool_b>;", out)
        assert "cma_reserved: cma_reserved@800000000 {" in out
        assert "pool_b: pool_b@50000000000 {" in out

    def test_the_same_nodes_as_plain_yaml_do_not_resolve(self, tmp_path):
        """What the directive is for: joined yaml arrives after the compile."""
        result = _lopper(tmp_path, RESERVED.replace("\n  ", "\n")[2:] + DOMAIN)
        assert result.returncode == 0, result.stdout + result.stderr
        out = (tmp_path / "out.dts").read_text()

        assert "memory-region" not in out
        assert "cma_reserved: cma_reserved@800000000 {" in out

    def test_start_and_size_become_reg(self, tmp_path):
        result = _lopper(tmp_path, "<<dts:\n" + RESERVED + DOMAIN)
        out = (tmp_path / "out.dts").read_text()

        node = re.search(r"cma_reserved@800000000 \{.*?\};", out, re.S).group(0)
        assert "reg = <0x8 0x0 0x0 0x80000000>;" in node
        assert "start" not in node and "size =" not in node

    def test_nothing_of_the_directive_reaches_the_output(self, tmp_path):
        _lopper(tmp_path, "<<dts:\n" + RESERVED + DOMAIN)
        out = (tmp_path / "out.dts").read_text()

        assert "<<dts" not in out
        assert "lopper-dts-ref" not in out
        assert str(tmp_path) not in out

    def test_the_rest_of_the_input_is_still_joined_as_yaml(self, tmp_path):
        """A yaml node outside the wrapper can refer to a node inside it."""
        text = ("<<dts:\n" + RESERVED +
                "user@9000:\n"
                "  compatible: vendor,user\n"
                '  ref: ["&pool_b"]\n' + DOMAIN)
        result = _lopper(tmp_path, text)
        assert result.returncode == 0, result.stdout + result.stderr
        out = (tmp_path / "out.dts").read_text()

        phandle = re.search(r"pool_b@50000000000 \{.*?phandle = <(0x[0-9a-f]+)>",
                            out, re.S).group(1)
        assert re.search(rf"user@9000 \{{.*?ref = <{phandle}>;", out, re.S)
        assert "could not be resolved" not in result.stdout + result.stderr

    def test_directive_alone_makes_the_input_part_of_the_tree(self, tmp_path):
        """No domain is needed for an input holding "<<dts" to be read."""
        result = _lopper(tmp_path, "<<dts:\n" + RESERVED)
        assert result.returncode == 0, result.stdout + result.stderr
        out = (tmp_path / "out.dts").read_text()

        assert re.search(r"memory-region = <&cma_reserved>,\s*<&pool_b>;", out)

    def test_reference_written_in_the_content(self, tmp_path):
        """ "&label" inside the content is a reference, to either side."""
        text = ("<<dts:\n"
                "  holder@1000:\n"
                "    compatible: vendor,holder\n"
                '    to-sdt: ["&sdtlabel"]\n'
                '    to-self: ["&mine", 5]\n'
                "    child@0:\n"
                "      <<label: mine\n"
                "      compatible: vendor,child\n")
        sdt = SDT.replace("memory-region = <&cma_reserved>, <&pool_b>;", "")
        result = _lopper(tmp_path, text, sdt_text=sdt)
        assert result.returncode == 0, result.stdout + result.stderr
        out = (tmp_path / "out.dts").read_text()

        # dtc resolved them, so both targets were given a phandle, and the
        # enhanced output writes the references back by label
        assert re.search(r"sdtnode@0 \{.*?phandle = <0x[0-9a-f]+>", out, re.S)
        assert re.search(r"child@0 \{.*?phandle = <0x[0-9a-f]+>", out, re.S)
        assert "to-sdt = <&sdtlabel>;" in out
        assert "to-self = <&mine 0x5>;" in out
        assert '"&' not in out


class TestLift:
    def test_wrapper_is_removed_and_the_rest_kept(self, tmp_path):
        tree, lifted = _lift(tmp_path, "<<dts:\n" + RESERVED + DOMAIN)

        paths = [n.abs_path for n in tree]
        assert not any("<<dts" in p or "reserved-memory" in p for p in paths)
        assert "/domains/dom0" in paths
        assert "cma_reserved: cma_reserved@800000000 {" in lifted

    def test_no_wrapper_no_content(self, tmp_path):
        _tree, lifted = _lift(tmp_path, RESERVED.replace("\n  ", "\n")[2:] + DOMAIN)
        assert lifted is None

    def test_size_as_a_plain_number(self, tmp_path):
        _tree, lifted = _lift(tmp_path,
            "<<dts:\n  bus:\n    '#address-cells': 1\n    '#size-cells': 1\n"
            "    dev@1000:\n      start: 0x1000\n      size: 4096\n")
        assert "reg = <0x1000 0x1000>;" in lifted


def _error_of(tmp_path, yaml_text):
    """The front end stops the run; return what it said."""
    y = tmp_path / "in.yaml"
    y.write_text(yaml_text)
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from lopper.yaml import LopperYAML; LopperYAML(sys.argv[1]).to_tree()",
         str(y)],
        capture_output=True, text=True, cwd=REPO)
    assert result.returncode != 0, "expected the input to be refused"
    return result.stdout + result.stderr


BUS = "<<dts:\n  bus:\n    '#address-cells': 2\n    '#size-cells': 2\n"


class TestRefused:
    """Nothing is guessed, defaulted or truncated: the input is refused."""

    def test_start_without_size(self, tmp_path):
        msg = _error_of(tmp_path, BUS + "    dev@0:\n      start: 0x1000\n")
        assert "start without size" in msg and "/bus/dev@0" in msg

    def test_start_and_size_with_reg(self, tmp_path):
        msg = _error_of(tmp_path, BUS +
            "    dev@0:\n      start: 0x1000\n      size: 0x10\n      reg: [0, 0, 0, 0]\n")
        assert "reg as well as start and size" in msg

    def test_parent_does_not_state_the_cells(self, tmp_path):
        msg = _error_of(tmp_path,
            "<<dts:\n  bus:\n    dev@0:\n      start: 0x1000\n      size: 0x10\n")
        assert "#address-cells" in msg and "/bus/dev@0" in msg

    def test_unreadable_size(self, tmp_path):
        msg = _error_of(tmp_path, BUS +
            "    dev@0:\n      start: 0x1000\n      size: lots\n")
        assert "not a number or a size" in msg

    def test_start_too_large_for_its_cells(self, tmp_path):
        msg = _error_of(tmp_path,
            "<<dts:\n  bus:\n    '#address-cells': 1\n    '#size-cells': 1\n"
            "    dev@0:\n      start: 0x800000000\n      size: 0x10\n")
        assert "does not fit in 1 cell" in msg

    def test_number_too_large_for_a_cell(self, tmp_path):
        """dtc would truncate it; that is not allowed to happen quietly."""
        msg = _error_of(tmp_path,
            "<<dts:\n  dev@0:\n    big: 0x800000000\n")
        assert "does not fit a 32-bit cell" in msg and "/dev@0" in msg

    def test_not_at_the_top_level(self, tmp_path):
        msg = _error_of(tmp_path, "bus:\n  <<dts:\n    dev@0:\n      compatible: x\n")
        assert "not at the top level" in msg

    def test_property_directly_in_the_wrapper(self, tmp_path):
        msg = _error_of(tmp_path, "<<dts:\n  model: board\n")
        assert "holds nodes" in msg

    def test_conditional_node(self, tmp_path):
        msg = _error_of(tmp_path,
            "<<dts:\n  dev@0!linux:\n    compatible: x\n")
        assert "conditional" in msg

    def test_conditional_property(self, tmp_path):
        msg = _error_of(tmp_path,
            "<<dts:\n  dev@0:\n    compatible: x\n    status!linux: okay\n")
        assert "conditional" in msg

    def test_reference_mixed_with_a_string(self, tmp_path):
        msg = _error_of(tmp_path,
            "<<dts:\n  dev@0:\n    ref: ['&other', name]\n")
        assert "mixes a label reference" in msg


class TestWhereItCannotBeUsed:
    def test_yaml_system_device_tree(self, tmp_path):
        y = tmp_path / "sdt.yaml"
        y.write_text("<<dts:\n" + RESERVED + DOMAIN)
        env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "xdg-empty"))
        result = subprocess.run(
            [sys.executable, os.path.join(REPO, "lopper.py"), "-O", str(tmp_path),
             "-f", str(y), "out.dts"],
            capture_output=True, text=True, cwd=tmp_path, env=env)

        assert result.returncode != 0
        assert "dts system device tree" in result.stdout + result.stderr
