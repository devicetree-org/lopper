"""Tests for Linux binding-aware property pruning."""

import yaml

from lopper.assists.linux_binding_prune_xlnx import (
    BindingIndex,
    allowed_properties_for_node,
    prune_linux_dt_bindings,
)
from lopper.tree import LopperNode, LopperTree


def _write_schema(tmp_path, name, schema):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(schema), encoding="utf-8")
    return path


def test_documented_properties_defs_and_active_condition_are_kept(tmp_path):
    schema = {
        "$defs": {
            "common": {
                "properties": {
                    "defined-property": {"description": "optional but valid"},
                },
            },
        },
        "properties": {
            "compatible": {"const": "vendor,device"},
            "mode": {"enum": [1, 2]},
            "documented-property": {"description": "not required"},
        },
        "required": ["compatible"],
        "allOf": [
            {"$ref": "#/$defs/common"},
            {
                "if": {
                    "required": ["mode"],
                    "properties": {"mode": {"const": 1}},
                },
                "then": {
                    "properties": {
                        "then-property": {},
                        "forbidden-property": False,
                    },
                },
                "else": {
                    "properties": {
                        "else-property": {},
                    },
                },
            },
        ],
    }
    _write_schema(tmp_path, "device.yaml", schema)
    index = BindingIndex(str(tmp_path))
    node = LopperNode(-1, "/device@0")
    node["compatible"] = ["vendor,device"]
    node["mode"] = [1]

    allowed = allowed_properties_for_node(node, schema, index)

    assert {
        "compatible", "mode", "documented-property",
        "defined-property", "then-property",
    } <= allowed
    assert "else-property" not in allowed
    assert "forbidden-property" not in allowed


def test_anyof_condition_selects_then_properties(tmp_path):
    schema = {
        "properties": {
            "compatible": {"const": "vendor,device"},
            "mode": {},
        },
        "if": {
            "anyOf": [
                {"properties": {"mode": {"const": 1}}},
                {"properties": {"mode": {"const": 2}}},
            ],
        },
        "then": {"properties": {"then-property": {}}},
        "else": {"properties": {"else-property": {}}},
    }
    _write_schema(tmp_path, "device.yaml", schema)
    index = BindingIndex(str(tmp_path))
    node = LopperNode(-1, "/device@0")
    node["compatible"] = ["vendor,device"]
    node["mode"] = [2]

    allowed = allowed_properties_for_node(node, schema, index)

    assert "then-property" in allowed
    assert "else-property" not in allowed


def test_else_branch_is_selected_from_node_values(tmp_path):
    schema = {
        "properties": {
            "compatible": {"const": "vendor,device"},
            "mode": {},
        },
        "if": {
            "required": ["mode"],
            "properties": {"mode": {"const": 1}},
        },
        "then": {"properties": {"then-property": {}}},
        "else": {"properties": {"else-property": {}}},
    }
    _write_schema(tmp_path, "device.yaml", schema)
    index = BindingIndex(str(tmp_path))
    node = LopperNode(-1, "/device@0")
    node["compatible"] = ["vendor,device"]
    node["mode"] = [2]

    allowed = allowed_properties_for_node(node, schema, index)

    assert "else-property" in allowed
    assert "then-property" not in allowed


