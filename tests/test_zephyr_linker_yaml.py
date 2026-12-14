"""Tests for readable Zephyr linker YAML expansion."""

# Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause

import shutil
import subprocess

import pytest

from lopper.assists.openamp_xlnx import xlnx_order_attach_carveout
from lopper.assists.openamp_zephyr_resource import render_resource_table
from lopper.assists.zephyr_memory import LayoutError, Section
from lopper.assists.yaml_to_dts_expansion import zephyr_linker_expand
from lopper.tree import LopperNode, LopperProp, LopperTree


def _node(tree, path, properties=None, label=None):
    """Add one test node and its properties to a tree."""
    node = LopperNode(-1, path)
    node.label = label
    tree + node
    for name, value in (properties or {}).items():
        node + LopperProp(name=name, value=value)
    return node


def _linker_tree():
    """Build a minimal domain containing readable linker metadata."""
    tree = LopperTree()
    _node(tree, "/")
    _node(tree, "/axi")
    atcm = _node(tree, "/axi/atcm@0", label="atcm")
    btcm = _node(tree, "/axi/btcm@10000", label="btcm")
    _node(tree, "/reserved-memory")
    ddr = _node(tree, "/reserved-memory/ddrboot@9800100", label="ddrboot")
    _node(tree, "/domains")
    domain = _node(tree, "/domains/RPU_Zephyr", {"os,type": ["zephyr"]})
    linker = _node(tree, f"{domain.abs_path}/linker", {
        "linker_file_output_name": ["RPU_ZEPHYR.ld"],
        "linker_memories": ["atcm", "btcm", "ddrboot"],
        "entry": ["_vector_table"],
    })
    sections = _node(tree, f"{linker.abs_path}/sections")
    _node(tree, f"{sections.abs_path}/vector_table", {
        "region": ["atcm"], "offset": [0],
    })
    _node(tree, f"{sections.abs_path}/text", {
        "region": ["ddrboot"], "offset": [0x20],
    })
    _node(tree, f"{sections.abs_path}/data", {"region": ["btcm"]})
    tree.sync()
    return tree, domain, atcm, btcm, ddr


def test_zephyr_linker_hierarchy_becomes_domain_properties():
    """Expansion resolves phandles and removes temporary child nodes."""
    tree, domain, atcm, btcm, ddr = _linker_tree()

    assert zephyr_linker_expand(tree, domain)

    assert domain.propval("linker_file_output_name") == ["RPU_ZEPHYR.ld"]
    assert domain.propval("linker-entry") == ["_vector_table"]
    assert domain.propval("linker_memories") == [
        atcm.phandle, btcm.phandle, ddr.phandle,
    ]
    assert domain.propval("linker-section-vector-table") == [atcm.phandle]
    assert domain.propval("linker-section-vector-table-offset") == [0]
    assert domain.propval("linker-section-text") == [ddr.phandle]
    assert domain.propval("linker-section-text-offset") == [0x20]
    assert domain.propval("linker-section-data") == [btcm.phandle]
    with pytest.raises(KeyError):
        tree[f"{domain.abs_path}/linker"]


def test_zephyr_linker_expansion_rejects_unknown_sections():
    """Unknown logical section groups fail before domain-access pruning."""
    tree, domain, _, _, _ = _linker_tree()
    sections = tree[f"{domain.abs_path}/linker/sections"]
    _node(tree, f"{sections.abs_path}/unknown", {"region": ["atcm"]})
    tree.sync()

    with pytest.raises(LayoutError, match="unsupported linker section"):
        zephyr_linker_expand(tree, domain)


def test_attach_carveout_uses_expanded_resource_table_reference():
    tree, domain, _, _, ddr = _linker_tree()
    sections = tree[f"{domain.abs_path}/linker/sections"]
    _node(tree, f"{sections.abs_path}/resource_table", {"region": ["ddrboot"]})
    assert zephyr_linker_expand(tree, domain)
    trace = _node(tree, "/reserved-memory/trace@9800000")
    trace.phandle_or_create()
    core = _node(tree, "/axi/remoteproc", {
        "memory-region": [trace.phandle, ddr.phandle, ddr.phandle],
    })

    assert xlnx_order_attach_carveout(tree, domain, core)
    assert core.propval("memory-region") == [ddr.phandle, trace.phandle]
    core["memory-region"].value = [trace.phandle]
    assert not xlnx_order_attach_carveout(tree, domain, core)


@pytest.mark.parametrize("capacity", [0x100, 0x20])
def test_attach_metadata_links_with_live_table(tmp_path, capacity):
    tools = [shutil.which(f"arm-none-eabi-{name}")
             for name in ("as", "ld", "objcopy", "readelf")]
    if not all(tools):
        pytest.skip("ARM GNU binutils are required")
    assembler, linker, objcopy, readelf = tools
    source = tmp_path / "table.s"
    source.write_text('.section .resource_table,"aw",%progbits\n.space 16\n')
    script = tmp_path / "table.ld"
    sections = "\n".join(render_resource_table(
        Section("resource_table", "RSCTBL", 0x18)))
    script.write_text(
        f"MEMORY {{ RSCTBL (rw) : ORIGIN = 0x09800000, LENGTH = {capacity} }}\n"
        f"SECTIONS {{\n{sections}\n}}\n")
    subprocess.run([assembler, "-o", "table.o", source], cwd=tmp_path, check=True)
    result = subprocess.run(
        [linker, "-T", script, "-o", "table.elf", "table.o"],
        cwd=tmp_path, capture_output=True, text=True)
    if capacity == 0x20:
        assert result.returncode != 0
        assert "OpenAMP resource table exceeds its memory region" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    segments = subprocess.check_output([readelf, "-Wl", "table.elf"],
                                       cwd=tmp_path, text=True)
    assert ".resource_table_metadata .resource_table" in segments
    subprocess.run([objcopy, "--dump-section",
                    ".resource_table_metadata=metadata.bin", "table.elf"],
                   cwd=tmp_path, check=True)
    assert (tmp_path / "metadata.bin").read_bytes() == bytes.fromhex(
        "01 00 00 00 70 6d 61 78 8f 92 9e 87 10 00 00 00 18 00 80 09 00 00 00 00")
