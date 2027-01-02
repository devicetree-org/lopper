"""Tests for readable Zephyr linker YAML expansion."""

# Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from lopper.assists.openamp_xlnx import xlnx_order_attach_carveout
from lopper.assists.openamp_zephyr_resource import (
    render_resource_metadata, render_resource_table,
)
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
def test_attach_metadata_links_with_live_table(tmp_path, capacity, arm_binutils):
    assembler, linker, objcopy, readelf = arm_binutils
    source = tmp_path / "table.s"
    source.write_text('.section .resource_table,"aw",%progbits\n.space 16\n')
    script = tmp_path / "table.ld"
    table = Section("resource_table", "RSCTBL", 0x18)
    sections = "\n".join(render_resource_metadata(table) +
                         render_resource_table(table))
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


def _demo_linker(tmp_path, platform, text_offset=None, default_table_offset=False):
    repo = Path(__file__).resolve().parents[1]
    policy = repo / "demos/openamp/inputs" / f"openamp-zephyr-{platform}-r5-policy.yaml"
    expanded = tmp_path / "expanded.dts"
    command = [sys.executable, str(repo / "lopper.py"), "-f", "--enhanced"]
    env = dict(os.environ, LOPPER_DTC_FLAGS="-b 0 -@")
    subprocess.run(command + ["-x", "yaml", str(policy), str(expanded)],
                   cwd=tmp_path, env=env, check=True, capture_output=True)
    dts = expanded.read_text().replace(
        "/ {", '/ {\n  cpus_r5: cpus-r5 { compatible = "cpus,cluster", "cortex-r5"; };',
        1).replace("R5_0_ZEPHYR {", "R5_0_ZEPHYR {\n    cpus = <&cpus_r5 0 0>;", 1)
    if text_offset is not None:
        dts = dts.replace("R5_0_ZEPHYR {",
                          f"R5_0_ZEPHYR {{\n    linker-section-text-offset = <{text_offset}>;",
                          1)
    if default_table_offset:
        dts = re.sub(r"^\s*linker-section-resource-table-offset = .*;$", "", dts,
                     flags=re.M)
    expanded.write_text(dts)
    result = subprocess.run(
        command + [str(expanded), str(tmp_path / "unused.dts"), "--",
                   "zephyr_linker", "--domain=/domains/R5_0_ZEPHYR", "--zephyr-version=4.3"],
        cwd=tmp_path, env=env, capture_output=True, text=True)
    return tmp_path / f"{platform}-r5-openamp.ld", result


@pytest.mark.parametrize("platform, default_table_offset, text_address", [
    ("versal", False, 0x09800020),
    ("zynqmp", False, 0),
    ("versal", True, 0x09800040),
])
def test_demo_attach_metadata_links_with_text(tmp_path, platform, default_table_offset,
                                              text_address, arm_binutils):
    assembler, linker, objcopy, readelf = arm_binutils
    generated, result = _demo_linker(tmp_path, platform,
                                     default_table_offset=default_table_offset)
    assert generated.is_file(), result.stdout + result.stderr
    script = generated.read_text()
    text_memory = re.search(r"^#define TEXT_REGION (\w+)$", script, re.M)[1]
    # Link the generated OpenAMP sections in their original order with a
    # minimal stand-in for the Zephyr text group and devicetree MEMORY block.
    before_text = script.split("SECTIONS\n{", 1)[1].split("#include", 1)[0]
    after_text = script.rsplit("SECTIONS\n{", 1)[1].rsplit("}", 1)[0]
    memories = "RPROC0 (rwx) : ORIGIN = 0x09800000, LENGTH = 0x5f000\n"
    if text_memory != "RPROC0":
        memories += f"{text_memory} (rx) : ORIGIN = 0, LENGTH = 0x10000\n"
    (tmp_path / "demo.ld").write_text(
        f"MEMORY {{\n{memories}}}\nSECTIONS {{\n{before_text}\n"
        f".text : {{ . = ALIGN(32); *(.text) }} > {text_memory}\n"
        f"{after_text}\n}}\n")
    (tmp_path / "demo.s").write_text(
        '.text\n.balign 32\n.space 32\n'
        '.section .resource_table,"aw",%progbits\n.space 16\n')
    subprocess.run([assembler, "-o", "demo.o", "demo.s"], cwd=tmp_path, check=True)
    linked = subprocess.run([linker, "-T", "demo.ld", "-o", "demo.elf", "demo.o"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert linked.returncode == 0, linked.stderr
    headers = subprocess.check_output([readelf, "-WS", "demo.elf"],
                                      cwd=tmp_path, text=True)

    def section_location(name):
        match = re.search(
            rf"\s{re.escape(name)}\s+PROGBITS\s+(\w+)\s+(\w+)\s+(\w+)",
            headers)
        assert match, f"missing {name} in ELF section headers"
        return tuple(int(value, 16) for value in match.groups())

    metadata = section_location(".resource_table_metadata")
    table = section_location(".resource_table")
    assert metadata[0] == 0x09800000
    assert table[0] == (0x09800018 if default_table_offset else 0x09820000)
    assert section_location(".text")[0] == text_address

    segments = subprocess.check_output([readelf, "-Wl", "demo.elf"],
                                       cwd=tmp_path, text=True)
    loads = [tuple(int(value, 16) for value in fields)
             for fields in re.findall(
                 r"^\s+LOAD\s+(\w+)\s+\w+\s+(\w+)\s+(\w+)", segments, re.M)]
    for address, offset, size in (metadata, table):
        assert any(start <= offset and offset + size <= start + length
                   and physical + offset - start == address
                   for start, physical, length in loads)
    subprocess.run([objcopy, "--dump-section",
                    ".resource_table_metadata=metadata.bin", "demo.elf"],
                   cwd=tmp_path, check=True)
    record = (tmp_path / "metadata.bin").read_bytes()
    assert int.from_bytes(record[12:16], "little") == table[2] == 16
    assert int.from_bytes(record[16:24], "little") == table[0]


def test_demo_attach_metadata_rejects_explicit_text_overlap(tmp_path):
    generated, result = _demo_linker(tmp_path, "versal", text_offset=0)
    assert not generated.exists()
    assert ("section 'text' offset 0x0 in memory 'RPROC0' overlaps OpenAMP attach metadata"
            in result.stdout + result.stderr)