def test_prune_uses_parent_pattern_schema_and_leaves_unknown_nodes(tmp_path):
    schema = {
        "properties": {
            "compatible": {"const": "vendor,parent"},
            "parent-property": {},
        },
        "patternProperties": {
            "^channel@[0-9a-f]+$": {
                "type": "object",
                "properties": {
                    "compatible": {"const": "vendor,channel"},
                    "child-property": {},
                },
                "required": ["child-property"],
                "additionalProperties": False,
            },
        },
        "required": ["compatible"],
        "additionalProperties": False,
    }
    _write_schema(tmp_path, "parent.yaml", schema)

    tree = LopperTree()
    parent = LopperNode(-1, "/parent@0")
    parent["compatible"] = ["vendor,parent"]
    parent["parent-property"] = [1]
    parent["undocumented"] = [1]
    child = LopperNode(-1, "/parent@0/channel@1")
    child["compatible"] = ["vendor,channel"]
    child["child-property"] = [1]
    child["undocumented"] = [1]
    tree + parent
    tree + child

    unknown = LopperNode(-1, "/unknown@0")
    unknown["compatible"] = ["vendor,unknown"]
    unknown["custom-property"] = [1]
    unknown["xlnx,rable"] = [1]
    tree + unknown

    stats = prune_linux_dt_bindings(tree, str(tmp_path))

    assert parent.propval("parent-property", list) == [1]
    assert not parent.props("undocumented")
    assert child.propval("child-property", list) == [1]
    assert not child.props("undocumented")
    assert unknown.propval("custom-property", list) == [1]
    assert not unknown.props("xlnx,rable")
    assert stats["matched"] == 2
    assert stats["unknown"] == 1


def test_qdma_endpoint_is_disabled_and_rfdc_children_are_removed(tmp_path):
    _write_schema(tmp_path, "qdma.yaml", {
        "properties": {"compatible": {"const": "xlnx,qdma"}},
        "additionalProperties": False,
    })
    _write_schema(tmp_path, "rfdc.yaml", {
        "properties": {
            "compatible": {"const": "xlnx,usp-rf-data-converter-2.6"},
            "reg": {},
        },
        "additionalProperties": False,
    })

    tree = LopperTree()
    qdma = LopperNode(-1, "/qdma@0")
    qdma.label = "axi_qdma"
    qdma["compatible"] = ["xlnx,qdma"]
    qdma["status"] = ["okay"]
    qdma["xlnx,device_port_type"] = ["PCI_Express_Endpoint_device"]
    tree + qdma

    rfdc = LopperNode(-1, "/rfdc@0")
    rfdc["compatible"] = ["xlnx,usp-rf-data-converter-2.6"]
    rfdc["reg"] = [0]
    child = LopperNode(-1, "/rfdc@0/dac@0")
    child["xlnx,mixer-mode"] = [1]
    tree + rfdc
    tree + child

    prune_linux_dt_bindings(tree, str(tmp_path))

    assert qdma.propval("status", list) == ["disabled"]
    assert not qdma.props("xlnx,device_port_type")
    assert rfdc.propval("reg", list) == [0]
    assert not rfdc.child_nodes


def _qdma_and_rfdc_tree():
    tree = LopperTree()
    qdma = LopperNode(-1, "/qdma@0")
    qdma.label = "axi_qdma"
    qdma["compatible"] = ["xlnx,qdma"]
    qdma["status"] = ["okay"]
    qdma["xlnx,device_port_type"] = ["PCI_Express_Endpoint_device"]
    tree + qdma
    rfdc = LopperNode(-1, "/rfdc@0")
    rfdc["compatible"] = ["xlnx,usp-rf-data-converter-2.6"]
    rfdc["reg"] = [0]
    child = LopperNode(-1, "/rfdc@0/dac@0")
    child["xlnx,mixer-mode"] = [1]
    tree + rfdc
    tree + child
    return tree, qdma, rfdc, child


def test_missing_bindings_leave_qdma_and_rfdc_unchanged(tmp_path):
    tree, qdma, rfdc, child = _qdma_and_rfdc_tree()

    stats = prune_linux_dt_bindings(tree, str(tmp_path))

    assert stats["visited"] == 0
    assert qdma.propval("status", list) == ["okay"]
    assert qdma.propval("xlnx,device_port_type", list) == [
        "PCI_Express_Endpoint_device"]
    assert child.propval("xlnx,mixer-mode", list) == [1]
    assert rfdc.child_nodes


