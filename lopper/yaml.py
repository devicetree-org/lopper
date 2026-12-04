#/*
# * Copyright (c) 2020 Xilinx Inc. All rights reserved.
# *
# * Author:
# *       Bruce Ashfield <bruce.ashfield@xilinx.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

import ruamel
from ruamel.yaml import YAML
from ruamel.yaml.scalarint import HexInt

import json
import sys
import copy
import os
import re
from packaging import version

from collections import OrderedDict

from lopper.tree import LopperTree
from lopper.tree import LopperTreePrinter
from lopper.tree import LopperNode
from lopper.tree import LopperProp

from anytree.importer import DictImporter
from anytree.exporter import DictExporter
from anytree.importer import JsonImporter
import pprint  # just for nice printing
from anytree import RenderTree  # just for nice printing
from anytree import PreOrderIter
from anytree import AnyNode
from anytree import Node

from lopper.log import _warning, _info, _error, _debug, _init, _level
import lopper.log
import logging

_init( __name__ )
_init( "yaml.py" )

VALID_MERGE_SCHEMES = frozenset({"replace", "append", "prepend", "delete"})

# Declares the label to put on the node, e.g.
#
#    cma@20000000:
#      <<label: cma_pool
#
# dtc writes a label on the declaration line, where it has nothing to collide
# with. YAML has no equivalent position -- the mapping key is the only thing
# that declares a node -- so it is given as a directive inside the node.
#
# "<<" is lopper's directive namespace, already carrying "<<+" and "<<*". It
# cannot be confused with device tree data because "<" is not in the DT name
# alphabet. Bare "<<" is YAML's own merge key, so the namespace always needs
# a suffix.
LABEL_DIRECTIVE = "<<label"

# A top-level "<<dts" node holds device tree content: nodes that are to be
# compiled with the system device tree rather than joined to it afterwards.
#
# YAML inputs are joined once the system device tree has been compiled, so a
# label that only a YAML defines does not exist while dtc is resolving the
# tree's own references. Content under "<<dts" is the input saying that this
# part is device tree source. It is lifted out, written as dts and handed to
# dtc with the tree, which resolves references to it as it would for any
# included file. Everything else in the input is joined as before.
DTS_DIRECTIVE = "<<dts"

# What the lifted content is stored under in the tree's metadata.
DTS_CONTENT_KEY = "dts_content"

_DTS_REF_RE = re.compile(r'^&[a-zA-Z_][a-zA-Z0-9_]*$')

# dtc accepts a label matching [a-zA-Z_][a-zA-Z0-9_]*. Checking it here turns
# what would be a dtc syntax error several steps later into one that names the
# node and the value. Note this validates a label the user *asked* for; it is
# not a rule deciding whether to make one.
LABEL_RE = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')


def _apply_scheme(new_val, existing_val, scheme):
    """Compute a merged property value at parse time.

    Args:
        new_val:      value from the sigil-annotated YAML entry
        existing_val: current value of the base property (may be None)
        scheme:       "append", "prepend", "delete", "replace", or None

    Returns:
        Merged list value, or None for 'delete'.
    """
    nv = new_val if isinstance(new_val, list) else [new_val]
    ev = (existing_val if isinstance(existing_val, list) else [existing_val]) if existing_val else []
    if scheme == "append":
        return ev + nv
    if scheme == "prepend":
        return nv + ev
    if scheme == "delete":
        return None
    return nv  # replace or None scheme


def _get_or_create_overlay_node(overlay_nodes, cond, base_node):
    """Return the overlay LopperNode for cond/base_node path, creating it if absent."""
    from lopper.tree import LopperNode as _LopperNode
    for existing in overlay_nodes.get(cond, []):
        if existing.abs_path == base_node.abs_path:
            return existing
    ov = _LopperNode(-1, base_node.name)
    ov.abs_path = base_node.abs_path
    overlay_nodes.setdefault(cond, []).append(ov)
    return ov


def _extract_sigils(key, known_overrides=None):
    """Parse a sigil-annotated YAML key into (base_name, override_conditions, scheme).

    Each '!segment' after the base name is classified independently:
    - segment in VALID_MERGE_SCHEMES -> merge scheme (last wins if multiple)
    - otherwise -> override/condition name

    Order of segments does not matter. '!' is valid in YAML plain scalar keys
    (only special as the first character) and is not valid in DT property/node
    names, so there are no false positives.

    Args:
        key: raw YAML key string, e.g. "compatible!linux!replace"
        known_overrides: optional set of known override names (for future validation)

    Returns:
        tuple: (base_name: str, override_conditions: list[str], scheme: str|None)
    """
    if '!' not in key:
        return key, [], None
    parts = key.split('!')
    base_name, overrides, scheme = parts[0], [], None
    for seg in parts[1:]:
        if not seg:
            continue
        if seg in VALID_MERGE_SCHEMES:
            if scheme is not None:
                _warning(f"multiple scheme sigils on '{key}', using last: '{seg}'")
            scheme = seg
        else:
            overrides.append(seg)
    return base_name, overrides, scheme


# Attempt to import Merger globally and use a flag for availability
try:
    from deepmerge import Merger
    DEEPMERGE_AVAILABLE = True
except ImportError:
    DEEPMERGE_AVAILABLE = False

def flatten_dict(dd, separator ='_', prefix =''):
    return { prefix + separator + k if prefix else k : v
             for kk, vv in dd.items()
             for k, v in flatten_dict(vv, separator, kk).items()
    } if isinstance(dd, dict) else { prefix : dd }

# What's the difference between these two very similar routines ?
#
# One creates a copy, the other does changs in place. We need the in
# place variant as anchors and references in the yaml input are picked
# up by object references. If we make a copy, code that relies on
# those references will break.
def preprocess_yaml_data_in_place(data):
    """Recursively preprocess the data by changing all 'parent' keys to 'custom_parent',
    performed in place to maintain anchors and references.
    """
    if isinstance(data, dict):
        # Check if 'parent' exists and rename it to 'custom_parent'
        if 'parent' in data:
            data['custom_parent'] = data['parent']  # Create the new key
            del data['parent']  # Remove the old key

        # Iterate through all keys in the data
        for key in list(data.keys()):  # We need to list keys to prevent mutation issues
            preprocess_yaml_data_in_place(data[key])  # Recur for any nested dictionaries

    elif isinstance(data, list):
        for item in data:
            preprocess_yaml_data_in_place(item)  # Recur for list items

    return data  # Return modified data (though it's already modified in place)

