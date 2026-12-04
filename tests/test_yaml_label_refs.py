"""
Tests for label references written in a YAML input ("&label").

A YAML node can refer to another node by label. The node it names may be
in the system device tree, elsewhere in the same YAML, or in another YAML
given alongside it, and where it sits relative to the reference must not
decide whether it is found.
"""

import os
import re
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SDT = """\
/dts-v1/;
/ {
	#address-cells = <1>;
	#size-cells = <1>;
	sdtlabel: sdtnode@0 {
		compatible = "vendor,sdt";
		reg = <0x0 0x1000>;
	};
};
"""

# A YAML input is joined to the tree only when it describes a domain (or
# carries one of the other markers lopper looks for), hence the domain.
DOMAIN = """
domains:
  {name}:
    compatible: openamp,domain-v1
"""


def _yaml(body, name):
    return body + DOMAIN.format(name=name)


def _run(tmp_path, yamls):
    """Merge the named YAML texts into the SDT. Returns (output dts, log)."""
    sdt = tmp_path / "sdt.dts"
    sdt.write_text(SDT)
    args = []
    for i, text in enumerate(yamls):
        f = tmp_path / f"in{i}.yaml"
        f.write_text(text)
        args += ["-i", str(f)]
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "xdg-empty"))
    result = subprocess.run(
        [sys.executable, os.path.join(REPO, "lopper.py"), "-O", str(tmp_path),
         "-f", "--enhanced", *args, str(sdt), "out.dts"],
        capture_output=True, text=True, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return (tmp_path / "out.dts").read_text(), result.stdout + result.stderr


def _phandle_of(dts, node):
    """The phandle lopper wrote for the node with this name."""
    m = re.search(rf"{re.escape(node)} \{{.*?phandle = <(0x[0-9a-f]+)>", dts, re.S)
    assert m, f"no phandle on {node}"
    return m.group(1)


def _prop(dts, name):
    m = re.search(rf"\b{re.escape(name)} = ([^;]+);", dts)
    assert m, f"no property {name}"
    return m.group(1)


def test_reference_to_a_node_earlier_in_the_same_yaml(tmp_path):
    dts, log = _run(tmp_path, [_yaml(
        "target@1000:\n"
        "  <<label: tgt\n"
        "  compatible: vendor,target\n"
        "referrer@2000:\n"
        "  compatible: vendor,referrer\n"
        '  ref: ["&tgt"]\n', "d0")])

    assert _prop(dts, "ref") == f"<{_phandle_of(dts, 'target@1000')}>"
    assert "could not be resolved" not in log


def test_reference_to_a_node_later_in_the_same_yaml(tmp_path):
    """The node named does not have to be defined first."""
    dts, log = _run(tmp_path, [_yaml(
        "referrer@2000:\n"
        "  compatible: vendor,referrer\n"
        '  ref: ["&tgt"]\n'
        "target@3000:\n"
        "  <<label: tgt\n"
        "  compatible: vendor,target\n", "d0")])

    assert _prop(dts, "ref") == f"<{_phandle_of(dts, 'target@3000')}>"
    assert "could not be resolved" not in log


def test_reference_to_its_own_child(tmp_path):
    """A child is added after its parent, so this is a forward reference too."""
    dts, log = _run(tmp_path, [_yaml(
        "parent@2000:\n"
        "  compatible: vendor,parent\n"
        '  ref: ["&kid"]\n'
        "  child@0:\n"
        "    <<label: kid\n"
        "    compatible: vendor,child\n", "d0")])

    assert _prop(dts, "ref") == f"<{_phandle_of(dts, 'child@0')}>"
    assert "could not be resolved" not in log


def test_reference_to_a_label_in_the_system_device_tree(tmp_path):
    dts, log = _run(tmp_path, [_yaml(
        "referrer@2000:\n"
        "  compatible: vendor,referrer\n"
        '  ref: ["&sdtlabel"]\n', "d0")])

    assert _prop(dts, "ref") == f"<{_phandle_of(dts, 'sdtnode@0')}>"
    assert "could not be resolved" not in log


REFERRER = _yaml(
    "referrer@2000:\n"
    "  compatible: vendor,referrer\n"
    '  ref: ["&other"]\n', "d0")

OTHER = _yaml(
    "target@4000:\n"
    "  <<label: other\n"
    "  compatible: vendor,other\n", "d1")


@pytest.mark.parametrize("order", ["target first", "referrer first"])
def test_reference_to_a_node_in_another_yaml(tmp_path, order):
    """The order the inputs are given in does not matter."""
    yamls = [OTHER, REFERRER] if order == "target first" else [REFERRER, OTHER]
    dts, log = _run(tmp_path, yamls)

    assert _prop(dts, "ref") == f"<{_phandle_of(dts, 'target@4000')}>"
    assert "could not be resolved" not in log


def test_reference_to_nothing_is_still_reported(tmp_path):
    dts, log = _run(tmp_path, [_yaml(
        "referrer@2000:\n"
        "  compatible: vendor,referrer\n"
        '  ref: ["&nobody"]\n', "d0")])

    assert "phandle reference '&nobody' could not be resolved" in log
    assert _prop(dts, "ref") == '"&nobody"'