def test_rfdc_children_stay_when_its_schema_is_absent(tmp_path):
    _write_schema(tmp_path, "qdma.yaml", {
        "properties": {"compatible": {"const": "xlnx,qdma"}},
        "additionalProperties": False,
    })
    tree, qdma, rfdc, child = _qdma_and_rfdc_tree()

    prune_linux_dt_bindings(tree, str(tmp_path))

    assert qdma.propval("status", list) == ["disabled"]
    assert child.propval("xlnx,mixer-mode", list) == [1]
    assert rfdc.child_nodes


# ---------------------------------------------------------------------------
# Bindings spread over several directories
# ---------------------------------------------------------------------------

def _device_schema(ref):
    """A device binding that takes part of its property set from ``ref``."""
    return {
        "properties": {
            "compatible": {"const": "vendor,spi"},
            "own-property": {},
        },
        "allOf": [{"$ref": ref}],
    }


def _controller_schema(*names):
    return {"properties": {name: {} for name in names}}


def _allowed(index, schema):
    node = LopperNode(-1, "/spi@0")
    node["compatible"] = ["vendor,spi"]
    return allowed_properties_for_node(node, schema, index)


def _dirs(tmp_path, *names):
    made = []
    for name in names:
        d = tmp_path / name
        d.mkdir()
        made.append(d)
    return made


def test_ref_to_a_schema_only_another_directory_carries(tmp_path):
    bundled, external = _dirs(tmp_path, "bundled", "external")
    schema = _device_schema("/schemas/spi/spi-controller.yaml#")
    _write_schema(bundled, "device.yaml", schema)
    (external / "spi").mkdir()
    _write_schema(external / "spi", "spi-controller.yaml",
                  _controller_schema("num-cs"))

    alone = BindingIndex(str(bundled))
    assert "num-cs" not in _allowed(alone, alone.by_compat["vendor,spi"])
    assert alone.unresolved_refs == {"/schemas/spi/spi-controller.yaml#"}

    both = BindingIndex([str(bundled), str(external)])
    allowed = _allowed(both, both.by_compat["vendor,spi"])
    assert {"own-property", "num-cs"} <= allowed
    assert not both.unresolved_refs


def test_relative_ref_is_found_at_the_same_place_in_another_directory(tmp_path):
    bundled, external = _dirs(tmp_path, "bundled", "external")
    (bundled / "spi").mkdir()
    (external / "spi").mkdir()
    _write_schema(bundled / "spi", "device.yaml",
                  _device_schema("spi-controller.yaml#"))
    _write_schema(external / "spi", "spi-controller.yaml",
                  _controller_schema("num-cs"))
    # A same-named file elsewhere must not be what resolves this.
    (external / "other").mkdir()
    _write_schema(external / "other", "spi-controller.yaml",
                  _controller_schema("wrong-property"))

    index = BindingIndex([str(bundled), str(external)])
    allowed = _allowed(index, index.by_compat["vendor,spi"])

    assert "num-cs" in allowed
    assert "wrong-property" not in allowed
    assert not index.unresolved_refs


def test_filename_match_takes_the_highest_priority_directory(tmp_path):
    """A second copy of a referenced file must not stop it resolving.

    The bundled bindings are flat, so a ref such as ../dma-controller.yaml
    only resolves by filename. Requiring that filename to be unique across
    every directory would turn an external copy into an unresolved ref.
    """
    bundled, external = _dirs(tmp_path, "bundled", "external")
    _write_schema(bundled, "device.yaml",
                  _device_schema("../spi-controller.yaml#"))
    _write_schema(bundled, "spi-controller.yaml",
                  _controller_schema("bundled-property"))
    _write_schema(external, "spi-controller.yaml",
                  _controller_schema("external-property"))

    index = BindingIndex([str(bundled), str(external)])
    allowed = _allowed(index, index.by_compat["vendor,spi"])

    assert "external-property" in allowed
    assert "bundled-property" not in allowed
    assert not index.unresolved_refs