def preprocess_yaml_data(data):
    if isinstance(data, dict):
        return {k if k != "parent" else "custom_parent": preprocess_yaml_data(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [preprocess_yaml_data(item) for item in data]
    return data

def postprocess_anytree_tree(root):
    # Traverse each node in the tree using PreOrderIter, which visits each node in a depth-first order
    for node in PreOrderIter(root):
        if 'custom_parent' in node.__dict__:
            # Rename 'custom_parent' back to 'parent'
            node.__dict__['parent'] = node.__dict__.pop('custom_parent')


from anytree.search import findall_by_attr

def is_ancestor(child, potential_ancestor):
    """Check if a node is an ancestor of another node.

    Determines whether the specified potential_ancestor is an ancestor
    of the given child node within the anytree structure.

    Args:
        child (Node): The node whose ancestry is being checked.
        potential_ancestor (Node): The node that might be an ancestor of the child node.

    Returns:
        bool: True if potential_ancestor is an ancestor of child; False otherwise.
    """
    return potential_ancestor in child.ancestors


def find_node_by_path(root, path):
    """Find a node by traversing the tree according to a given path.

    Traverses the tree starting from the root node, following the segments
    in the given path to locate the corresponding node.

    Args:
        root (Node): The root node of the tree structure to start the search.
        path (str): The path string separated by '/' indicating the node hierarchy.

    Returns:
        Node or None: The node corresponding to the provided path, or None if not found.
    """
    # Strip leading slash for consistent traversal
    if path.startswith('/'):
        path = path[1:]

    segments = path.split("/")
    current_node = root

    for segment in segments:
        next_node = None
        for child in current_node.children:
            if child.name == segment:
                next_node = child
                break
        if next_node is None:
            return None
        current_node = next_node

    return current_node


def reparent_nodes_by_specified_path(root, spec_data):
    """Reparent nodes based on specified paths in the given data.

    Using the provided specification data, reparent nodes within the anytree
    structure based on 'custom_parent' path indications, handling path-like
    and direct attribute syntax. Exits on missing paths.

    Args:
        root (Node): The root node of the anytree structure.
        spec_data (dict): The data specifying reparenting decisions based on 'custom_parent'.

    Returns:
        None: The tree structure is modified in place.
    """
    node_map = {node.name: node for node in PreOrderIter(root)}

    def traverse_yaml_data(yaml_data):
        for key, value in yaml_data.items():
            if isinstance(value, dict):
                if 'custom_parent' in value:
                    child_node = node_map.get(key)
                    parent_path = value['custom_parent']

                    # Skip reparenting for 'auto' - handled at expansion time
                    if parent_path == 'auto':
                        traverse_yaml_data(value)
                        continue

                    if '/' in parent_path:
                        # Handle path-like syntax
                        new_parent_node = find_node_by_path(root, parent_path)
                    else:
                        # Handle direct name syntax using findall_by_attr
                        new_parent_node = findall_by_attr(root, value=parent_path, name="name", maxlevel=None)
                        new_parent_node = new_parent_node[0] if new_parent_node else None

                    if not new_parent_node:
                        _error(f"Path '{parent_path}' not found for '{key}'. Exiting.", True)

                    if child_node and is_ancestor(child_node, new_parent_node):
                        _debug(f"Skipping reparenting '{key}'; '{new_parent_node.name}' is already an ancestor.")
                    else:
                        _debug(f"Reparenting '{key}' under '{new_parent_node.name}'")
                        child_node.parent = new_parent_node

                traverse_yaml_data(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        traverse_yaml_data(item)

    traverse_yaml_data(spec_data)

class LopperTreeImporter(object):

    def __init__(self, nodecls=AnyNode):
        """
        Import Tree from LopperTree

        Every node is converted to an instance of `nodecls`.
        The node's children are converted likewise and added as children.

        Keyword Args:
            nodecls: class used for nodes.

        """
        self.nodecls = nodecls
        self.boolean_as_int = False

    def import_(self, data):
        """Import tree from `data`."""
        return self.__import(data)

    def __import(self, node, parent=None, name=None, verbose=0):
        assert isinstance(node, LopperNode)

        attrs = OrderedDict()

        name = node.name
        if not name:
            name = "root"

        attrs['name'] = name

        # Retain the LopperNode's 'parent' value but rename it to avoid conflict
        parent_value = None

        # Check and store the 'parent' value
        if 'parent' in node.__props__:
            parent_value = node.__props__['parent'].value # Extract the value for later use
            # Map it to a different attribute to avoid conflict
            attrs['custom_parent_value'] = parent_value

        for p in node.__props__:

            # Skip the Lopper 'parent' completely during regular property extraction
            # since this will break anytree's import
            if p == 'parent':
                continue

            # if the node is from a yaml source, it may have been json encoded,
            # so try that first and otherwise assign it directly.

            json_encoded_string = False
            if node._source != "yaml" and node.__props__[p].pclass != "json":
                # if the property isn't tagged as yaml or json, we do a double
                # check to see if it is a json encoded string. The test is simple.
                # try and decode it. If no exception is thrown, we consider that it
                # was valid json.
                if type(node.__props__[p].value) == list and len(node.__props__[p].value) == 1:
                    val = node.__props__[p].value[0]
                else:
                    val = node.__props__[p].value

                decode_val = val
                try:
                    val = json.loads(decode_val)
                    json_encoded_string = True
                except Exception as e:
                    pass

            if node._source == "yaml" or node.__props__[p].pclass == "json" or json_encoded_string:
                # property with no value is an encoded boolean "true" as an
                # empty list. So check for a value, try json, fallback to
                # assignment.
                decode = False
                if self.boolean_as_int:
                    decode = True
                else:
                    if node.__props__[p].value:
                        decode = True
                    else:
                        decode = False

                if decode:
                    try:
                        _debug( f"LopperTreeImporter: json load for prop {p} : {node.__props__[p].value}" )

                        decode_val = ""
                        val = []
                        if type(node.__props__[p].value) == list and len(node.__props__[p].value) == 1:
                            decode_val = node.__props__[p].value[0]
                            val = json.loads(decode_val)
                        else:
                            if type(node.__props__[p].value) == list:
                                for item in node.__props__[p].value:
                                    val.append( json.loads(item) )
                            else:
                                decode_val = node.__props__[p].value
                                val = json.loads(decode_val)

                    except Exception as e:
                        val = node.__props__[p].value

                    if type(val) == int:
                        if val == 1:
                            val = True
                        else:
                            val = False
                else:
                    val = True
            else:
                # everything is a list in a LopperProp, if the length is one, just grab the
                # element. We'll have better yaml in the end if this is done.
                if type(node.__props__[p].value) == list and len(node.__props__[p].value) == 1:
                    val = node.__props__[p].value[0]
                else:
                    val = node.__props__[p].value

            attrs[p] = val

        if type(attrs) == list and len(attrs) == 1:
            attrs = attrs[0]

        nnode = self.nodecls(parent=parent, **attrs)

        for child in node.child_nodes:
            self.__import(node.child_nodes[child], parent=nnode)

        return nnode

# Extension of the default anytree DictExporter, since we don't want added
# nodes like "root" and children to be in the export.
class LopperDictExporter(DictExporter):
    def export(self, node):
        """Export tree starting at `node`."""
        attriter = self.attriter or (lambda attr_values: attr_values)
        return self.__export(node, self.dictcls, attriter, self.childiter)

    def _lopper_iter_attr_values(self, node):
        """ Copy of Anytree default iterator generator. Used if the
            default behaviour is required (tuples), but we need to
            debug or instrument.
        """
        # print( "lopoper itert. dict type %s" % type(node.__dict__))
        for k, v in node.__dict__.items():
            if k in ('_NodeMixin__children', '_NodeMixin__parent'):
                continue
            # print( "    yeilding: %s %s" % (k,v))
            yield k, v

    # this is an override of the default anytree iterator (see above
    # for an exact copy. The issue with the iterator generator used by
    # anytree is that the resulting tuple gets sorted alphabetically
    # (even when yielded in the order of properties). This means that
    # our resulting dictionary has a different order then the nodes
    # and properties, and hence the yaml.
    #
    # To preserve the order, we use more memory (TBD if this is an
    # issue with a really large tree) and generate a list of all the
    # elements in the loop, and return the list. The maintains the
    # order and we don't get unwanted alphabetic sorting.
    def _lopper_attr_values_list(self, node):
        ret = []
        for k, v in node.__dict__.items():
            if k in ('_NodeMixin__children', '_NodeMixin__parent'):
                continue
            ret.append( (k, v) )

        return ret

    def __export(self, node, dictcls, attriter, childiter, level=1, verbose = 0):
        # attr_values = attriter(self._iter_attr_values(node))
        # attr_values = attriter(self._lopper_iter_attr_values(node))
        # data = dictcls(attr_values)
        attr_values = self._lopper_attr_values_list(node)
        data = dictcls(attr_values)
        maxlevel = self.maxlevel

        try:
            # if there's a name, its a node, but we don't want it in our output,
            # so we delete it from the attrs. It'll show up in our dictionary as
            # key instead.
            name = data['name']
            del data['name']
        except:
            name = None

        if maxlevel is None or level < maxlevel:
            children = [self.__export(child, dictcls, attriter, childiter, level=level + 1)
                        for child in childiter(node.children)]
            if children:
                # if there are children returned, we merge them into a single dictionary, so
                # that output can represent them as child nodes of the current one (see how
                # we return data)
                _debug( f"node: {name} has children: {children}" )

                new_dict = {}
                #for c in reversed(children):
                for c in children:
                    _debug( f"        merging dict: {c}" )
                    new_dict.update( c )

                data.update( new_dict )

        # if the node is NOT the root node, we index the attributes by the node
        # name, if root, we return the merged dictionary.
        if name != "root":
            return { name : data }
        else:
            return data

class LopperDictImporter(object):
    def __init__(self, nodecls=AnyNode):
        """
        Import Tree from dictionary.

        This is taken from the Anytree codebase, and modified to not
        require a "children" element in the yaml.

        Every dictionary is converted to an instance of `nodecls`.
        The dictionaries listed in the children attribute are converted
        likewise and added as children.

        Keyword Args:
            nodecls: class used for nodes.

        >>> from anytree.importer import DictImporter
        >>> from anytree import RenderTree
        >>> importer = DictImporter()
        >>> data = {
        ...     'a': 'root',
        ...     'children': [{'a': 'sub0',
        ...                   'children': [{'a': 'sub0A', 'b': 'foo'}, {'a': 'sub0B'}]},
        ...                  {'a': 'sub1'}]}
        >>> root = importer.import_(data)
        >>> print(RenderTree(root))
        AnyNode(a='root')
        ├── AnyNode(a='sub0')
        │   ├── AnyNode(a='sub0A', b='foo')
        │   └── AnyNode(a='sub0B')
        └── AnyNode(a='sub1')
        """
        self.nodecls = nodecls
        self.lists_as_nodes = False

    def import_(self, data):
        """Import tree from `data`."""
        return self.__import(data)

    def __import(self, data, parent=None, name=None):
        assert isinstance(data, dict)
        # The below assert breaks the loading of yaml with a "parent:"
        # key ... We are disabling this for now, otherwise, we may
        # need to preprocess the yaml and postprocess the tree to
        # restore "parent"
        assert "parent" not in data
        attrs = dict(data)
        verbose = 0

        _debug( f"===> __import ({name})" )
        _debug( f"            attrs: {attrs}" )

        if name:
            attrs['name'] = name

        children = []
        to_delete = []
        for k in attrs:
            if type(attrs[k]) == dict:
                # This is a child, name it
                # we need this deepcopy, since if the yaml has an alias and
                # reference, changing one dictionary changes the other. We
                # need a safe/full copy so we can assign the name safely.
                cdict = copy.deepcopy(attrs[k])
                cdict['name'] = k
                cdict['fdt_name'] = k

                _debug( f"      queuing child from dict node: name: {k} props: {cdict}" )

                children.append( cdict )
                # queue it for removal, since we don't want the child attributes to be
                # stored in the parent node. We don't remove it here, since the iterator
                # will change and we'll error
                to_delete.append( k )

            if type(attrs[k]) == list:
                if not self.lists_as_nodes:
                    continue


                # if the attribute is a list, and all of the subtypes are dictionaries
                # we had yaml something like:
                #    firewallconf:
                #       - block: true
                #       - block: never
                #         domain: 0x1
                #       - ....
                # We can expand that, and generate node names for the subdictionaries.
                # If we don't, the list will be json encoded and will have to be expanded
                # later.
                #
                all_dicts = all(isinstance(x, dict) for x in attrs[k])
                if all_dicts:
                    # Create a node, that will hold the unrolled child dictionaries
                    new_node = { 'name': k,
                                 'fdt_name' : k }
                    for i, kk in enumerate(attrs[k]):
                        sub_node_name = f"{k}@{i}"

                        d_to_process = kk
                        # if there is only one element in the dictionary, then pop it out, this
                        # avoids intermediate nodes of no value.
                        if len(kk.keys()) == 1:
                            # to be an intermediate node, the type of that single entry must
                            # be a dict, otherwise, we just leave things alone.
                            if type(list(kk.values())[0]) == dict:
                                d_to_process = list(kk.keys())[0]
                                d_to_process = kk[d_to_process]

                        new_node[sub_node_name] = d_to_process

                    children.append( new_node )

                    to_delete.append( k )

        for d in to_delete:
            del attrs[d]

        # if we didn't find a dictionary, look for a specially named "children"
        # attribute. This is for compatibility with anytree exported yaml.
        children_extra = attrs.pop("children", [])
        if not children and children_extra:
            children = children_extra

        # check if we had a name set, and if not, either set it
        # to 'root' (if we don't have a parent) or set it to the value
        # of the first entry in the dictionary
        try:
            name = attrs['name']
        except:
            if not parent:
                attrs['name'] = "root"
            else:
                first_key = list(attrs)[0]
                first_val = attrs[first_key]
                attrs['name'] = first_val

        _debug( f"      creating node with attrs: {attrs}" )

        node = self.nodecls(parent=parent, **attrs)
        for child in children:
            self.__import(child, parent=node)

        return node

class LopperJSON():
    """JSON read/writer for Lopper

    A Lopper "container" around a json input/output.

    This class is capable of reading a json inputfile, and
    creating a LopperTree. It is also capabable of taking a
    LopperTree and creating a json description of that tree.

    This is done by internally storing either a json or lopper tree
    input as a generic tree structure. The generic tree structure can
    be converted to a LopperTree or json file on demand. Hence we have
    the capability of converting between the two formats as required.

    """
    def __init__( self, tree = None, json = None, config = None ):
        """
        Initialize a a LopperJSON representation from either a json file
        or from a LopperTree.

        Args:
           tree (LopperTree,optional): reference to a LopperTree
           json (string,optional): path to a json input file
           config (configparser,optional): configuration instructions

        Returns:
           LopperYAML object: self
        """
        self.dct = None
        self.json_source = json
        self.anytree = None
        self.tree = tree

        self.boolean_as_int = False
        self.lists_as_nodes = False
        self.scalar_as_lists = False

        if self.json_source:
            self.load_json( self.json_source )

        if self.tree:
            self.load_tree( self.tree )

    def load_json( self, filename = None ):
        """Load/Read a json file into tree structure

        Create an internal tree object from an input json file. The file can be
        passed directly to this routine, or already be part of the object
        through initialization.

        Args:
            filename (string,optional): path to json file to read

        Returns:
            Nothing
        """
        in_name = self.json_source

        if filename:
            in_name = filename
        if not in_name:
            _error( f"no json source provided" )


        # option1: use anytree importer

        # with open(in_name) as f:
        #     json_data = f.read()
        # importer = JsonImporter()
        # root = importer.import_(json_data)

        # option2: use the same path as the yaml import

        inj = open( in_name )
        self.dct = json.load(inj)
        if not self.dct:
            _error( f"no data available to load" )
            sys.exit(1)

        # flatten the dictionary so we can look up aliases and anchors
        # by identity later .. without needing to recurse
        self.dct_flat = flatten_dict(self.dct,separator="/")
        importer = LopperDictImporter(Node)
        importer.lists_as_nodes = self.lists_as_nodes
        self.anytree = importer.import_(self.dct)

        # print(RenderTree(self.anytree.root))

    def to_tree( self ):
        """ Export LopperYAML to a LopperTree

        Args:
           None

        Returns:
          LopperTree object representation of YAML object
        """
        if not self.anytree:
            _error( f"cannot export tree, nothing is loaded" )
            return None

        lt = LopperTree()

        lt.strict = False

        excluded_props = [ "name", "fdt_name" ]
        serialize_json = True
        overlay_nodes = {}  # {cond_name: [LopperNode, ...]}

        for node in PreOrderIter(self.anytree):
            if node.name == "root":
                ln = lt["/"]
                node_overrides = []
                node_is_conditional = False
                #ln = LopperNode( -1, None )
                #ln.abs_path = "/"
            else:
                clean_node_name, node_overrides, node_scheme = _extract_sigils(node.name)
                node_is_conditional = bool(node_overrides)

                # A merge scheme combines a property's value with the one already
                # there. A node has no value, so a scheme on a node name asks for
                # something that does not exist -- most often a subtree
                # replacement, which YAML cannot express at all.
                #
                # This used to be discarded in silence, so the node merged
                # additively and nothing said why. Refuse it instead: there is no
                # reading of it that does what it appears to.
                if node_scheme:
                    _error( f"node '{node.name}' carries the merge scheme "
                            f"'{node_scheme}'. Merge schemes combine a property's "
                            f"value, and a node has none, so this does nothing. "
                            f"Nodes take conditions only. To remove a node, use a "
                            f"lop: modify = \"<path>::\".", also_exit=1 )

                # rebuild abs_path using the clean name (strip sigils from each segment)
                raw_path = self.path( node )
                clean_path = "/".join(
                    _extract_sigils(seg)[0] if seg else seg
                    for seg in raw_path.split("/")
                )
                clean_path = clean_path if clean_path else "/"
                ln = LopperNode( -1, clean_path )
                ln.abs_path = clean_path
                ln.name = clean_node_name

            if lopper.log._is_enabled(logging.INFO):
                lt.__dbg__ = 4
                ln.__dbg__ = 4

            ln._source = "yaml"

            if node_is_conditional:
                # conditional nodes are staged as overlays, not added to the base tree
                pass
            else:
                # add the node to the tree
                lt = lt + ln

            props = self.props( node )
            for p in props:
                _debug( f" prop: {p} ({props[p]})" )

                clean_p, prop_overrides, merge_scheme = _extract_sigils(p)
                prop_is_conditional = bool(prop_overrides)

                # "<<label" is a directive, not device tree data, so consume it
                # here: it names the node and never becomes a property.
                if clean_p == LABEL_DIRECTIVE:
                    if prop_overrides or merge_scheme:
                        _error( f"{LABEL_DIRECTIVE} on {ln.abs_path} carries sigils "
                                f"('{p}'). A label belongs to the node, so it cannot be "
                                f"made conditional or merged.", also_exit=1 )

                    label_val = props[p]
                    if isinstance(label_val, list) and len(label_val) == 1:
                        label_val = label_val[0]

                    if not isinstance(label_val, str) or not label_val.strip():
                        _error( f"{LABEL_DIRECTIVE} on {ln.abs_path} needs a single name, "
                                f"got {props[p]!r}.", also_exit=1 )

                    label_val = label_val.strip()
                    if not LABEL_RE.match(label_val):
                        _error( f"{LABEL_DIRECTIVE} on {ln.abs_path} is '{label_val}', which "
                                f"is not a valid device tree label. Labels match "
                                f"[a-zA-Z_][a-zA-Z0-9_]*; this is the name dtc will emit "
                                f"before the node.", also_exit=1 )

                    # Declaring it is the whole trigger. The label goes on the node
                    # and so into the DTS whether or not anything references it.
                    ln.label_set( label_val )
                    continue

                if serialize_json:
                    use_json = False
                    skip = False
                    if type(props[p]) == list:
                        for p2 in props[p]:
                            if type(p2) == list or type(p2) == dict:
                                use_json = True
                    elif type(props[p]) == dict:
                        for p2 in props[p].values():
                            if type(p2) == list or type(p2) == dict:
                                use_json = True
                    elif type(props[p]) == bool:
                        # boolean true always maps to an empty/flag DT property ([]);
                        # bool_as_int only controls false encoding ([0] vs skip).
                        if props[p]:
                            props[p] = []
                        else:
                            if self.boolean_as_int:
                                props[p] = [ 0 ]
                            else:
                                skip = True
                    else:
                        # not a list, not a dict, not a bool, but if asked, we'll still
                        # encode as a list (for consistency with fdt reads).
                        if self.scalar_as_lists:
                            props[p] = [props[p]]

                    if use_json:
                        x = json.dumps(props[p])
                    else:
                        x = props[p]

                    if not skip:
                        if not clean_p in excluded_props:
                            lp = LopperProp( clean_p, -1, ln, x )
                            if use_json:
                                lp.pclass = "json"

                            lp.resolve()

                            if prop_is_conditional and not node_is_conditional:
                                for cond in prop_overrides:
                                    base_val = ln.__props__[clean_p].value if clean_p in ln.__props__ else []
                                    final_val = _apply_scheme(lp.value, base_val, merge_scheme)
                                    if final_val is None:
                                        ov_node = _get_or_create_overlay_node(overlay_nodes, cond, ln)
                                        ov_node.__dict__.setdefault('_props_to_delete', set()).add(clean_p)
                                    else:
                                        ov_node = _get_or_create_overlay_node(overlay_nodes, cond, ln)
                                        ov_prop = LopperProp(clean_p, -1, ov_node, x if final_val == lp.value else (final_val if use_json else final_val))
                                        if use_json:
                                            ov_prop.pclass = "json"
                                        ov_prop.__dict__['value'] = final_val
                                        ov_prop.resolve()
                                        ov_node + ov_prop
                            else:
                                # add the property to the node (including when node_is_conditional:
                                # props are collected onto ln and the whole node is staged below).
                                # If a merge_scheme is set with no condition, apply it immediately
                                # against the existing prop value (scheme-only sigil).
                                if merge_scheme and not prop_overrides and clean_p in ln.__props__:
                                    existing = ln.__props__[clean_p]
                                    ev = existing.__dict__.get('value', [])
                                    merged = _apply_scheme(lp.value, ev, merge_scheme)
                                    if merged is None:
                                        ln - existing
                                    else:
                                        existing.__dict__['value'] = merged
                                        existing.resolve()
                                else:
                                    ln + lp

                            # lopper-label-* is lopper's own encoding of a source
                            # label, written by _label_translate() when a dts is
                            # read (libfdt has no label concept, so it travels as
                            # a property) and by assists that inject one
                            # deliberately. Being in the lopper- namespace it
                            # means a label and nothing else, so it is promoted.
                            #
                            # A bare "label" is NOT promoted. It is a standard
                            # binding property carrying a human readable name.
                            # Use <<label to declare a label.
                            if re.search(r'lopper-label.*', clean_p):
                                ln.label_set(lp.value[0] if isinstance(lp.value, list) else lp.value)
                else:
                    if type(props[p]) == list:
                        # we need to check if there are embedded dictionaries, and if so, expand them.
                        # since a dictionary doesn't map directly to device tree output.
                        prop_list = self.prop_expand( props[p] )
                        lp = LopperProp( clean_p, -1, ln, prop_list )
                        lp.resolve()
                    elif type(props[p]) == bool:
                        if not props[p]:
                            if self.boolean_as_int:
                                lp = LopperProp( clean_p, -1, ln, [0] )
                                lp.resolve()
                            else:
                                _info( f"not encoding false boolean type: {clean_p}" )
                                continue
                        else:
                            lp = LopperProp( clean_p, -1, ln, [] )
                            lp.resolve()
                    elif type(props[p]) == dict:
                        # we need to check if there are embedded dictionaries, and if so, expand them.
                        # since a dictionary doesn't map directly to device tree output.
                        prop_list = self.prop_expand( props[p] )
                        lp = LopperProp( clean_p, -1, ln, prop_list )
                        lp.resolve()
                    else:
                        if clean_p in excluded_props:
                            continue
                        lp = LopperProp( clean_p, -1, ln, props[p] )
                        lp.resolve()

                    if prop_is_conditional and not node_is_conditional:
                        for cond in prop_overrides:
                            base_val = ln.__props__[clean_p].value if clean_p in ln.__props__ else []
                            final_val = _apply_scheme(lp.value, base_val, merge_scheme)
                            if final_val is None:
                                ov_node = _get_or_create_overlay_node(overlay_nodes, cond, ln)
                                ov_node.__dict__.setdefault('_props_to_delete', set()).add(clean_p)
                            else:
                                ov_node = _get_or_create_overlay_node(overlay_nodes, cond, ln)
                                ov_prop = LopperProp(clean_p, -1, ov_node, final_val)
                                ov_prop.__dict__['value'] = final_val
                                ov_prop.resolve()
                                ov_node + ov_prop
                    elif merge_scheme and not prop_overrides and not node_is_conditional and clean_p in ln.__props__:
                        existing = ln.__props__[clean_p]
                        ev = existing.__dict__.get('value', [])
                        merged = _apply_scheme(lp.value, ev, merge_scheme)
                        if merged is None:
                            ln - existing
                        else:
                            existing.__dict__['value'] = merged
                            existing.resolve()
                    else:
                        ln + lp

            # collect conditional nodes after all their properties have been gathered
            if node_is_conditional:
                for cond in node_overrides:
                    overlay_nodes.setdefault(cond, []).append(ln)

        # Register collected overlay subtrees on the tree
        for cond_name, nodes in overlay_nodes.items():
            lt._metadata.setdefault('overlay_subtrees', {})[cond_name] = nodes

        lt.resolve()

        # are there any nodes in the tree with properties containing a merge ?
        #   - as the value ?
        #   - as the key in a dictionary ?
        # lt.print()
        for n in lt:
            new_node = None
            props_to_delete = []
            for p in n:
                new_list = []

                # "<<+" is the extended expand
                # "<<*" is a node extended expand
                expand_string = "<<+"
                if p.name == "<<*":
                    _debug( f"node extension <<* detected in node {p.node.abs_path}" )
                    # to make the standard processing work below, we upgrade the
                    # property to json formatted if it already isn't
                    expand_string = "<<*"
                    if p.pclass != "json":
                        p.pclass = "json"
                        p.__dict__["value"] = json.dumps(p.value)

                    # we could do special processing here, with merging, etc, but
                    # for now, we'll just leave it as a placeholder, since it is
                    # better to have it as generic as possible.
                    # for label_prop in p.value:
                    #     tgt_node = lt.lnodes(label_prop)
                    #     if tgt_node:
                    #         print( "[DBG]: target found, pulling properties" )

                if p.pclass == "json":
                    _debug( f"json: {p.value} (len: {len(p)})" )
                    extension_found = False
                    trace_enabled = lopper.log._is_enabled(lopper.log.TRACE)
                    for x in range(0, len(p)):
                        try:
                            m_val = p[x][expand_string]
                            extension_found = True
                            _debug( f"found extension marker: {m_val}" )
                        except:
                            pass

                    if not extension_found:
                        if p.name == expand_string:
                            extension_found = True
                            _debug( f"found extension name ({expand_string})" )

                    for x in range(0, len(p)):
                        _debug( f"     [{x}] chunk: {p[x]} ({type(p[x])})" )
                        try:
                            # an exception is raised if the chunk doesn't have an index
                            # with <<+, so everything below can assume this is true.
                            if p.name == expand_string:
                                m_val = p[x]
                                dict_check = 0
                            else:
                                m_val = p[x][expand_string]
                                dict_check = x
                            lopper.log._debug( f"                      mval {m_val} ({dict_check})", level=lopper.log.TRACE )
                            # Whether we allow chunks greater than 1 to go through this loop changes
                            # the output nodes (versus json strings). Keeping the old condition around
                            # as a reference, since this may become a tunable in the future
                            # if type(m_val) == list and len(m_val) == 1 and type(m_val[dict_check]) == dict:
                            if type(m_val) == list and len(m_val) > 0 and type(m_val[dict_check]) == dict:
                                lopper.log._debug( f"-------> promote json to a node: {p.name} ({p.abs_path})", level=lopper.log.TRACE )

                                # the new node name will be: <parent node>@<number> by default
                                new_name = p.name
                                if p.name == expand_string:
                                    try:
                                        # this can be overriden by an anchor name, if discovered below
                                        new_name = p.node.name + "@" + str(x)
                                    except Exception as e:
                                        lopper.log._debug( f"Exception during new node name creation: {e}", level=lopper.log.TRACE )

                                # A secondary name (and better) for the new node, is the name of
                                # the alias (if one was used). To do that, we pull out the dictionary
                                # that was stored in the flattened yaml dict structure, and check that
                                # dictionary for identity in the anchors.
                                try:
                                    # Grab the dictionary that is at the same path as this node (minus
                                    # the leading "/" from the flattened dictionary..
                                    possible_alias = self.dct_flat[p.abs_path[1:]][x]
                                    # if there is a dictionary there, then this could have been an
                                    # expanded alias.
                                    lopper.log._debug( f"[{p.abs_path[1:]}] found {possible_alias}", level=lopper.log.TRACE )

                                    # Searching that same flattened yaml dictionary for the *same*
                                    # dictionary in another location indicates that this is an expanded
                                    # alias. We can get the name from the target anchor.
                                    i_name = None
                                    for flat_thing_name,flat_thing in self.dct_flat.items():
                                        if possible_alias is flat_thing:
                                            lopper.log._debug( f"alias/anchor identity match: {flat_thing_name}", level=lopper.log.TRACE )
                                            # we take the first hit, that's the anchor, other hits will just
                                            # be more aliases .. which point to the same anchor and of course
                                            # will also pass
                                            if not i_name:
                                                i_name = flat_thing_name

                                    if i_name:
                                        # TODO: we should look to see if there's already a node with this
                                        #       name, if so, we need the @<number>
                                        new_name = os.path.basename(i_name) #  + "@" + str(x)

                                except Exception as e:
                                    pass

                                lopper.log._debug( f"new node name: {new_name}", level=lopper.log.TRACE )
                                try:
                                    lopper.log._debug( f"checking for existing node at: {n.abs_path}/{new_name}", level=lopper.log.TRACE )
                                    node_check = lt[n.abs_path + "/" + new_name]
                                    lopper.log._debug( "node exists", level=lopper.log.TRACE )
                                except:
                                    pass

                                ## note: in the list > 1 entry list, we could do something smart with repeating
                                ##       values and make them @<x> properties.
                                new_node = LopperNode( -1, name=new_name )
                                for i,v in m_val[dict_check].items():
                                    lopper.log._debug( f"                adding prop: {i} -> {v}", level=lopper.log.TRACE )
                                    new_prop = LopperProp(i, -1, new_node, v )
                                    new_node + new_prop
                                    new_prop.resolve()

                                new_node.resolve()

                                if p.name != expand_string:
                                    n.delete( p )

                                # this is wrong, there's a bug in node adding .. we
                                # should be able to just add this to the parent node
                                # and be done.
                                # n = n + new_node
                                new_node.abs_path = n.abs_path + "/" + new_node.name
                                lt = lt + new_node
                            else:
                                if new_node:
                                    lopper.log._debug( "extension found, adding as property to the new node", level=lopper.log.TRACE )
                                    new_prop_name = new_node.name + "-xtend"
                                    new_prop = LopperProp( new_prop_name, -1, new_node, json.dumps(m_val) )
                                    new_prop.pclass = "json"
                                    new_node + new_prop
                                    new_prop.resolve()
                                else:
                                    if type(m_val) == dict:
                                        lopper.log._debug( f"extending properties to node: {n.abs_path}", level=lopper.log.TRACE )
                                        for i,v in m_val.items():
                                            lopper.log._debug( f"                    adding prop: {i} -> {v}", level=lopper.log.TRACE )
                                            new_prop = LopperProp(i, -1, n, v )
                                            n + new_prop
                                            new_prop.resolve()

                                    # unroll a loop ?
                                    if type(m_val) == list:
                                        possible_merge = m_val
                                        nested_lists = any(isinstance(i, list) for i in possible_merge)
                                        newlist = possible_merge
                                        while nested_lists:
                                            newlist = [item for items in newlist for item in items]
                                            nested_lists = any(isinstance(i, list) for i in newlist)

                                        new_list.extend(newlist)
                                    else:
                                        new_list.extend( [m_val] )

                        # catches the check for expand_string ("<<+" or "<<*")
                        except Exception as e:
                            if extension_found:
                                new_list.append(p[x])

                    # This delete blows up the iteration. We need to save the
                    # list of properties to delete and delete them AFTER we
                    # finish the loop end of the loop through the property
                    # chunks
                    if p.name == expand_string:
                        props_to_delete.append(p)
                        #n.delete( p )

                    # we've finished looping through all the json chunks
                    if new_list and extension_found:
                        # we do this to avoid the wrapping routines in LopperProperty
                        p.__dict__["value"] = json.dumps(new_list)
                        p.resolve( False )

            # we've finished looping through all the properties
            if props_to_delete:
                for p in props_to_delete:
                    n.delete(p)

        lt.sync()
        self._dts_content_lift( lt )
        return lt

    @staticmethod
    def _dts_number( raw, what ):
        """Return the integer a yaml value stands for, or stop.

        Accepts an integer, a string holding one (decimal or 0x hex), or a
        size written for a person ("2GB", "512 MB"; powers of 1024). There
        is no default: a value that cannot be read is an error.
        """
        if isinstance(raw, (list, tuple)):
            if len(raw) != 1:
                _error( f"{what} must be a single value, got {list(raw)!r}", also_exit=1 )
            raw = raw[0]
        if isinstance(raw, bool):
            _error( f"{what} must be a number, got {raw!r}", also_exit=1 )
        if isinstance(raw, int):
            return int(raw)
        if isinstance(raw, str):
            text = raw.strip()
            try:
                return int(text, 0)
            except ValueError:
                pass
            try:
                import humanfriendly
                return humanfriendly.parse_size( text, binary=True )
            except Exception:
                pass
        _error( f"{what} is {raw!r}, which is not a number or a size", also_exit=1 )

    @staticmethod
    def _dts_cells( value, count, what ):
        """Split an integer into ``count`` 32-bit cells, most significant first."""
        if count < 1 or value < 0 or value >> (32 * count):
            _error( f"{what} ({hex(value)}) does not fit in {count} cell(s)", also_exit=1 )
        return [ (value >> (32 * (count - 1 - i))) & 0xffffffff for i in range(count) ]

    def _dts_content_lift( self, lt ):
        """Lift the "<<dts" node out of the tree and keep it as dts text.

        The text is stored in the tree's metadata under DTS_CONTENT_KEY for
        whoever compiles the system device tree to pick up. The node is
        removed, so the tree that is returned holds only what is to be
        joined as yaml.

        Before it is written the content gets the mechanical expansions a
        yaml input is allowed, and nothing that needs to know what a node
        means:

          - start + size become reg, using the #address-cells and
            #size-cells the parent node states
          - a size written for a person ("2GB") becomes a number
          - "&label" becomes a reference dtc resolves

        Anything that cannot be written faithfully as dts stops the run
        with the node named. There are no defaults and nothing is guessed:
        a number too large for a cell is an error, not something to
        truncate.
        """
        wrappers = [ n for n in lt if n.name == DTS_DIRECTIVE ]
        if not wrappers:
            return

        # to_tree() is shared with the json front end, which has no yaml_source
        source = getattr( self, "yaml_source", None ) or \
                 getattr( self, "json_source", None ) or "yaml input"
        top = "/" + DTS_DIRECTIVE
        for w in wrappers:
            if w.abs_path != top:
                _error( f"{source}: {DTS_DIRECTIVE} at {w.abs_path} is not at the top "
                        f"level. It wraps device tree content for the whole input, "
                        f"so it is a top-level node.", also_exit=1 )
        wrapper = wrappers[0]

        if wrapper.__props__:
            _error( f"{source}: {DTS_DIRECTIVE} holds nodes, but has the properties "
                    f"{sorted(wrapper.__props__)}. Put them in a node.", also_exit=1 )

        # Conditions and overlays describe a tree that may or may not come to
        # be, which dts has no way to say.
        for cond, cond_nodes in lt._metadata.get('overlay_subtrees', {}).items():
            for n in cond_nodes:
                if n.abs_path == top or n.abs_path.startswith(top + "/"):
                    _error( f"{source}: {n.abs_path} is conditional on '{cond}'. Content "
                            f"under {DTS_DIRECTIVE} is compiled as dts, which cannot "
                            f"carry a condition. Move it out of {DTS_DIRECTIVE}.",
                            also_exit=1 )

        content = [ n for n in lt if n.abs_path.startswith(top + "/") ]
        for n in content:
            if n.name == "lopper-overlays":
                _error( f"{source}: {n.abs_path}: lopper-overlays cannot be under "
                        f"{DTS_DIRECTIVE}, which is compiled as dts.", also_exit=1 )

        references = {}
        for n in content:
            where = f"{source}: {n.abs_path[len(top):]}"

            has_start = "start" in n.__props__
            has_size = "size" in n.__props__
            if has_start or has_size:
                if not (has_start and has_size):
                    _error( f"{where} has {'start' if has_start else 'size'} without "
                            f"{'size' if has_start else 'start'}. Give both, or reg.",
                            also_exit=1 )
                if "reg" in n.__props__:
                    _error( f"{where} has reg as well as start and size. Give one "
                            f"or the other.", also_exit=1 )
                parent = n.parent
                cells = {}
                for cell_prop in ( "#address-cells", "#size-cells" ):
                    if parent is None or parent is wrapper or cell_prop not in parent.__props__:
                        _error( f"{where} gives start and size, which need the parent "
                                f"node to state {cell_prop} here. The system device tree "
                                f"has not been read at this point, so it cannot be taken "
                                f"from there. State it, or give reg.", also_exit=1 )
                    cells[cell_prop] = self._dts_number(
                        parent.__props__[cell_prop].value, f"{where}: parent {cell_prop}" )

                start = self._dts_number( n.__props__["start"].value, f"{where}: start" )
                size = self._dts_number( n.__props__["size"].value, f"{where}: size" )
                reg = self._dts_cells( start, cells["#address-cells"], f"{where}: start" ) + \
                      self._dts_cells( size, cells["#size-cells"], f"{where}: size" )
                n.delete( "start" )
                n.delete( "size" )
                n["reg"] = reg

            for name in list(n.__props__):
                prop = n.__props__[name]
                if prop.pclass == "json":
                    continue
                value = prop.value
                values = list(value) if isinstance(value, (list, tuple)) else [ value ]

                is_ref = [ isinstance(v, str) and bool(_DTS_REF_RE.match(v)) for v in values ]
                if any(is_ref):
                    cells = []
                    for v, ref in zip(values, is_ref):
                        if ref:
                            cells.append( v )
                        elif isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xffffffff:
                            cells.append( hex(v) )
                        else:
                            _error( f"{where}: {name} mixes a label reference with "
                                    f"{v!r}. A reference can sit beside numbers that "
                                    f"fit a cell, and nothing else.", also_exit=1 )
                    # print() would write "&label" as a string. Stand a marker in
                    # for the value and put the reference in once it is text.
                    marker = f"lopper-dts-ref-{len(references)}"
                    references[marker] = "<" + " ".join(cells) + ">"
                    n[name] = marker
                    continue

                for v in values:
                    if isinstance(v, int) and not isinstance(v, bool) and not 0 <= v <= 0xffffffff:
                        _error( f"{where}: {name} holds {hex(v) if v >= 0 else v}, which "
                                f"does not fit a 32-bit cell. Write it as the cells it "
                                f"occupies, e.g. [0x1, 0x0].", also_exit=1 )

        import io
        body = io.StringIO()
        for child in list(wrapper.child_nodes.values()):
            child.print( body )
        text = body.getvalue()

        for marker, reference in references.items():
            quoted = f'"{marker}"'
            if text.count( quoted ) != 1:
                _error( f"{source}: could not write the label reference {reference} "
                        f"under {DTS_DIRECTIVE} as dts", also_exit=1 )
            text = text.replace( quoted, reference )

        lt.delete( wrapper )
        lt.sync()

        lt._metadata[DTS_CONTENT_KEY] = "/ {\n" + text + "\n};\n"

    def to_json( self, outfile = None, verbose = 0 ):
        """ Export LopperJSON tree to a json output file

        Args:
           outfile (string): path to a json output file

        Returns:
           Nothing
        """
        if self.anytree:
            trace_enabled = verbose > 2 or lopper.log._is_enabled(lopper.log.TRACE)
            # if there's only one child, we use that, which allows us to skip the Anytree
            # "root" node, without any tricks.
            no_root = False
            start_node = self.anytree
            if no_root:
                if len(self.anytree.children) == 1:
                    start_node = self.anytree.children[0]

            # at high verbosity, use an ordered dict for debug reasons
            if trace_enabled:
                dcttype=OrderedDict
            else:
                dcttype=dict

            dct = LopperDictExporter(dictcls=dcttype,attriter=sorted).export(start_node)

            lopper.log._debug("dumping export dictionary", level=lopper.log.TRACE)
            lopper.log._debug(pprint.pformat(dct), level=lopper.log.TRACE)

            if not outfile:
                print(json.dump(dct))
            else:
                pjson = json.dumps(dct, indent=4, separators=(',', ': '))
                lopper.log._debug("dumping generated json to stdout:", level=lopper.log.TRACE)
                lopper.log._debug(pjson, level=lopper.log.TRACE)

                with open( outfile, "w") as file:
                    file.write(pjson)

    def prop_expand( self, prop ):
        """Expand a property into a format a device tree can represent

        This routine is for use when json is not available as a serialization
        mechanism for imported yaml. It expands lists and dictionaries into
        a ":::" separate string, that can be carried in a device tree.

        This is mostly obsolete, but is kept for compatibility

        Args:
           Anytree Property

        Returns:
           string: serialized representation of the property
        """
        # expands a complex property type into something a device tree
        # can represent.
        prop_list = []
        if type(prop) == list:
            for item in prop:
                if type(item) == dict:
                    prop_list.extend( self.prop_expand( item ) )
                    if item != prop[-1]:
                        prop_list.append( ":::" )
                else:
                    prop_list.append( item )

            return prop_list
        elif type(prop) == dict:
            value_types = None
            uniform_values = True
            for k,v in prop.items():
                if not value_types:
                    value_types = type(v)
                else:
                    if value_types != type(v):
                        uniform_values = False

            # temporarily turning off uniform values, to see if it makes
            # processing easier
            uniform_values = False

            for k,v in prop.items():
                # expand again, in case the value is a dictionary ...
                v_exp = self.prop_expand( v )
                # unwind lists of one, only at this level
                if type(v_exp) == list and len(v_exp) == 1:
                    v_exp = v_exp[0]

                if uniform_values:
                    # type #2
                    prop_list.append( v_exp )
                else:
                    # type #1
                    prop_list.append( str(k) + ":" + str(v_exp) )

            return prop_list
        else:
            return prop


    def print( self ):
        """ Print/Render tree representation of the YAML input

        Args:
            None

        Returns:
            Nothing
        """
        print( RenderTree( self.anytree ) )

    def props( self, node ):
        """Create a dictionary representation of Node attributes

        Gather a dictionary representation of the properties of a LopperJSON
        Node.

        This routine skips internal members of a node, and returns only
        attributes that are meaningful to the caller.

        It knows how to expand node references and returns them as properties
        of the node.

        Args:
            node (AnyTreeNode): node to export as dictionary

        Returns:
            dict of node names -> properties
        """
        pdict = {}
        for a in node.__dict__:
            if not a.startswith( "_NodeMixin" ):
                # if we have a list, and the elements are a dictionary, we need
                # to expand the dict and add them individually. If it is just a
                # list, we add it by itself.
                pdict[a] = node.__dict__[a]

        return pdict

    def path( self, node ):
        """Determine the string representation of a Node's path

        Generate and return a string that represents the path of a node in
        the Yaml internal tree.

        Args:
            node (AnyTreeNode): node to query for path

        Returns:
            string: absolute path of the node
        """
        path_gen=""
        for p in node.path:
            if p.name == "root":
                if len(node.path) == 1:
                    path_gen += "/"
            else:
                path_gen += "/" + p.name

        return path_gen

    def dump( self ):
        """Dump/print the internal representation of the YAML tree

        Debug routine to print the details of the Tree created for the
        input YAML or LopperTree

        Args:
            None

        Returns:
            None
        """
        for node in PreOrderIter(self.anytree):
            print( f"node: {node.name} depth: {node.depth}" )
            print( f"   raw: {node}" )
            print( "   attributes:" )
            for a in node.__dict__:
                if not a.startswith( "_NodeMixin" ):
                    print( f"        {a}: {node.__dict__[a]}")
            print( f"   path: {type(node.path)}" )
            path_gen=""
            for p in node.path:
                print( f"      path node: {p}" )
                if p.name == "root":
                    if len(node.path) == 1:
                        path_gen += "/"
                else:
                    path_gen += "/" + p.name
            print( f"   full path: {path_gen}" )

    def flatten(self,d):
        out = {}
        for key, val in d.items():
            if isinstance(val, dict):
                val = [val]
            if isinstance(val, list):
                for subdict in val:
                    if isinstance(subdict,dict):
                        deeper = self.flatten(subdict).items()
                        out.update({key + '_' + key2: val2 for key2, val2 in deeper})
            else:
                out[key] = val
        return out

    def load_tree( self, tree = None ):
        """Load/Read a LopperTree into a YAML representation

        Create an internal tree object from an input LopperTree. The tree can be
        passed directly to this routine, or already be part of the object
        through initialization.

        Args:
            tree (LopperTree,optional): LopperTree representation of a device tree

        Returns:
            Nothing
        """
        in_tree = tree
        if not in_tree:
            in_tree = self.tree

        if not in_tree:
            print( "[ERROR]: no tree provided" )
            sys.exit(1)

        importer = LopperTreeImporter(Node)
        importer.boolean_as_int = self.boolean_as_int
        self.anytree = importer.import_(in_tree["/"])


def _convert_ordered_dict(obj):
    """Recursively convert OrderedDicts to regular dicts while preserving HexInt values.

    This is an alternative to json.loads(json.dumps(obj)) that preserves
    ruamel.yaml scalar types like HexInt for proper hex formatting in YAML output.

    Args:
        obj: The object to convert (dict, list, or scalar)

    Returns:
        The converted object with OrderedDicts replaced by regular dicts
    """
    if isinstance(obj, OrderedDict):
        return {k: _convert_ordered_dict(v) for k, v in obj.items()}
    elif isinstance(obj, dict):
        return {k: _convert_ordered_dict(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_convert_ordered_dict(item) for item in obj]
    else:
        # Preserve HexInt and other scalar types
        return obj


class LopperYAML(LopperJSON):
    """YAML read/writer for Lopper

    A Lopper "container" around a yaml input/output.

    This class is capable of reading a yaml inputfile, and
    creating a LopperTree. It is also capabable of taking a
    LopperTree and creating a yaml description of that tree.

    See LopperJSON for the details of conversion between the
    formats.
    """
    def __init__( self, yaml_file = None, tree = None, config = None ):
        """
        Initialize a a LopperYAML representation from either a yaml file
        or from a LopperTree.

        Args:
           yaml_file (string,optional): path to a yaml input file
           tree (LopperTree,optional): reference to a LopperTree
           config (configparser,optional): configuration instructions

        Returns:
           LopperYAML object: self
        """
        super().__init__( tree, json = None, config = config )

        self.yaml_source = yaml_file

        if config:
            try:
                self.boolean_as_int = config.getboolean( 'yaml','bool_as_int' )
            except:
                pass

            try:
                self.lists_as_nodes = config.getboolean( 'yaml','lists_as_nodes' )
            except:
                pass

            try:
                self.scalar_as_lists = config.getboolean( 'yaml','scalar_as_lists' )
            except:
                pass

        if self.yaml_source and self.tree:
            print( "[ERROR]: both yaml and lopper tree provided" )
            sys.exit(1)

        if self.yaml_source:
            self.load_yaml( self.yaml_source )


    def to_yaml( self, outfile = None, verbose = 0 ):
        """ Export LopperYAML tree to a yaml output file

        Args:
           outfile (string): path to a yaml output file

        Returns:
           Nothing
        """
        if self.anytree:
            trace_enabled = verbose > 2 or lopper.log._is_enabled(lopper.log.TRACE)
            # if there's only one child, we use that, which allows us to skip the Anytree
            # "root" node, without any tricks.
            no_root = False
            start_node = self.anytree
            if no_root:
                if len(self.anytree.children) == 1:
                    start_node = self.anytree.children[0]

            # at high verbosity, use an ordered dict for debug reasons
            if trace_enabled:
                dcttype=OrderedDict
            else:
                #dcttype=dict
                dcttype=OrderedDict

            # Traverse the AnyTree structure and rename 'custom_parent' to 'parent'
            def update_custom_parent(node):
                if hasattr(node, 'custom_parent_value'):
                    node.__dict__['parent'] = node.__dict__.pop('custom_parent_value')

                for child in node.children:
                    update_custom_parent(child)

            update_custom_parent(start_node)  # Update the custom attributes first

            dct = LopperDictExporter(dictcls=dcttype,attriter=sorted).export(start_node)
            # Convert OrderedDicts to regular dicts while preserving HexInt values
            # for proper hex formatting in YAML output. This replaces the previous
            # json.loads(json.dumps(dct)) approach which lost HexInt type info.
            dct = _convert_ordered_dict(dct)

            lopper.log._debug("to_yaml: dumping export dictionary", level=lopper.log.TRACE)
            lopper.log._debug(pprint.pformat(dct), level=lopper.log.TRACE)

            if version.parse(ruamel.yaml.__version__) < version.parse("0.18"):
                yaml = ruamel.yaml
                yaml_obj = None
            else:
                yaml_obj = YAML(typ='safe')
                yaml_obj.default_flow_style = False
                yaml_obj.canonical = False
                yaml_obj.default_style = None
                # Add representer for HexInt to output hex format (0xff instead of 255)
                yaml_obj.representer.add_representer(
                    HexInt,
                    lambda dumper, data: dumper.represent_scalar('tag:yaml.org,2002:int', hex(data))
                )

            # This stops tags from being output.
            # We could make this a configuration option in the future

            # The emitter is only valid for a non ruamel yaml, which is no longer
            # supported
            # yaml.emitter.Emitter.process_tag = lambda self, *args, **kw: None
            if not outfile:
                if yaml_obj:
                    from io import StringIO
                    buf = StringIO()
                    yaml_obj.dump(dct, buf)
                    print(buf.getvalue())
                else:
                    print(yaml.dump(dct))
            else:
                lopper.log._debug(str(RenderTree(self.anytree.root)), level=lopper.log.TRACE)
                lopper.log._debug("dumping generated yaml to stdout:", level=lopper.log.TRACE)
                if version.parse(ruamel.yaml.__version__) < version.parse("0.18"):
                    lopper.log._debug(ruamel.yaml.dump(dct,
                                                       default_flow_style=False,
                                                       canonical=False,
                                                       default_style=None), level=lopper.log.TRACE)
                else:
                    from io import StringIO

                    buf = StringIO()
                    yaml_obj.dump(dct, buf)
                    lopper.log._debug(buf.getvalue(), level=lopper.log.TRACE)

                with open( outfile, "w") as file:
                    if version.parse(ruamel.yaml.__version__) < version.parse("0.18"):
                        ruamel.yaml.round_trip_dump(dct, file,
                                                    default_flow_style=False,
                                                    canonical=False,
                                                    default_style=None)
                    else:
                        yaml_obj.dump(dct, file )



    def load_yaml( self, filename = None ):
        """Load/Read a YAML file into tree structure

        Create an internal tree object from an input YAML file. The file can be
        passed directly to this routine, or already be part of the object
        through initialization.

        Args:
            filename (string,optional): path to yaml file to read

        Returns:
            Nothing
        """
        in_name = self.yaml_source

        if filename:
            in_name = filename
        if not in_name:
            print( "[ERROR]: no yaml source provided" )

        iny = open( in_name )

        if version.parse(ruamel.yaml.__version__) < version.parse("0.18"):
            self.dct = ruamel.yaml.safe_load( iny )
        else:
            yaml = YAML(typ='safe')
            self.dct = yaml.load( iny )

        if not self.dct:
            print( "[ERROR]: no data available to load" )
            sys.exit(1)

        # this renames "parent" keys to "custom_parent", so that the anytree
        # loading won't hit an internal assert (where it checks for parent)
        orig_dct = self.dct
        new_dct = preprocess_yaml_data_in_place( self.dct )
        self.dct = new_dct

        # flatten the dictionary so we can look up aliases and anchors
        # by identity later .. without needing to recurse
        self.dct_flat = flatten_dict(self.dct,separator="/")
        importer = LopperDictImporter(Node)
        importer.lists_as_nodes = self.lists_as_nodes
        self.anytree = importer.import_(self.dct)

        reparent_nodes_by_specified_path( self.anytree, self.dct )

        # This walks the tree and fixes the preprocesed "custom_parent"
        # keys to "parent"
        postprocess_anytree_tree( self.anytree )

    @staticmethod
    def create_merger():
        """Create a merger configuration or indicate a fallback.

        This method attempts to create a deepmerge `Merger` configuration with specific strategies
        for handling lists, dictionaries, and sets if the deepmerge library is available.

        Strategies:
            - Lists are appended.
            - Dictionaries are merged.
            - Sets are united.
            - Fallback strategies and conflict strategies use `override`.

        Returns:
            Merger object configured with specific strategies if available, otherwise None.
        """
        if DEEPMERGE_AVAILABLE:
            return Merger(
                [
                    (list, ["append"]),  # Strategy for lists
                    (dict, ["merge"]),   # Strategy for dictionaries
                    (set, ["union"])     # Strategy for sets
                ],
                ["override"],           # Default strategy for other types
                ["override"]            # Strategy for type conflicts
            )
        return None  # Return None when deepmerge isn't available

    @staticmethod
    def deep_merge(dict1, dict2):
        """Merge two dictionaries using deepmerge or custom logic.

        Depending on the availability of the deepmerge library, this method will either
        merge the dictionaries using deepmerge strategies or revert to custom recursive logic
        to perform the merging.

        Args:
            dict1 (dict): First dictionary to merge.
            dict2 (dict): Second dictionary to be merged into the first.

        Returns:
            dict: A merged dictionary containing elements from both inputs.
        """
        if DEEPMERGE_AVAILABLE:
            merger = LopperYAML.create_merger()
            return merger.merge(dict1, dict2)
        else:
            # Custom recursive merge logic
            for key, value in dict2.items():
                if key in dict1:
                    if isinstance(dict1[key], dict) and isinstance(value, dict):
                        dict1[key] = LopperYAML.deep_merge(dict1[key], value)
                    elif isinstance(dict1[key], list) and isinstance(value, list):
                        dict1[key].extend(value)
                    else:
                        dict1[key] = value
                else:
                    dict1[key] = value
            return dict1

    @staticmethod
    def yaml_to_data(yaml_file):
        """Load YAML from a file into a Python data structure.

        This method reads a YAML file and parses its content into
        Python data structures using `ruamel.yaml`.

        Args:
            yaml_file (str): Path to the YAML file to read.

        Returns:
            The data structure representation of the YAML file.
        """
        yaml = ruamel.yaml.YAML()
        with open(yaml_file, 'r') as file:
            return yaml.load(file)

    @staticmethod
    def data_to_yaml(data, file_path):
        """Write data to a YAML file.

        This method takes a Python data structure and writes it to a file as
        YAML content, ensuring proper serialization.

        Args:
            data (object): The Python data structure to serialize into YAML.
            file_path (str): The path to the file where YAML content will be written.

        Returns:
            None
        """
        yaml = ruamel.yaml.YAML()
        with open(file_path, 'w') as file:
            yaml.dump(data, file)
