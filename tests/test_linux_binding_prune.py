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

    node, stats = run(str(bundled))
    assert not node.props("num-cs")
    assert stats["unresolved_refs"] == ["/schemas/spi/spi-controller.yaml#"]

    node, stats = run([str(bundled), str(external)])
    assert node.propval("num-cs", list) == [2]
    assert not node.props("undocumented")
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