def test_filename_ambiguous_within_one_directory_is_not_resolved(tmp_path):
    (bundled,) = _dirs(tmp_path, "bundled")
    _write_schema(bundled, "device.yaml",
                  _device_schema("../spi-controller.yaml#"))
    for sub in ("a", "b"):
        (bundled / sub).mkdir()
        _write_schema(bundled / sub, "spi-controller.yaml",
                      _controller_schema(f"{sub}-property"))

    index = BindingIndex(str(bundled))
    allowed = _allowed(index, index.by_compat["vendor,spi"])

    assert "a-property" not in allowed
    assert "b-property" not in allowed
    assert index.unresolved_refs == {"../spi-controller.yaml#"}


def test_later_directory_overrides_a_compatible_and_says_so(tmp_path):
    bundled, external = _dirs(tmp_path, "bundled", "external")
    old = _write_schema(bundled, "device.yaml", {
        "properties": {"compatible": {"const": "vendor,spi"}, "old": {}},
    })
    new = _write_schema(external, "device.yaml", {
        "properties": {"compatible": {"const": "vendor,spi"}, "new": {}},
    })

    index = BindingIndex([str(bundled), str(external)])
    assert "new" in index.by_compat["vendor,spi"]["properties"]
    assert index.overrides == [("vendor,spi", str(old), str(new))]

    reversed_index = BindingIndex([str(external), str(bundled)])
    assert "old" in reversed_index.by_compat["vendor,spi"]["properties"]


def test_two_files_in_one_directory_are_not_reported_as_an_override(tmp_path):
    (bundled,) = _dirs(tmp_path, "bundled")
    for name in ("first.yaml", "second.yaml"):
        _write_schema(bundled, name, {
            "properties": {"compatible": {"const": "vendor,spi"}},
        })

    assert BindingIndex(str(bundled)).overrides == []


def test_prune_keeps_a_property_documented_in_another_directory(tmp_path):
    bundled, external = _dirs(tmp_path, "bundled", "external")
    _write_schema(bundled, "device.yaml",
                  _device_schema("/schemas/spi/spi-controller.yaml#"))
    (external / "spi").mkdir()
    _write_schema(external / "spi", "spi-controller.yaml",
                  _controller_schema("num-cs"))

    def run(dirs):
        tree = LopperTree()
        node = LopperNode(-1, "/spi@0")
        node["compatible"] = ["vendor,spi"]
        node["num-cs"] = [2]
        node["undocumented"] = [1]
        tree + node
        stats = prune_linux_dt_bindings(tree, dirs)
        return node, stats

    # Without the referenced schema the node is not pruned at all.
    node, stats = run(str(bundled))
    assert node.propval("num-cs", list) == [2]
    assert node.propval("undocumented", list) == [1]
    assert stats["safe_mode"] == 1
    assert stats["unresolved_refs"] == ["/schemas/spi/spi-controller.yaml#"]

    # With it, the node is pruned against the complete list.
    node, stats = run([str(bundled), str(external)])
    assert node.propval("num-cs", list) == [2]
    assert not node.props("undocumented")
    assert stats["safe_mode"] == 0
    assert stats["unresolved_refs"] == []


def test_search_dirs_are_bundled_then_data_roots(tmp_path, monkeypatch):
    import lopper.datapath as datapath
    from lopper.assists.linux_binding_prune_xlnx import (
        BINDINGS_SUBDIR, binding_search_dirs)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty"))
    monkeypatch.delenv(datapath.DATA_PATH_ENV, raising=False)
    datapath.clear_data_roots()

    only_bundled = binding_search_dirs()
    assert len(only_bundled) == 1
    assert only_bundled[0].endswith("yaml_bindings")

    root = tmp_path / "root"
    (root / BINDINGS_SUBDIR).mkdir(parents=True)
    monkeypatch.setenv(datapath.DATA_PATH_ENV, str(root))

    assert binding_search_dirs() == [
        only_bundled[0], str((root / BINDINGS_SUBDIR).resolve())]


# ---------------------------------------------------------------------------
# Safe mode: a binding that refers to a schema that cannot be found
# ---------------------------------------------------------------------------

def test_unresolved_ref_keeps_properties_and_strips_metadata(tmp_path):
    _write_schema(tmp_path, "device.yaml",
                  _device_schema("/schemas/spi/spi-controller.yaml#"))
    _write_schema(tmp_path, "other.yaml", {
        "properties": {"compatible": {"const": "vendor,other"}},
    })

    tree = LopperTree()
    spi = LopperNode(-1, "/spi@0")
    spi["compatible"] = ["vendor,spi"]
    spi["num-cs"] = [2]
    spi["undocumented"] = [1]
    spi["xlnx,rable"] = [1]
    tree + spi
    # A node whose binding is complete is still pruned in the same run.
    other = LopperNode(-1, "/other@0")
    other["compatible"] = ["vendor,other"]
    other["undocumented"] = [1]
    tree + other

    stats = prune_linux_dt_bindings(tree, str(tmp_path))

    assert spi.propval("num-cs", list) == [2]
    assert spi.propval("undocumented", list) == [1]
    assert not spi.props("xlnx,rable")
    assert not other.props("undocumented")
    assert stats["matched"] == 2
    assert stats["safe_mode"] == 1
    assert stats["props_pruned"] == 1
    assert stats["sdt_stripped"] == 1


def test_unresolved_ref_is_reported_with_the_node(tmp_path, caplog):
    import logging
    _write_schema(tmp_path, "device.yaml",
                  _device_schema("/schemas/spi/spi-controller.yaml#"))
    tree = LopperTree()
    spi = LopperNode(-1, "/spi@0")
    spi["compatible"] = ["vendor,spi"]
    tree + spi

    with caplog.at_level(logging.INFO):
        prune_linux_dt_bindings(tree, str(tmp_path))

    per_node = [r.getMessage() for r in caplog.records
                if "/spi@0" in r.getMessage()]
    assert per_node and "/schemas/spi/spi-controller.yaml#" in per_node[0]
    warnings = [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING]
    assert any("1 node(s) left unpruned" in w for w in warnings)


def test_unresolved_ref_in_a_branch_not_taken_does_not_stop_pruning(tmp_path):
    _write_schema(tmp_path, "device.yaml", {
        "properties": {
            "compatible": {"const": "vendor,spi"},
            "mode": {},
        },
        "allOf": [{
            "if": {"required": ["mode"],
                   "properties": {"mode": {"const": 1}}},
            "then": {"$ref": "/schemas/missing.yaml#"},
            "else": {"properties": {"else-property": {}}},
        }],
    })

    def run(mode):
        tree = LopperTree()
        node = LopperNode(-1, "/spi@0")
        node["compatible"] = ["vendor,spi"]
        node["mode"] = [mode]
        node["undocumented"] = [1]
        tree + node
        return node, prune_linux_dt_bindings(tree, str(tmp_path))

    node, stats = run(2)
    assert not node.props("undocumented")
    assert stats["safe_mode"] == 0

    node, stats = run(1)
    assert node.propval("undocumented", list) == [1]
    assert stats["safe_mode"] == 1


def test_rfdc_children_stay_when_its_schema_has_an_unresolved_ref(tmp_path):
    _write_schema(tmp_path, "rfdc.yaml", {
        "properties": {
            "compatible": {"const": "xlnx,usp-rf-data-converter-2.6"},
            "reg": {},
        },
        "allOf": [{"$ref": "/schemas/missing.yaml#"}],
    })
    tree, _qdma, rfdc, child = _qdma_and_rfdc_tree()

    prune_linux_dt_bindings(tree, str(tmp_path))

    assert child.propval("xlnx,mixer-mode", list) == [1]
    assert rfdc.child_nodes


# ---------------------------------------------------------------------------
# Reference directories: schemas that resolve a $ref and match no node
# ---------------------------------------------------------------------------

def _reference_layout(tmp_path):
    """A device binding, and a generic schema it refers to kept elsewhere.

    The generic directory also describes a bus by compatible, the way the
    directory dtschema ships describes simple-bus.
    """
    bindings, generic = _dirs(tmp_path, "bindings", "generic")
    _write_schema(bindings, "device.yaml",
                  _device_schema("/schemas/spi/spi-controller.yaml#"))
    (generic / "spi").mkdir()
    _write_schema(generic / "spi", "spi-controller.yaml",
                  _controller_schema("num-cs"))
    _write_schema(generic, "bus.yaml", {
        "properties": {"compatible": {"const": "vendor,bus"}},
    })
    return bindings, generic


def test_reference_directory_resolves_a_ref(tmp_path):
    bindings, generic = _reference_layout(tmp_path)

    index = BindingIndex(str(bindings), str(generic))

    assert "num-cs" in _allowed(index, index.by_compat["vendor,spi"])
    assert not index.unresolved_refs


def test_reference_directory_is_not_matched_against_nodes(tmp_path):
    bindings, generic = _reference_layout(tmp_path)

    def run(reference_dirs, binding_dirs):
        tree = LopperTree()
        bus = LopperNode(-1, "/bus@0")
        bus["compatible"] = ["vendor,bus"]
        bus["undocumented"] = [1]
        tree + bus
        stats = prune_linux_dt_bindings(tree, binding_dirs, reference_dirs)
        return bus, stats

    # As a reference directory its bus schema leaves the bus node alone.
    bus, stats = run(str(generic), str(bindings))
    assert bus.propval("undocumented", list) == [1]
    assert stats["matched"] == 0

    # The same directory given as bindings would prune it, which is the
    # behaviour a reference directory exists to avoid.
    bus, stats = run(None, [str(generic), str(bindings)])
    assert not bus.props("undocumented")
    assert stats["matched"] == 1


def test_binding_directory_overrides_a_reference_directory(tmp_path):
    bindings, generic = _reference_layout(tmp_path)
    (bindings / "spi").mkdir()
    _write_schema(bindings / "spi", "spi-controller.yaml",
                  _controller_schema("from-bindings"))

    index = BindingIndex(str(bindings), str(generic))
    allowed = _allowed(index, index.by_compat["vendor,spi"])

    assert "from-bindings" in allowed
    assert "num-cs" not in allowed


def test_directory_given_as_both_is_a_binding_directory(tmp_path):
    _bindings, generic = _reference_layout(tmp_path)

    index = BindingIndex(str(generic), str(generic))

    assert "vendor,bus" in index.by_compat


def test_reference_search_dirs_is_the_installed_dtschema(monkeypatch):
    import importlib.util
    from lopper.assists import linux_binding_prune_xlnx as prune

    dirs = prune.reference_search_dirs()
    if importlib.util.find_spec("dtschema") is None:
        assert dirs == []
    else:
        assert len(dirs) == 1
        assert dirs[0].endswith("dtschema/schemas")

    # Without dtschema there is nothing, and that is not an error.
    monkeypatch.setattr(prune.importlib.util, "find_spec", lambda name: None)
    assert prune.reference_search_dirs() == []


def test_bundled_bindings_resolve_their_dtschema_refs():
    """The bundled set against the real dtschema, when it is installed."""
    import pytest
    from lopper.assists import linux_binding_prune_xlnx as prune

    reference_dirs = prune.reference_search_dirs()
    if not reference_dirs:
        pytest.skip("dtschema is not installed")

    index = BindingIndex(prune.binding_search_dirs(), reference_dirs)

    # Nothing dtschema describes by compatible may become a match.
    assert "simple-bus" not in index.by_compat

    node = LopperNode(-1, "/pcie@0")
    schema = index.by_compat["xlnx,xdma-host-3.00"]
    node["compatible"] = ["xlnx,xdma-host-3.00"]
    _allowed_names, unresolved = prune.node_allowlist(node, schema, index)
    assert "/schemas/pci/pci-bus.yaml#" not in unresolved
