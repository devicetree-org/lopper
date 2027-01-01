#/*
# * Copyright (c) 2019,2020 Xilinx Inc. All rights reserved.
# *
# * Author:
# *       Bruce Ashfield <bruce.ashfield@xilinx.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

import struct
import sys
import types
import os
import re
import shutil
from pathlib import Path
from pathlib import PurePath
import tempfile
from enum import Enum
import textwrap
from collections import UserDict
from collections import OrderedDict
from collections import Counter
from io import StringIO
import copy
import json

import lopper.base
from lopper.base import lopper_base
from lopper.fmt import LopperFmt

from lopper.log import _warning, _info, _error, _debug
import lopper.log
import logging

import lopper.schema
import lopper.audit

lopper.log._init( __name__ )
lopper.log._init( "tree.py" )

# must be set to the Lopper class to call
global Lopper

import inspect

def dump_caller(fn):
    """
    utility routiner to dump the caller stack. You can use this
    as a decorator to a function. Simply add @dump_caller before
    the function definition and the stack will be dumped on each
    call.
    """
    def wrapper(*args, **kwargs):
        # Get the current frame
        current_frame = inspect.currentframe()

        # Get the caller's frame (1 level back)
        caller_frame = current_frame.f_back
        caller_info = inspect.getframeinfo(caller_frame)

        # Get the caller's caller's frame (2 levels back)
        caller_of_caller_frame = caller_frame.f_back
        caller_of_caller_info = inspect.getframeinfo(caller_of_caller_frame)

        print(f"Caller of '{fn.__name__}' called from:")
        print(f"  File: {caller_info.filename}, Line: {caller_info.lineno}, Function: {caller_info.function}")
        print(f"Caller of caller of '{fn.__name__}' called from:")
        print(f"  File: {caller_of_caller_info.filename}, Line: {caller_of_caller_info.lineno}, Function: {caller_of_caller_info.function}\n")

        return fn(*args, **kwargs)

    return wrapper

def dump_caller_small(fn):
    """
    This is the same as dump_caller, except it only dumps
    one frame deep.
    """

    def wrapper(*args, **kwargs):
        # Get information about the caller
        frame = inspect.currentframe().f_back
        caller_info = inspect.getframeinfo(frame)

        print(f"Caller of '{fn.__name__}' called from:")
        print(f"File: {caller_info.filename}, Line: {caller_info.lineno}, Function: {caller_info.function}")

        return fn(*args, **kwargs)

    return wrapper

# utility function to return true or false if a number
# is 32 bit, or not.
def check_32_bit(n):
    return (n & 0xFFFFFFFF00000000) == 0

def chunks(l, n):
    # For item i in a range that is a length of l,
    for i in range(0, len(l), n):
        # Create an index range for l of n items:
        yield l[i:i+n]

def dtc_escape_string(s):
    try:
        result = []
        for c in s:
            code = ord(c)
            if c == '"':
                result.append(r'\"')
            elif c == '\\':
                result.append(r'\\')
            elif code < 32 or code >= 127:
                result.append('\\{:03o}'.format(code))
            else:
                result.append(c)
        return ''.join(result)
    except Exception as e:
        # this could be logged, but for now, just return
        # the input value
        return s

def is_json_encoded(s):
    try:
        json.loads(s)
        return True
    except (ValueError, TypeError):
        return False

def chunks_variable(lst, chunk_sizes):
    """
    Splits a Python list into variable sized records of different sizes

    Args:
        lst: the list to be chunked
        chunk_sizes: a list of integers representing the sizes of the chunks

    Yields:
        A list of variable length, where each list is a chunk
    """
    if sum(chunk_sizes) != len(lst):
        raise ValueError( f"The sum of chunk sizes: {sum(chunk_sizes)} ({chunk_sizes}) must be "
                          f"equal to the length of the list ({len(lst)})" )

    start = 0

    for size in chunk_sizes:
        end = start + size
        chunk = lst[start:end]
        yield chunk
        start = end

def _resolve_overlay_fixups(tree, fixups, local_fixups=None):
    """Patch 0xffffffff phandle placeholders left by dtc plugin compilation.

    Called at overlay_tree() build time, after all overlay nodes have been
    merged into the result tree, so phandles are resolved against a complete
    and final tree rather than the base tree at registration time.

    Args:
        tree:    the merged result LopperTree (base + overlay nodes)
        fixups:  dict produced by _unwrap_overlay_tree():
                   { phandle_target_label:
                       [(fragment_label, relative_path, prop_name, byte_offset_str), ...] }
                 fragment_label    — label of the overlay target node (e.g. "amba_pl")
                 relative_path     — path below that target to the property-holder node,
                                     e.g. "/zyxclmm_drm" or "" if on the target itself
                 phandle_target_label is the label whose phandle value replaces 0xffffffff

    Because each entry stores a label + relative path rather than a baked abs_path,
    resolution always uses the label's current location in the result tree.  Any
    rename or move of the target node by an assist between registration and
    overlay_tree() build time is handled transparently — no fallback needed.
    """
    for label, refs in fixups.items():
        nodes = tree.lnodes(label, exact=True)
        if not nodes:
            continue
        target_phandle = nodes[0].phandle
        if target_phandle is not None and target_phandle < 0:
            continue
        if not target_phandle:
            # dtc only assigns a phandle to a node something references. A node
            # referenced *only* by the overlay therefore has none, and skipping
            # here would leave the placeholder in place for the one case this
            # resolution exists to handle. Mint one, as phandle reference
            # resolution does elsewhere.
            target_phandle = tree.phandle_gen()
            nodes[0].phandle = target_phandle
        for ref in refs:
            try:
                frag_label, relative_path, prop_name, byte_offset_str = ref
                byte_offset = int(byte_offset_str)
                if frag_label is None:
                    # Top-level fixup (/chosen, /aliases): the holder is at this
                    # absolute path, there is no fragment target to locate it by.
                    node_path = relative_path
                else:
                    frag_nodes = tree.lnodes(frag_label, exact=True)
                    if not frag_nodes:
                        continue
                    node_path = frag_nodes[0].abs_path + relative_path
                if node_path not in tree.__nodes__:
                    continue
                node = tree.__nodes__[node_path]
                if prop_name not in node.__props__:
                    continue
                prop = node.__props__[prop_name]
                val = list(prop.__dict__.get('value', []))
                idx = byte_offset // 4
                if idx < len(val):
                    val[idx] = target_phandle
                    prop.__dict__['value'] = val
                    try:
                        prop.resolve()
                    except Exception:
                        pass
            except Exception:
                pass

    # Resolving both fixup kinds through this one entry means a caller that has
    # unwrapped an overlay cannot forget the local fixups (the #800 footgun).
    if local_fixups:
        _resolve_overlay_local_fixups(tree, local_fixups)


def _resolve_overlay_local_fixups(tree, local_fixups):
    """Patch in-overlay (__local_fixups__) phandle references by byte offset.

    Args:
        tree:  the merged result LopperTree (base + overlay nodes)
        local_fixups: list of (holder_real_path, prop_name, byte_offset,
                      target_real_path) produced by _unwrap_overlay_tree().

    Unlike global __fixups__ (which substitute an *external* label's phandle
    into a 0xffffffff placeholder), a local fixup references a node defined
    *inside* the same overlay. Both holder and target were grafted into the
    result tree; the target's phandle there (after any renumbering on merge) is
    authoritative, so we write that into the exact cell dtc flagged. The cell is
    located by offset (idx = byte_offset // 4) — never by value-matching, which
    would mis-bind specifier cells in multi-cell properties.
    """
    for holder_path, prop_name, byte_offset, target_path in local_fixups:
        try:
            holder = tree.__nodes__.get(holder_path)
            target = tree.__nodes__.get(target_path)
            if holder is None or target is None:
                lopper.log._warning(
                    f"local fixup: holder '{holder_path}' or target "
                    f"'{target_path}' not in merged tree, skipping")
                continue
            if prop_name not in holder.__props__:
                continue
            target_phandle = target.phandle
            if not target_phandle or target_phandle < 0:
                continue
            prop = holder.__props__[prop_name]
            val = list(prop.__dict__.get('value', []))
            idx = int(byte_offset) // 4
            if idx < len(val):
                val[idx] = target_phandle
                prop.__dict__['value'] = val
                try:
                    prop.resolve()
                except Exception:
                    pass
        except Exception:
            pass


def _apply_overlay_symbol_labels(tree, symbol_labels):
    """Register overlay __symbols__ labels on the merged tree nodes.

    Args:
        tree:  the merged result LopperTree (base + overlay nodes)
        symbol_labels: list of (real_path, label) produced by
                       _unwrap_overlay_tree() from the overlay's /__symbols__.

    dtc records the label of each labelled overlay node separately under
    /__symbols__. The phandle/local-fixup resolution above rebinds cell values
    but does not carry labels, so a labelled overlay node (e.g.
    storage_partition:) would otherwise lose its label on merge. Register it on
    the corresponding merged node so references and DTS output keep the label.
    """
    for real_path, label in symbol_labels:
        try:
            node = tree.__nodes__.get(real_path)
            if node is None:
                continue
            node.label = label
            tree.__lnodes__[label] = node
        except Exception:
            pass


# Prefix of the node that carries a comment through the compile when the comment
# sits where a property is not allowed: after a subnode, since dts wants a node's
# properties before its subnodes. A node is legal there and keeps its place among
# the siblings, so the comment comes back out where it went in. The node is
# unwrapped on output -- only the comment it holds is emitted.
LOPPER_COMMENT_CONTAINER = "lopper-comment-container-"

# Node that holds the comments written at the top level of the source, outside
# any node. Those have no position in the tree -- there is the root and the
# root's children, and "between two top-level blocks" is neither -- so they are
# parked here, where a property is legal, and emitted after the tree. The node
# itself is never written out.
LOPPER_COMMENT_HOLDER = "__lopper-comments__"
LOPPER_COMMENT_HOLDER_PATH = "/" + LOPPER_COMMENT_HOLDER

# Lopper-internal nodes that must be skipped during DTS output.
# Add any new internal node paths here rather than adding per-path checks.
_LOPPER_INTERNAL_NODES = frozenset({
    "/__lopper-phandles__",
    LOPPER_COMMENT_HOLDER_PATH,
    # Note: /__lopper-overlays__ is NOT listed here. It must be emitted to the
    # output DTS (so a second-pass invocation can deserialize it), and is
    # explicitly deleted from the tree by _deserialize_overlay_subtrees() after
    # reconstruction so it never appears in further output.
})


def _merge_node_into_tree(tree, ov_node):
    """Recursively merge an overlay node into a tree at ov_node.abs_path.

    If the path exists in tree: replace that node's own props with the overlay
    node's props (complete replacement at prop granularity), then recurse into
    overlay children. Base children with no overlay counterpart are kept.

    If the path does not exist: deep-copy the entire overlay subtree into tree.
    """
    import copy as _copy
    try:
        base_node = tree[ov_node.abs_path]
    except (KeyError, Exception):
        base_node = None

    if base_node is None:
        # Path lookup failed — the YAML may have placed the node under a bus
        # (e.g. /axi/timer@f1e90000) but the SDT has it at a different location
        # (e.g. /timer@f1e90000 on Versal2).  Search by node name as a fallback
        # so conditional property overrides still reach the correct node.
        node_name = ov_node.abs_path.rsplit('/', 1)[-1]
        candidates = [ n for n in tree.__nodes__.values() if n.name == node_name ]
        if len(candidates) == 1:
            base_node = candidates[0]

    if base_node is None:
        # copy.deepcopy on a LopperNode routes through LopperNode.__deepcopy__,
        # which resets number=-1 and drops parent/tree backrefs — exactly right
        # for a node being grafted into a different tree.  LopperNode.__call__()
        # would also copy but leaves state='init' requiring a separate resolve().
        new_node = _copy.deepcopy(ov_node)
        tree.add(new_node, dont_sync=True)
        # Resolve props so string_val is populated for DTS output
        try:
            new_node.resolve()
        except Exception:
            pass
        return

    # Replace / add props from overlay node into base node by writing directly
    # into __props__.  LopperNode.merge() does something similar but routes
    # through export()/load() which carries FDT round-trip overhead we don't
    # need here — the result tree is an in-memory copy that never syncs to FDT.
    # Tolerated duplication: if LopperNode.merge() is ever simplified, revisit.
    for prop_name, prop in ov_node.__props__.items():
        new_prop = _copy.deepcopy(prop)
        base_node.__props__[prop_name] = new_prop
        new_prop.node = base_node
        try:
            new_prop.resolve()
        except Exception:
            pass

    # Apply deletions recorded by yaml.py for the 'delete' merge scheme
    for prop_name in ov_node.__dict__.get('_props_to_delete', set()):
        base_node.__props__.pop(prop_name, None)

    # Recurse into overlay children; base children not in overlay pass through
    for child in list(ov_node.child_nodes.values()):
        _merge_node_into_tree(tree, child)


# used in node_filter
class LopperAction(Enum):
    """Enum class to define the actions available in Lopper's node_filter function
    """
    DELETE = 1
    REPORT = 2
    WHITELIST = 3
    BLACKLIST = 4
    NONE = 5

class LopperProp():
    """Class representing a device tree property

    This class implements:
       - resolve(): to update information / state against a device tree
       - sync(): to write changes back to the device tree
       - utility routines for easy access and iteration of the values

    Attributes:
       - __modified__: Flag to indicate if the property has been changed
       - __pstate__: The state of the property. For internal use only.
                     Values can be: "init", "resolved", "syncd" or "deleted"
       - __dbg__: The debug/verbosity level of property operations. 0 is no
                  debug, and levels increase from there.

       - name: The property name
       - value: The property value (always as a list of values)
       - node: The node that contains this property
       - number: The property offset within the containing node (rarely used)
       - string_val: The enhanced printed string representation of a property
       - type: The type of a property, "comment", "preamble" or "list"
       - abs_path: The absolute device tree path to this property

    """
    def __init__(self, name, number = -1, node = None, value = None, debug_lvl = 0 ):
        self.__modified__ = True
        self.__pstate__ = "init"
        self.__dbg__ = debug_lvl

        self.name = name
        self.node = node
        self.number = number

        self.string_val = "**unresolved**"
        self.pclass = ""
        self.ptype = ""
        self.binary = False

        self.phandle_resolution = True

        self.abs_path = ""

        # Back-reference to the owning LopperNode (set by LopperNode when added)
        self._node = None

        # Assign straight into __dict__ rather than through the overridden
        # __setattr__, which resolves on every assignment.  Resolving here
        # would run against a property that has its name but not yet its
        # value, and a formatter selected by that name will act on whatever
        # is there: a property constructed as "lopper-preamble" is typed as a
        # preamble immediately, and the preamble formatter indexes the value
        # it does not yet have.  Anything built name-first has the same issue,
        # __deepcopy__ among them
        if value == None:
            self.__dict__["value"] = []
        else:
            self.__dict__["value"] = value

        # set a default ptype, since before the property is
        # resolved, it may be used in some sort of test that
        # needs a type
        self.ptype = self.property_type_guess()


    def __deepcopy__(self, memodict={}):
        """ Create a deep copy of a property

        Properties have links to nodes, so we need to ensure that they are
        cleared as part of a deep copy.

        """
        if self.__dbg__ > 1:
            lopper.log._debug( f"property '{self.name}' deepcopy start: {[self]}" )
            lopper.log._debug( f"         value type: {type(self.value)} value: {self.value}" )

        new_instance = LopperProp(self.name)

        # if we blindly want everything, we'd do this update. But it
        # is easier to pick out the properties that we do want, versus
        # copying and undoing.
        #      new_instance.__dict__.update(self.__dict__)
        new_instance.__dbg__ = copy.deepcopy( self.number, memodict )
        # we use __dict__ for the value assignemnt to avoid any object level
        # wrapping of the assignement (i.e. making a list, etc)
        new_instance.__dict__["value"] = copy.deepcopy( self.value, memodict )

        try:
            new_instance.__dict__["struct_value"] = copy.deepcopy( self.struct_value, memodict )
        except:
            pass
        try:
            new_instance.__dict__["list_value"] = copy.deepcopy( self.list_value, memodict )
        except:
            pass

        new_instance.__pstate__ = "init"
        new_instance.node = None

        new_instance.pclass = self.pclass
        new_instance.ptype = self.ptype
        new_instance.binary = self.binary
        new_instance.phandle_resolution = self.phandle_resolution
        new_instance._node = None  # don't copy the backref; caller sets it

        if self.__dbg__ > 1:
            lopper.log._debug( f"property deep copy done: {[self]} ({type(new_instance.value)})({new_instance.value})" )

        return new_instance

    def __str__( self ):
        """The string representation of the property

        Returns the enhanced printed property when str() is used to access
        an object.

        The string_val is composed in the resolv() function, and takes the
        format of:  <property name> = <property value>;

        Args:
           None

        Returns:
           string
        """
        return self.string_val

    def __getitem__(self, key):
        """Access a property's value by key

        Allows the property's value to be access by 'index', since
        properties are normally lists of value.

        If the property is a special type, i.e. a json pclass, then
        the value is expanded and indexed. Otherwise, the value list
        is simply indexed

        Non-integer keys return None. Unless "value" is used as a key
        and you get the raw/entire value list.

        Normal list exceptions are raised if you index outside of the
        range of the value

        Args:
          Key (int or "value")

        Returns:
          The item at the specified index

        """
        if type(key) == int:
            if self.pclass == 'json' and self.value:
                if isinstance(self.value, str):
                    loaded_j = json.loads( self.value )
                    return loaded_j[key]
                elif isinstance(self.value, list):
                    return self.value[key]
                else:
                    return self.value
            else:
                if type(self.value) == list:
                    return self.value[key]
                else:
                    return self.value
        else:
            if key == "value":
                return self.value

            return None

    def __len__(self):
        """Get the length of a property

        When using the __getitem__ access to property values, knowing
        the length is important.

        if the property is a special class (i.e. json), the lenght of
        the loaded list is returned.

        if the values are a list, the lenght of that list is returned

        if the value is a single item, 0 is returned

        Args:
           None

        Returns:
           Int: The lenght of the list

        """
        if self.pclass == 'json' and self.value:
            if isinstance(self.value, str):
                loaded_j = json.loads( self.value )
                return len(loaded_j)
            elif isinstance(self.value, list):
                return len(self.value)
            else:
                return 1
        else:
            if type(self.value) == list:
                return len(self.value)
            else:
                return 1

    def __iter__(self):
        """magic method to support iteration

        This allows the values of a property to be iterated, which
        isn't very useful. But it is useful that functions like dict()
        take this iterator and create a usable dictionary for the
        caller.

        If the property is special, like json, then you get an
        keyed return of 'value' and the loaded value

        if the property is standard, you get a keyed return of
        'value' and the value list

        Args:
            None

        Returns:
           iterator for use in dict()
        """
        if self.pclass == 'json':
            if isinstance(self.value, str):
                loaded_j = json.loads( self.value )
                for chunk in loaded_j:
                    yield chunk
            elif isinstance(self.value, list):
                for chunk in self.value:
                    yield chunk
            else:
                yield self.value
        else:
            if type( self.value ) == list:
                yield 'value', self.value
            else:
                yield 'value', [self.value]

    def int(self):
        """Get the property value as a list of integers

        Args:
           None

        Returns:
           list: integer formatted property value
        """
        ret_val = []
        for p in self.value:
            ret_val.append( p )

        return ret_val

    def hex(self):
        """Get the property value as a list of hex formatted numbers

        Args:
           None

        Returns:
           list: hex formatted property value
        """
        ret_val = []
        for p in self.value:
            ret_val.append( hex(p) )

        return ret_val

    def __setattr__(self, name, value):
        """magic method to check the setting of a LopperProp attribute

        If the attribute being set is "value" (i.e. LopperProp.value), this
        method makes sure that it is stored as a list, that the property is
        marked as modified (for future write backs) and triggers a resolve()
        of the property value.

        Args:
           name: attribute name
           value: attribute value

        Returns:
           Nothing
        """
        # a little helper to make sure that we keep up our list-ness!
        if name == "value":
            try:
                old_value = self.__dict__[name]
            except:
                old_value = []

            if type(value) != list:
                self.__dict__[name] = [ value ]
            else:
                self.__dict__[name] = value

            try:
                if Counter(old_value) != Counter(self.__dict__[name]):
                    self.__modified__ = True
            except:
                self.__modified__ = True

            self.resolve()
        else:
            self.__dict__[name] = value

    def _value(self, value ):
        """ Internal routine that directly assigns to value

        No safeguards or other processing (see __setattr__) are done, and
        the value is directly assigned

        Returns:
           Nothing
        """
        self.__dict__["value"] = value

    def merge(self, other_prop, clobber=True):
        """Merge the value of another property into this property.

        This function handles merging values of properties based on their
        types, particularly focusing on JSON-encoded lists. If both values
        are JSON-encoded lists with a single dictionary each, it merges
        those dictionaries. Otherwise, it concatenates the lists.

        For non-JSON values, the function considers a list of scenarios:
          - If both are lists, they are concatenated.
          - If one is a list and the other is not, the non-list value is
            added to the list.
          - If neither is a list, the values are combined into a list
            unless the clobber flag is set to True, in which case the second
            value overwrites the first.

        Args:
            other_prop (Property): The other property to merge into this one.
            clobber (bool): If true, overwrite with other_prop when both are
                            non-list values; otherwise, merge into a list.

        Returns:
            None: Modifies self in place, merging or setting self.value.
        """
        if self.pclass == "json" and other_prop.pclass == "json":
            lopper.log._debug( f"property merge: json -> json" )
            try:
                # Decode the JSON strings
                t1_list = json.loads(self.value)
                t2_list = json.loads(other_prop.value)

                # Check if both lists have exactly one dictionary each
                if len(t1_list) == 1 and isinstance(t1_list[0], dict) and \
                         len(t2_list) == 1 and isinstance(t2_list[0], dict):
                    # Merge the two dictionaries
                    merged_dict = {**t1_list[0], **t2_list[0]}
                    merged_data = [merged_dict]
                else:
                    # Otherwise, concatenate the lists
                    merged_data = t1_list + t2_list

                # Encode the merged result back into a JSON string
                merged_json_str = json.dumps(merged_data)

                # Assign the merged JSON string to self.value, we assign it
                # this way to avoid the automatic list handling of __setattr__
                # on the LopperProp class
                self.__dict__["value"] = merged_json_str

                lopper.log._debug(f"merged value: {self.value}")

            except Exception as e:
                lopper.log._warning( f"merge: could not load JSON {e}")
        else:
            lopper.log._debug( f"property merge: non json -> non json (clobber {clobber})" )

            # If the existing property is an empty/flag DT property (ptype EMPTY) and
            # the incoming value is from YAML bool_as_int encoding, handle DT boolean
            # semantics: true ([1]) preserves the flag, false ([0]) removes it.
            # If the incoming value is real data (multi-element or non-boolean), adopt
            # it and update ptype so the property is no longer treated as a flag.
            if self.ptype == LopperFmt.EMPTY:
                v2 = other_prop.value
                is_bool_true = v2 in ([1], [True], 1, True) or (isinstance(v2, list) and len(v2) == 1 and v2[0] in (1, True))
                is_bool_false = v2 in ([0], [False], 0, False) or (isinstance(v2, list) and len(v2) == 1 and v2[0] in (0, False))
                if is_bool_true:
                    lopper.log._debug( f"property merge: preserving EMPTY property, incoming is boolean true" )
                    return
                if is_bool_false:
                    lopper.log._debug( f"property merge: removing EMPTY property, incoming is boolean false" )
                    if self.node and self.name in self.node.__props__:
                        self.__pstate__ = "deleted"
                        self.node.__props_pending_delete__[self.name] = self
                        del self.node.__props__[self.name]
                    return
                # Incoming is real data (not a boolean encoding) — adopt it and
                # update ptype so the property is no longer treated as a flag.
                self.ptype = other_prop.ptype
                self.__dict__["value"] = v2 if isinstance(v2, list) else [v2]
                lopper.log._debug( f"property merge: EMPTY property replaced with real data from incoming" )
                return

            # Non-JSON case handling
            value1 = self.value
            value2 = other_prop.value

            if isinstance(value1, list) and isinstance(value2, list):
                if len(value1) == 1 and len(value2) == 1:
                    if clobber:
                        result = value2[0]
                    else:
                        result = [value1[0], value2[0]]
                else:
                    result = value1 + value2
            elif isinstance(value1, list):
                if len(value1) == 1:
                    if clobber:
                        result = [value2]
                    else:
                        result = [value1[0], value2]
                else:
                    result = [value2] if clobber else value1 + [value2]
            elif isinstance(value2, list):
                if len(value2) == 1:
                    if clobber:
                        result = value2[0]
                    else:
                        result = [value1, value2[0]]
                else:
                    result = [value1] + value2
            else:
                if clobber:
                    result = value2
                else:
                    result = [value1, value2]

            # Assume `self.value` can store result directly for non-JSON data
            self.__dict__["value"] = result

            lopper.log._debug(f"merged value:: {self.value}")


    def compare( self, other_prop ):
        """Compare one property to another

        Due to the complexity of property representations, this compare is
        not a strict 1:1 value equality. It looks through various elements
        of the source and comparision properties to decide if they have
        common components.

        The following metrics are used, where "single" means a property with
        a single value (string or number) and "list" is a property with
        multiple strings or integer properties.

          comparison types:
               single -> list:   single must be somewhere in the list
                                    - for strings, single may be a regex
               single -> single: single must be in or equal the other
                                    - for strings, single may be a regex
               list -> single:   any value in list must match single
                                    - for strings, list elements can be regexs
               list -> list:     all individual elements must match
                                    - NO regexs allowed

        Args:
           other_prop (LopperProp): comparison target
           value: attribute value

        Returns:
           boolean: True there is a match, false otherwise
        """
        if self.__dbg__ > 1:
            lopper.log._debug( f"property compare ({self}) vs ({other_prop})" )

        ret_val = False
        invert_check  = ""
        if len(self.value) == 1:
            # single comparison value
            lop_compare_value = self.value[0]

            if len( other_prop.value ) == 1:
                # check if this is actually a phandle property
                # TODO: this may need to be converted to the newer phandle_map(), but
                #       we aren't checking ALL phandles currently, so this is good
                #       enough
                idx, pfields = self.phandle_params()
                # idx2, pfields2 = other_prop.phandle_params()
                if pfields > 0:
                    if self.ptype == LopperFmt.STRING:
                        # check for "&" to designate that it is a phandle, if it isn't
                        # there, throw an error. If it is there, remove it, since we
                        # don't use it for the lookup.
                        if re.search( r'&', lop_compare_value ):
                            lop_compare_value = re.sub( r'&', '', lop_compare_value )

                            # this is a phandle, but is currently a string, we need to
                            # resolve the value.
                            nodes = other_prop.node.tree.nodes( lop_compare_value )
                            if not nodes:
                                nodes = other_prop.node.tree.lnodes( lop_compare_value )

                            if nodes:
                                phandle = nodes[0].phandle
                            else:
                                phandle = 0

                            # update our value so the rest of the code can stay the same
                            self.ptype = LopperFmt.UINT32
                            self.value[0] = phandle
                        else:
                            pass
                            #print( "[ERROR]: phandle is being compared, and target node does not start with & (%s)" % lop_compare_value )
                            #sys.exit(1)

                # single -> single: single must be in or equal the other
                lop_compare_value = self.value[0]
                tgt_node_compare_value = other_prop.value[0]

                if other_prop.ptype == LopperFmt.STRING or \
                             self.ptype == LopperFmt.STRING: # type(lop_compare_value) == str:
                    constructed_condition = f"{invert_check} re.search(r\"{lop_compare_value}\",'{tgt_node_compare_value}')"
                elif other_prop.ptype == LopperFmt.UINT32: # type(lop_compare_value) == int:
                    constructed_condition = f"{invert_check} {lop_compare_value} == {tgt_node_compare_value}"
                else:
                    lopper.log._warning( f"comparison property [{other_prop.name}] {other_prop.node.abs_path}"
                                         f" has an invalid type: {other_prop.ptype}, skipping test" )
                    return False

                if self.__dbg__ > 2:
                    lopper.log._warning( f"    single:single. Condition: {constructed_condition}" )

                constructed_check = eval(constructed_condition)
                if constructed_check:
                    ret_val = True
                else:
                    ret_val = False
            else:
                #  single -> list:  single must be somewhere in the list
                #                     - for strings, single may be a regex
                lop_compare_value = self.value[0]
                ret_val = False
                for tgt_node_compare_value in other_prop.value:
                    # if we have found a match, we are done and can stop comparing
                    if ret_val:
                        continue

                    # otherwise, run the compare
                    if self.ptype == LopperFmt.STRING: # type(lop_compare_value) == str:
                        constructed_condition = f"{invert_check} re.search(r\"{lop_compare_value}\",\"{tgt_node_compare_value}\")"

                    elif self.ptype == LopperFmt.UINT32: # type(lop_compare_value) == int:
                        constructed_condition = f"{invert_check} {lop_compare_value} == {tgt_node_compare_value}"

                    if self.__dbg__ > 2:
                        lopper.log._debug( f"    single:list. Condition: {constructed_condition}" )

                    constructed_check = eval(constructed_condition)
                    if constructed_check:
                        ret_val = True
                    else:
                        ret_val = False
        else:
            # list comparison value
            if len( other_prop.value ) == 1:
                # list -> single:  any value in list must match single
                #                     - for strings, list elements can be regexs

                tgt_node_compare_value = other_prop.value[0]
                for lop_compare_value in self.value:
                    # if we have found a match, we are done and can stop comparing
                    if ret_val:
                        continue

                    # otherwise, run the compare
                    if self.ptype == LopperFmt.STRING: # type(lop_compare_value) == str:
                        constructed_condition = f"{invert_check} re.search(r\"{lop_compare_value}\",\"{tgt_node_compare_value}\")"

                    elif self.ptype == LopperFmt.UINT32: # type(lop_compare_value) == int:
                        constructed_condition = f"{invert_check} {lop_compare_value} == {tgt_node_compare_value}"

                    if self.__dbg__ > 2:
                        lopper.log._debug( f"    list:single. Condition: {constructed_condition}" )

                    constructed_check = eval(constructed_condition)
                    if constructed_check:
                        ret_val = True
                    else:
                        ret_val = False
            else:
                lop_compare_value = self.value
                tgt_node_compare_value = other_prop.value

                # list -> list
                # regex are not supported (since we'd have to index iterate and run
                # different compares. So instead, we just compare the lists directly
                if self.__dbg__ > 2:
                    lopper.log._debug( f"    list:list. Condition: {lop_compare_value} == {tgt_node_compare_value}" )

                if lop_compare_value == tgt_node_compare_value:
                    ret_val = True
                else:
                    ret_val = False

        if self.__dbg__ > 2:
            lopper.log._debug( f"        prop compare: {ret_val}" )

        return ret_val

    def phandle_map( self, tag_invalid = True, context_trees=None ):
        """Determines the phandle elements/params of a property

        Takes a property name and returns a list of lists, where phandles are
        indicated by the dereferenced node, and non phandle fields are "0"

        Args:
            tag_invalid (bool): default True. Whether or not invalid phandles should be indicated with "invald"
            context_trees (list, optional): Additional trees to search for phandle resolution.
                                            Useful for cross-tree resolution (e.g., overlay referencing base).

        Returns:
            A list / map of values. Where 0 in the list means no phandle, and
            a LopperNode in the list means phandle. If there are no phandles, an empty list
            is returned.
        """

        debug = False

        ## Note: you cannot print a node from within this routine, or
        ##       an infinite loop will result (printing nodes calls
        ##       resolve, which calls this function ...

        phandle_map = []
        phandle_sub_list = []
        phandle_props = Lopper.phandle_possible_properties()

        _debug( f"phandle map: {self.name} {phandle_props}")

        field_offset_pattern = r'([+-]?)(\d+):(.*)'
        field_offset_regex = re.compile(field_offset_pattern)

        if not self.name in phandle_props.keys():
            return phandle_map

        # if this is a json type, we can't possibly find anything useful
        # by iterating, so just return the empty map
        if self.pclass == "json":
            return phandle_map

        # similarly, if phandle resolution has been explictly disabled,
        # there's no need to go any further
        if self.phandle_resolution == False:
            return phandle_map

        # this is too verbose, kept for reference
        # debug = self.__dbg__
        dname = self.name

        try:
            exclusions = phandle_props["__phandle_exclude__"]
            for p in exclusions:
                if re.search( p, self.node.abs_path):
                    lopper.log._debug( f"phandle replacement exclusion found: {self.node.abs_path} skipping" )
                    return []
        except Exception as e:
            exclusions = []

        if self.node:
            try:
                # we will eventually replace this entire check with the exclusion
                # list above. But for now, we want to have the double check on lops
                compat = self.node["compatible"]
                is_lop = False
                for c in compat.value:
                    if re.search( r"system-device-tree-v1,lop", c ):
                        is_lop = True

                # lops can't resolve, so just return early
                if is_lop:
                    return []
            except:
                pass

        # We are iterating two things:
        #   - the values of the property
        #   - the fields of the property description

        # In the fields of the property, we are looking for values that
        # might be phandles. We then look them up, and store them in
        # a return list that has nodes and 0s.

        # For the property description, we walk it field by field, looking
        # up values to figure out where the phandles might be, and the
        # size of each sublist in the return (these are records in the
        # property)

        property_description = phandle_props[self.name]

        # index 0 is always the description, other elements are flags, etc.
        # A property whose layout depends on the node carrying it (rather than
        # on its name alone) can supply alternative descriptions; the node
        # picks which one applies.
        property_fields = lopper_base.phandle_description(
                              property_description, self.node ).split()

        group_size = 0
        group_sizes = []
        property_global_index = 0
        phandle_index_list = []

        # We do one pass through the property field description. During
        # this pass, we dereference nodes (if required) and count fields.
        #
        # Note: this means that if a property has variable sized records,
        #       we could have issues. That hasn't been seen yet, but if
        #       it does happen, we need to walk ALL the values in the
        #       property to calculate the length of each record individually
        #       (and then have to change the chunking up of output throughout
        #       lopper).
        try:
            pval = self.value[property_global_index]
            property_iteration_flag = True
        except:
            property_iteration_flag = False

        while property_iteration_flag:
            for phandle_desc in property_fields:
                if re.search( r'^#.*', phandle_desc ):
                    try:
                        _debug( f" phandle_map: iteration_flag {property_iteration_flag} index: {property_global_index}" )
                        _debug( f" phandle map: prop: {self.name} descriptor: {phandle_desc}")
                        _debug( f" phandle map: value of lookup: {self.node.__props__[phandle_desc]}")
                        _debug( f" phandle map: current node: {self.node.abs_path}")

                        field_val = self.node.__props__[phandle_desc].value[0]
                    except Exception as e:
                        if self.node and self.node.tree and self.node.tree.strict:
                            # lopper.log._warning( f"({self.node.abs_path}) deref exception: {e}" )
                            return phandle_map

                        field_val = 1

                    group_size = group_size + field_val
                    property_global_index = property_global_index + field_val

                elif re.search( r'^\^.*', phandle_desc ):
                    try:
                        parent_node = None
                        if self.node:
                            parent_node = self.node.parent

                        derefs = phandle_desc.split(':')
                        if len(derefs) == 2:
                            # if parent_node is none, the exception will fire
                            field_val = parent_node.__props__[derefs[1]].value[0]
                        else:
                            field_val = 1
                    except Exception as e:
                        if self.node and self.node.tree and self.node.tree.strict:
                            # lopper.log._warning( f"({self.node.abs_path}) deref exception: {e}" )
                            return phandle_map

                        field_val = 1

                    group_size = group_size + field_val
                    property_global_index = property_global_index + field_val

                elif re.search( r'^phandle', phandle_desc ):
                    derefs = phandle_desc.split(':')
                    phandle_index_list.append( property_global_index )

                    try:
                        val = self.value[property_global_index]
                    except Exception as e:
                        # if the property isn't assigned to a node, don't warn/debug
                        # just continue
                        if not self.node:
                            continue

                        lopper.log._debug( f"index out of bounds for {self.name}"
                                           f"index: {property_global_index}, len: {len(self.value)}" )

                        if property_global_index >= len(self.value):
                            property_iteration_flag = False
                            break

                        continue

                    # We've been instructed to look up a property in the phandle.
                    # that tells us how many elements to jump before we look for
                    # the next phandle.

                    if len(derefs) >= 2:
                        # step 1) lookup the node
                        if self.node and self.node.tree:
                            node_deref = self.node.tree.deref( val, context_trees=context_trees )
                        else:
                            # if we aren't in a tree, we really can't continue since
                            # whatever we do will be wrong, just return an empty
                            # map
                            return []

                        try:
                            # step 2) look for the property in the
                            #         dereferenced node. If the node
                            #         wasn't found, we'll trigger an
                            #         exception, and just set a
                            #         default value of 1.
                            cell_count = node_deref[derefs[1]].value[0]

                        except Exception as e:
                            if self.node and self.node.tree and self.node.tree.strict:
                                ## this is commented out, as it seems
                                ## to be stopping invalid phandles
                                ## from being removed in strict
                                ## mode. i.e. we need to complete the
                                ## full loop for the removal to work,
                                ## but of course, assuming cell_count
                                ## as one, could break the
                                ## partitioning and grouping of the
                                ## output anyway.
                                # return phandle_map
                                pass
                            cell_count = 1

                        # step 3)
                        # if the length is 3, that means there was an expression added
                        # to the definition to adjust the value we found. We pull it out
                        # and evaluate it to get the answer.
                        if len(derefs) == 3:
                            expression = str(cell_count) + derefs[2]
                            expression = eval( expression )
                            cell_count = expression

                        # the +1 is for the phandle itself.
                        group_size = group_size + 1 + cell_count
                        property_global_index = property_global_index + 1 + cell_count
                    else:
                        # just add the phandle to the field count
                        group_size = group_size + 1
                        property_global_index = property_global_index + 1

                elif m := re.match( field_offset_regex, phandle_desc ):
                    # This is a "lookback" to a phandle that is at another field
                    # of the property (versus the current one).
                    offset = m.group(1)
                    field_pos = m.group(2)
                    target_prop = m.group(3)

                    # positive or negative offset into the phandle_sub_list (we currently
                    # onl2y handle lookbacks)
                    if offset != "-":
                        lopper.log._warning( f"only negative offset lookbacks are currently supported: {phandle_desc}" )
                        lookback = field_pos
                    else:
                        lookback = eval(offset+field_pos)

                    node_deref = phandle_sub_list[lookback]
                    if node_deref != 0:
                        # get the property ..
                        try:
                            # look for the property in the deferenced node. If the
                            # node wasn't found, we'll trigger an exception, and just
                            # set a default value of 1.
                            cell_count = node_deref[target_prop].value[0]
                        except:
                            cell_count = 1
                    else:
                        cell_count = 1

                    # this is the next index to check for a phandle
                    property_global_index = property_global_index + 1 + cell_count
                else:
                    # non-lookup field, value is one!
                    group_size = group_size + 1
                    property_global_index = property_global_index + 1


            group_sizes.append(group_size)
            try:
                # if we roll over the end, catch the exception and exit
                pval = self.value[property_global_index]
                group_size = 0
            except:
                property_iteration_flag = False

        # if we don't have a group size, we have nothing to chunk up and
        # the property was likely empty. return the empty map.
        if not group_size:
            return phandle_map

        if not group_sizes:
            return phandle_map

        if debug:
            lopper.log._warning( f"  {self.name} ({self.node.abs_path}):" )
            lopper.log._warning( f"    ... property value: {self.value}" )
            lopper.log._warning( f'    ... as hex: {["0x" + hex(num)[2:].zfill(2) for num in self.value]}' )
            lopper.log._warning( f"    ... {group_sizes}" )

        # We now know the group size. We chunk up the property into
        # these groups and pick out the phandles.
        # property_value_chunks  = chunks(self.value,group_size)
        try:
            property_value_chunks = chunks_variable(self.value,group_sizes)
            # this double call is on purpose. the iterator will throw a
            # value exception if there's an issue with the chunk sizes and
            # the length of the list. We can't it and handle it gracefully
            # here, versus in the bigger processing block below.
            # We then have to reset our list for the actual iteration and
            # processing.
            for property_val_group in property_value_chunks:
                pass
            property_value_chunks = chunks_variable(self.value,group_sizes)
        except Exception as e:
            if self.node:
                # note: this can't always be a warning, since sometimes we
                #       read two inputs and before merging the cells, not
                #       all lookups are valid, so we'll get an invalid group
                #       size. We need some sort of "final resolution" flag
                #       so we can warn.
                lopper.log._debug( f"Could not fully process the cells of: "
                                   f"{self.name} ({self.node.abs_path})" )
                lopper.log._debug( f"  {e}" )

            try:
                # just do a fixed record size chunking to continue processing
                property_value_chunks = chunks(self.value,group_size)
            except Exception as e:
                property_value_chunks = chunks(self.value,1)

        property_chunk_idx = 0
        property_sub_list = []
        for property_val_group in property_value_chunks:
            for p in property_val_group:
                if property_chunk_idx in phandle_index_list:
                    if self.node and self.node.tree:
                        node_deref = self.node.tree.deref( p, context_trees=context_trees )
                        # This second check is currently disabled as it impacts runtime
                        # significantly. If the pattern learning isn't sufficient, this
                        # can be re-enabled
                        if not node_deref and False:
                            try:
                                # this is the "learned" set of descriptions
                                second_opinion = lopper_base.get_phandle_value( self.node.tree.phandle_static_map,
                                                                                self.node.abs_path, self.name,
                                                                                property_chunk_idx )
                                if second_opinion:
                                    node_deref = second_opinion
                            except Exception as e:
                                pass
                    else:
                        # can we use "None" to represent something that IS
                        # a phandle, but that we couldn't look up. That matches
                        # what deref() returns .. hmm.
                        node_deref = None
                else:
                    node_deref = 0

                phandle_sub_list.append( node_deref )

                property_chunk_idx += 1

            phandle_map.append( phandle_sub_list )
            phandle_sub_list = []

        # Not currently used, but kept for reference. returning "#invalid"
        # here breaks callers that are looking for zeros. It is up to the
        # caller to indicate invalid phandles in any further processing
        if tag_invalid:
            # Replace "None" with "#invalid"
            for i in range(len(phandle_map)):
                for j in range(len(phandle_map[i])):
                    if phandle_map[i][j] == None:
                        phandle_map[i][j] = "#invalid"

        return phandle_map

    def phandle_params( self ):
        """Determines the phandle elements/params of a property

        Takes a property name and returns where to find a phandle in
        that property.

        Both the index of the phandle, and the number of fields in
        the property are returned.

        Args:
            None

        Returns:
            The the phandle index and number of fields, if the node can't
            be found 0, 0 are returned.
        """

        phandle_map = self.phandle_map()
        phandle_flat = [x for xs in phandle_map for x in xs]
        phandle_idx = 0
        phandle_field_count = 0
        field_index = 0
        if phandle_map:
            # looking for the first non-zero entry in the map, and we
            # return that as the index, and the number of entries in the
            # record as the number of fields (note: this is not completely
            # accurate, as variable sized lists of phandles are possible)
            for rnum,record in enumerate(phandle_map):
                for rindex,r in enumerate(record):
                    field_index += 1
                    if r:
                        phandle_idx = field_index
                        phandle_field_count = len(record)

                        return phandle_idx, phandle_field_count

        return phandle_idx, phandle_field_count

    def sync( self, fdt ):
        """sync the property to a backing FDT

        Writes the property value to the backing flattended device tree. After
        write, the state is set to  "syncd" and the modified flat is cleared.

        Args:
           fdt (FDT): flattened device tree to sync to

        Returns:
           boolean: True if the property was sync'd, otherwise False
        """
        # we could do a read-and-set-if-different

        lopper.log._debug( f"property sync: node: {[self.node]} [{self.node.number}], name: {self.name} value: {self.value}" )

        # TODO (possibly). This should just return the value as a dictionary entry,
        #                  which is actually sync'd by some controller caller OR
        #                  It really does sync by calling lopper with an exported
        #                  dictionary entry.
        #
        # For now, it is here for compatibility with older assists, and simply updates
        # the state of the property.
        #

        self.__modified__ = False
        self.__pstate__ = "syncd"

        return True

    def resolve_phandles( self, tag_invalid = False, ctx_record = False ):
        """Resolve the targets of any phandles in a property

        Args:
            tag_invalid (bool,optional): if an exception or error occurs use
                                         #invalid as the phandle return
            ctx_record (bool,optional): return context fields when resolving
                                        phandles.

        Returns:
            A list of all resolved phandle node numbers, [] if no phandles are present
        """
        phandle_targets = []
        phandle_map = self.phandle_map()
        phandle_flat = [x for xs in phandle_map for x in xs]

        if not phandle_map:
            return phandle_targets

        # we need the values in hex. This could be a utility routine in the
        # future .. convert to hex.
        prop_val = []
        for f in self.value:
            if f is None:
                prop_val.append( "0x0" )
            elif type(f) == str:
                prop_val.append( f )
            else:
                prop_val.append( hex(f) )

        if not prop_val:
            return phandle_targets

        ctx_fields = []

        element_map_idx = 0
        element_count = 1
        element_total = len(prop_val)

        record_list = []
        for i in prop_val:
            base = 10
            if re.search( r"0x", i ):
                base = 16
            try:
                i_as_int = int(i,base)
                i = i_as_int
            except:
                pass

            phandle_check = phandle_flat[element_map_idx]
            record_list.append( i )
            if phandle_check:
                ctx_fields.append( record_list )
                record_list = []

            element_map_idx = element_map_idx + 1
            if phandle_check:
                node_deref = None
                if self.node:
                    node_deref = self.node.tree.deref( i )
                if node_deref:
                    phandle_targets.append( node_deref )
                else:
                    if tag_invalid:
                        phandle_targets.append( "#invalid" )

            element_count = element_count + 1

        if ctx_record:
            return phandle_targets, ctx_fields
        else:
            return phandle_targets

    def print( self, output ):
        """print a property

        Print the resolved value of a property to the passed output
        stream.

        The property will be indented to match the depth of a node
        in a tree.

        Args:
           output (output stream).

        Returns:
           Nothing

        """
        if not self.node:
            return

        try:
            if self.node.tree._type == "dts":
                depth = self.node.depth
            elif self.node.tree._type == "dts_overlay":
                depth = self.node.depth - 1
            else:
                depth = self.node.depth
        except:
            depth = self.node.depth

        if depth < 0:
            depth = 0

        if self.node.indent_char == ' ':
            indent = (depth * 8) + 8
        else:
            indent = (depth) + 1

        outstring = self.string_val
        only_align_comments = False

        if self.pclass == "preamble":
            # start tree peeked at this, so we do nothing
            outstring = ""
        else:
            # p.pclass == "comment"
            # we have to substitute \n for better indentation, since comments
            # are multiline

            do_indent = True
            if only_align_comments:
                if self.pclass != "comment":
                    do_indent = False

            if do_indent:
                dstring = ""
                dstring = dstring.rjust(len(dstring) + indent + 1, self.node.indent_char)
                outstring = re.sub( r'\n\s*', '\n' + dstring, outstring, count=0, flags=re.MULTILINE | re.DOTALL)

        if outstring:
            print(outstring.rjust(len(outstring)+indent, self.node.indent_char), file=output, flush=True)

    def property_type_guess( self, force = False ):
        """'guess' the type of a property

        For properties that aren't created from a fdt, we can either
        explicitly set the type (if we know it), or we can run this routine
        to look at the values and give us the best guess.

        This routine does NOT update the property type, that is the
        responsibility of the caller.

        Args:
           force: if the property already has a type, ignore it and guess anyway

        Returns:
           type of the propery (LopperFmt)

        """
        # this is used for properties that we aren't sure of the value during
        # the creation process.
        if not force:
            if self.ptype:
                return self.ptype

        # force was passed, or we didn't have a ptype already assigned
        ptype = None

        # one good way to know the type, is to check if we've defined this
        # as a phandle containing property, then it must be a UINT32
        phandle_tgts = self.resolve_phandles()
        if phandle_tgts:
            ptype = LopperFmt.UINT32

        # we still don't know! Another easy thing to check is, if the binary
        # flag it set, this is UINT8.
        if not ptype:
            if self.binary:
                ptype = LopperFmt.UINT8

        # still nothing. let's poke at the value itself
        if not ptype:
            python_type = type(self.value)
            if python_type == list:
                # we need to look a the elements
                list_ptype = None
                mixed_types = False
                for p in self.value:
                    if mixed_types:
                        continue

                    if type(p) == str:
                        # search of 0x in the string, since it is likely
                        # a number hiding as a string.
                        base = 10
                        if re.search( r"0x", p ):
                            base = 16
                        try:
                            i = int(p, base)
                            list_element_ptype = LopperFmt.UINT32
                        except:
                            list_element_ptype = LopperFmt.STRING
                    else:
                        list_element_ptype = LopperFmt.UINT32

                    if list_ptype:
                        if list_element_ptype != list_ptype:
                            mixed_types = True
                        # if mixed, it is a string formatted list
                        list_ptype = LopperFmt.STRING
                    else:
                        list_ptype = list_element_ptype

                ptype = list_ptype

            elif python_type == int:
                ptype = LopperFmt.UINT32
            elif python_type == str:
                ptype = LopperFmt.STRING
                # search of 0x in the string, since it is likely
                # a number hiding as a string.
                base = 10
                if re.search( r"0x", self.value ):
                    base = 16
                try:
                    i = int(self.value, base)
                    ptype = LopperFmt.UINT32
                except:
                    pass

        return ptype

    def resolve( self, strict = None, sync_companions = True ):
        """resolve (calculate) property details

        Some attributes of a property are not known at initialization
        time, or may change due to tree operations.

        This method calculates those values using information in the
        property and in the tree

        Fields resolved:
           - abs_path
           - type
           - string_val (with phandles resolved)
           - __pstate__

        Args:
           strict: (boolean, optional): indicate whether correctness
                                        should be stictly enforced

        Returns:
           Nothing
        """

        if strict:
            if self.node:
                if self.node.tree:
                    if self.node.tree.strict == False:
                        lopper.log._debug( "Possible strict/permissive inconsistency")
        else:
            # If strict wasn't explicitly passed, default to false
            # and enable it if the tree is in strict mode
            strict = False
            if self.node:
                if self.node.tree:
                    strict = self.node.tree.strict

        outstring = f"{self.name} = {self.value};"

        prop_val = self.value

        if self.node:
            self.abs_path = self.node.abs_path + "/" + self.name
        else:
            self.abs_path = self.name

        if re.search( r"lopper-comment.*", self.name ):
            prop_type = "comment"
        elif re.search( r"lopper-preamble", self.name ):
            prop_type = "preamble"
        elif re.search( r"lopper-label.*", self.name ):
            prop_type = "label"
        else:
            # we could make this smarter, and use the Lopper Guessed type
            # if the class was json, only change the type if the value is
            # no longer a string .. since if it is still a string, is is
            # json encoded and should be left alone.
            if self.pclass == "json":
                prop_type = self.pclass
                if type(self.value) != str:
                    prop_type = type(prop_val)
            else:
                prop_type = type(prop_val)

        lopper.log._debug( f"strict: {strict} property [{prop_type}] resolve: {self.name} val: {self.value}" )

        self.pclass = prop_type

        is_bits = False
        resolver_type = None
        resolver = lopper.schema.get_schema_manager().resolver
        if resolver:
            resolver_type = resolver.get_property_type(self.name)
            if resolver.is_bits_format(self.name):
                is_bits = True

        if self.phandle_resolution:
            phandle_map = self.phandle_map()
        else:
            phandle_map = []

        if prop_type == "comment":
            outstring = ""
            for s in prop_val:
                if isinstance(s, int):
                    outstring += chr(s)
                elif isinstance(s, (bytes, bytearray)):
                    outstring += s.decode("utf-8", errors="replace")
                else:
                    outstring += s

        elif prop_type == "label":
            outstring = ""

        elif prop_type == "preamble":
            outstring = "/*\n"

            # print everything but the last element, we'll print it with no newline
            for p in prop_val[:-1]:
                outstring += f"{p}\n"

            outstring +=  f"{prop_val[-1]}*/\n"

        elif prop_type == int:
            outstring = f"{self.name} = <{hex(prop_val)}>;"
        elif prop_type == "json":
            # if this is a json property type, we need to escape any nested double
            # quotes. Otherwise, dtc won't be able to compile the dts.
            outstring = "{0} = \"{1}\";".format( self.name, self.value.replace('"', '\\"') )
        elif prop_type == list:
            # if the length is one, and the only element is empty '', then
            # we just put out the name

            process_list = True
            if len(prop_val) == 0:
                # outstring = ""
                outstring = f"{self.name};"
                process_list = False
            elif len(prop_val) == 1 and prop_val[0] == '':
                # this is an empty string, property = ""; in the input
                # if we detect that, allow it to be processed as a
                # string below, for non-string types, just assign it
                # to the property name
                if not self.ptype == LopperFmt.STRING:
                    outstring = f"{self.name};"
                    process_list = False
            elif len(prop_val) == 1 and prop_val[0] == ' ':
                outstring = f"{self.name};"
                process_list = False

            if process_list:
                # otherwise, we need to iterate and output the elements
                # as a comma separated list, except for the last item which
                # ends with a ;
                outstring = ""
                outstring_list = f"{self.name} = "

                # if the attribute was detected as potentially having a
                # phandle, phandle_map will be non zero.
                if phandle_map:
                    # we should consider a test to see if the type is string AND
                    # we have a non-zero phandle index.
                    # test if the string can be converted to a number, if not,
                    # don't change the list type here.
                    list_of_nums = True
                else:
                    list_of_nums = False

                if type(prop_val[0]) == str:
                    # is it really a number, hiding as a string ?
                    base = 10
                    if re.search( r"0x", prop_val[0] ):
                        base = 16
                    try:
                        i = int(prop_val[0],base)
                        # non fdt properties were relying on this.
                        # we need to track down, and fix their typing, since
                        # the ptype changes below based on this.
                        # list_of_nums = True
                    except:
                        list_of_nums = False
                else:
                    list_of_nums = True

                # if list_of_nums:
                #     # we shouldn't be changing this here, it should be done on the
                #     # load and never touched again.
                #     self.ptype = LopperFmt.UINT32
                # else:
                #     # and we also shouldn't be changing this here.
                #     self.ptype = LopperFmt.STRING

                element_count = 1
                element_total = len(prop_val)
                outstring_record = ""

                formatted_records = []
                phandle_record = []
                if phandle_map:
                    # Get companion property for syncing when records are dropped
                    companion_val = None
                    companion_prop = None
                    if self.node:
                        companion_name = lopper.base.lopper_base.phandle_property_companion(self.name)
                        if companion_name and companion_name in self.node.__props__:
                            companion_prop = self.node.__props__[companion_name]
                            if isinstance(companion_prop.value, (list, tuple)):
                                companion_val = list(companion_prop.value)

                    pval_index = 0
                    kept_companion = []
                    # each entry in the phandle map list, is a "record" in the phandle
                    # list.
                    for rnum,record in enumerate(phandle_map):
                        # each entry is a list of value that is a phandle or not, so we
                        # walk this list
                        drop_sub_record = False
                        phandle_sub_record = []

                        if self.binary and not is_bits:
                            phandle_sub_record.append( "[" )
                        else:
                            # we have to open with a '<', if this is a list of numbers
                            phandle_sub_record.append( "<" )

                        # now we walk the fields in the individual record, they will be values
                        # or phandles
                        for rindex,r in enumerate(record):
                            if rindex == 0:
                                # first item, we don't want a leading space
                                pass
                            else:
                                phandle_sub_record.append( " " )

                            if r:
                                if type(r) == str and r == "#invalid":
                                    # drop the record, if strict
                                    if not strict:
                                        if type(prop_val[pval_index]) == str:
                                            phandle_tgt_name = prop_val[pval_index]
                                        else:
                                            phandle_tgt_name = "&invalid_phandle"
                                    else:
                                        if self.node.tree:
                                            self.node.tree.warn( [ "invalid_phandle" ],
                                                                 f"property: {self.name} ({self.node.abs_path})",
                                                                 self.node )
                                        # strict and an invalid phandle, jump to the next record
                                        # were we the last record ? That means we could have an incorrectly
                                        # continued list with ","
                                        if rnum == len(phandle_map) - 1:
                                            try:
                                                formatted_records[-1] = ";"
                                                #phandle_record[-1] = ";"
                                            except:
                                                pass

                                        drop_sub_record = True
                                        pval_index = pval_index + 1
                                        continue
                                else:
                                    if r.label:
                                        phandle_tgt_name = "&" + r.label
                                    else:
                                        # the node has no label, we should label it, so we can reference it.
                                        # phandle_tgt_name = Lopper.phandle_safe_name( phandle_resolution.name )
                                        r.label_set( Lopper.phandle_safe_name( r.name ) )
                                        phandle_tgt_name = "&" + r.label

                                phandle_sub_record.append( f"{phandle_tgt_name}" )

                            else:
                                # r is not set, so this was a "0" in the phandle map, which just
                                # means "not a phandle". So it is a value we have to encode for output
                                element = prop_val[pval_index]
                                if self.binary:
                                    phandle_sub_record.append( f"{element:02X}" )
                                else:
                                    try:
                                        if check_32_bit(element):
                                            hex_string = f'0x{element:x}'
                                        else:
                                            upper = element >> 32
                                            lower = element & 0x00000000FFFFFFFF
                                            hex_string = f'0x{upper:08x}' + f' 0x{lower:08x}'
                                    except Exception as e:
                                        hex_string = f'{element}'

                                    phandle_sub_record.append( hex_string )

                            pval_index = pval_index + 1

                        if not drop_sub_record:
                            if phandle_sub_record:
                                formatted_records.extend( phandle_sub_record )

                                if self.binary and not is_bits:
                                    formatted_records.append( "]" )
                                else:
                                    formatted_records.append( ">" )

                                # if we aren't the last item, we continue with a ,
                                if rnum != len(phandle_map) - 1:
                                    formatted_records.append( ",\n" )
                                else:
                                    formatted_records.append( ";" )

                            # Track kept companion entries
                            if companion_val is not None and rnum < len(companion_val):
                                kept_companion.append(companion_val[rnum])

                    # Update companion property with kept entries
                    # Only sync if sync_companions is True (default)
                    if companion_prop is not None and sync_companions:
                        companion_prop.value = kept_companion
                else:
                    # no phandles
                    if resolver_type:
                        if resolver_type == LopperFmt.UINT16:
                            formatted_records.append( '/bits/ 16 ' )

                        if resolver_type == LopperFmt.UINT8:
                            if is_bits:
                                formatted_records.append( '/bits/ 8 ' )

                        if resolver_type == LopperFmt.UINT64 and is_bits:
                            formatted_records.append( '/bits/ 64 ' )
                    else:
                        resolver_type = None

                    if list_of_nums:
                        if self.binary and not is_bits:
                            formatted_records.append( "[" )
                        else:
                            # we have to open with a '<', if this is a list of numbers
                            formatted_records.append( "<" )

                    # For /bits/ 64 format, combine pairs of 32-bit values into 64-bit
                    if resolver_type == LopperFmt.UINT64 and is_bits and list_of_nums:
                        # Combine consecutive pairs of 32-bit values into 64-bit values
                        combined_vals = []
                        for idx in range(0, len(prop_val), 2):
                            if idx + 1 < len(prop_val):
                                high = prop_val[idx]
                                low = prop_val[idx + 1]
                                combined_vals.append((high << 32) | low)
                            else:
                                # Odd number of values - keep last one as-is
                                combined_vals.append(prop_val[idx])
                        prop_val_to_iterate = combined_vals
                    else:
                        prop_val_to_iterate = prop_val


                    for n,i in enumerate(prop_val_to_iterate):
                        if n == 0:
                            # first item, we don't want a leading anything
                            pass
                        else:
                            if list_of_nums:
                                formatted_records.append( " " )
                            else:
                                formatted_records.append( ", " )
                            
                        if list_of_nums:
                            if self.binary:
                                if is_bits:
                                    formatted_records.append( f"0x{i:02X}" ) # Format as 2 hex digits
                                else:
                                    formatted_records.append( f"{i:02X}" )
                            else:
                                try:
                                    if resolver_type == LopperFmt.UINT16:
                                        hex_string = f'0x{i:04x}'  # Format as 4 hex digits
                                    elif resolver_type == LopperFmt.UINT8:
                                        hex_string = f'0x{i:02x}'  # Format as 2 hex digits
                                    else:
                                        if check_32_bit(i):
                                            hex_string = f'0x{i:x}'
                                        else:
                                            upper = i >> 32
                                            lower = i & 0x00000000FFFFFFFF
                                            hex_string = f'0x{upper:08x}' + f' 0x{lower:08x}'
                                except Exception as e:
                                    hex_string = f'{i}' 

                                formatted_records.append( hex_string )
                        else:
                            dtc_string = dtc_escape_string( i )
                            formatted_records.append( f"\"{dtc_string}\"" )

                    if list_of_nums:
                        if self.binary and not is_bits:
                            formatted_records.append( "];" )
                        else:
                            formatted_records.append( ">;" );
                    else:
                        formatted_records.append( ";" )

                if formatted_records:
                    for i,r in enumerate(formatted_records):
                        outstring_list += r
                else:
                    # all records were dropped, drop the property completely
                    outstring_list = ""

                outstring = outstring_list

        else:
            dtc_safe_prop_val = dtc_escape_string( prop_val )
            outstring = f"{self.name} = \"{dtc_safe_prop_val}\";"

        if not self.ptype:
            self.ptype = self.property_type_guess()

            lopper.log._debug( f"guessing type for: {self.name} [{self.ptype}]" )

        self.string_val = outstring
        self.__pstate__ = "resolved"



class LopperNode(object):
    """Class representing a device tree node

    This class implements:
       - a property iterator
       - dictionary access to properties
       - str(): string cast
       - equality check (==): for comparison
       - ref counting: set, get, clear
       - property add, modify, delete (via methods and '-', '+')
       - resolve(): to update/calculate properties against the tree
       - sync(): sync modified node elements (and properties)
       - deep node copy via LopperNode()
       - is_compatible(): check node type against compatible strings

     Attributes:
       - number: the node number in the backing structure
       - name: the node name in the backing structure (this is not the node path)
       - parent: a link to the parent LopperNode object
       - tree: the tree which contains this node
       - depth: the nodes depth in the backing structure (0 is root, 1 for first level children)
       - child_nodes: the list of child LopperNodes
       - phandle: the phandle in the backing FDT (optional)
       - type: list of compatible strings from the node's 'compatible' property.
               Populated during node resolution. Use is_compatible() for matching,
               or check directly: "arm,cortex-a72" in node.type
       - abs_path: the full/absolute path to this node in the backing FDT
       - _ref: the refcount for this node
       - __props__: ordered dictionary of LopperProp
       - __current_property__: place holder for property iterator
       - __dbg__: debug level for the node
       - __nstate__: the state of the node ("init", "resolved" )
       - __modified__: flag indicating if the node has been modified

    Example:
        # Check node compatibility (preferred method)
        if node.is_compatible("xlnx,axi-noc"):
            # Handle NOC memory node

        # Direct type access
        if "arm,cortex-a72" in node.type:
            # Handle Cortex-A72 CPU

        # Iterate over all compatible strings
        for compat in node.type:
            print(compat)

    """
    def __init__(self, number = -1, abspath="", tree = None, phandle = -1, name = "", debug=0 ):
        self.number = number
        self.name = name
        self.parent = None
        self.tree = tree
        self.depth = 0

        self.child_nodes = OrderedDict()

        self.phandle = phandle
        self.phandle_resolution = True

        self.label = ""

        # 'type' contains the node's compatible strings as a list.
        # This is populated during node resolution from the 'compatible'
        # property. Use this instead of accessing node['compatible'].value
        # directly. For compatibility checks, prefer the is_compatible()
        # method which supports substring and regex matching.
        #
        # Examples:
        #   node.type  ->  ["arm,cortex-a72", "arm,armv8"]
        #   "arm,cortex-a72" in node.type  ->  True
        #   node.is_compatible("cortex")  ->  True (substring match)
        self.type = []

        if abspath:
            self.abs_path = abspath
        else:
            if name:
                self.abs_path = f"/{name}"
            else:
                self.abs_path = ""

        self._ref = 0

        # currently this can be: "dts", "yaml" or "none"
        self._source = "dts"

        # ordered dict, since we want properties to come back out in
        # the order we put them in (when we iterate).
        self.__props__ = OrderedDict()
        self.__current_property__ = -1
        self.__props_pending_delete__ = OrderedDict()

        self.__dbg__ = debug

        # output/print information
        self.indent_char = ' '

        # states could be enumerated types
        self.__nstate__ = "init"
        self.__modified__ = False

    def __deepcopy__(self, memodict={}):
        """ Create a deep copy of a node

        Only certain parts of a node need to be copied, we also have to
        trigger deep copies of properties, since they have references
        to nodes.

        We leave most values as the defaults on the new node instance,
        since the copied node needs to be added to a tree, where they'll
        be filled in.
        """

        lopper.log._debug( f"node deepcopy start: {self.abs_path}" )

        new_instance = LopperNode()

        # if we blindly want everything, we'd do this update. But it
        # is easier to pick out the properties that we do want, versus
        # copying and undoing.
        #      new_instance.__dict__.update(self.__dict__)

        # we loop instead of the copy below, since we want to preserve the order
        #      new_instance.__props__ = copy.deepcopy( self.__props__, memodict )
        new_instance.__props__ = OrderedDict()
        for p in reversed(self.__props__):
            lopper.log._debug( f"    property deepcopy start: {p} {self.__props__[p].value}" )
            new_instance[p] = copy.deepcopy( self.__props__[p], memodict )
            new_instance[p].node = new_instance
            lopper.log._debug( f"    property deepcopy has returned: {new_instance.__props__[p]} {new_instance.__props__[p].value}" )

        new_instance.number = -1 # copy.deepcopy( self.number, memodict )
        new_instance.depth = copy.deepcopy( self.depth, memodict )
        new_instance.label = copy.deepcopy( self.label, memodict )
        new_instance.type = copy.deepcopy( self.type, memodict )

        # consider appending a ".copied" to the name if the path
        # manipulations to /copied/ below are not enough (when
        # added via a flag)
        new_instance.name = copy.deepcopy( self.name, memodict )

        # It is up to the caller to adjust the copied node's path
        # to avoid duplicates if added to a tree that contained
        # the original node. We could consider a flag to the node
        # copy that would do this automatically (i.e. prepend a
        # /copied to the path, but for now, we leave it to the caller.
        new_instance.abs_path = copy.deepcopy( self.abs_path, memodict )
        new_instance.indent_char = self.indent_char

        new_instance._source = self._source

        # this may cause duplicate phandles, be careful when assiging to
        # a tree ... but doing this means that there's a chance copied
        # phandle references will continue to work.
        new_instance.phandle = self.phandle

        new_instance.tree = None

        # Note: the parent is not copied, this can cause issues
        #       with deleting nodes, since you can't go up the tree
        #       to remove it from subnodes(). but it is updated in
        #       the copied children, to point at the new parent node

        new_instance.child_nodes = OrderedDict()
        for c in self.child_nodes.values():
            new_instance.child_nodes[c.abs_path] = copy.deepcopy( c, memodict )
            new_instance.child_nodes[c.abs_path].number = -1
            new_instance.child_nodes[c.abs_path].parent = new_instance

        lopper.log._debug( f"deep copy done: {[self]}" )

        return new_instance


    # supports NodeA( NodeB ) to copy state
    def __call__( self, othernode=None ):
        """Callable implementation for the node class

        When used, this creates a deep copy of the current node, versus
        a reference. This allows a node to be cloned and used in a secondary
        tree, free from changes to the original node.

        Two modes are supported:
           A) <LopperNode Object>()
           B) <LopperNode Object>( <other node> )

        When no other node is passed (mode A) a copy of the existing node is
        made, including properties with the state is set to "init", this node
        should then be resolved to fill in missing information.

        When mode B is used, the current node is updated using copies of the
        values from the other node. This is used on a newly created node, to
        initalize it with values from an existing node.

        Args:
           othernode (LopperNode,optional): node to use for initalization values

        Returns:
           The copied node, or self (if updating).
        """
        if othernode == None:
            nn = copy.deepcopy( self )
            for p in nn.__props__.values():
                p.__modified__ = True
                p.__pstate__ = "init"
                p.node = nn

            # invalidate a few things
            nn.__nstate__ = "init"
            nn.__modified__ = True

            return nn
        else:
            # we are updating ourself
            nn = copy.deepcopy( othernode )
            # copy everything
            self.__dict__.update(nn.__dict__)

            for p in self.__props__.values():
                p.__modified__ = True

            # invalidate a few things
            self.__nstate__ = "init"
            self.__modified__ = True

            return self

    def __setattr__(self, name, value):
        """magic method to check the setting of a LopperNode attribute

        If the attribute being set is the debug level (__dbg__), this wrapper
        chains the setting to any LopperProps of the node.

        If the attribute is any other, we set the value and tag the node as
        modified, so it can be sync'd later.

        Args:
           name: attribute name
           value: attribute value

        Returns:
           Nothing
        """
        if name == "__dbg__":
            self.__dict__[name] = value
            for p in self.__props__.values():
                p.__dbg__ = value
        else:
            if name == "phandle":
                # Delegate to phandle_set() which handles:
                # - tree __pnodes__ index updates
                # - phandle property sync
                # - old phandle cleanup
                #
                # Duplicate phandle detection is now done lazily at resolve()
                # time via lopper.audit.check_duplicate_phandles(), making
                # phandle_set() fast even with -W duplicate_phandle enabled.
                self.phandle_set(value)
            else:
                # we do it this way, otherwise the property "ref" breaks
                super().__setattr__(name, value)

            # This is left for reference. When this is added, the overhead
            # makes processing slower AND it seems to break some labels in
            # the tree. Leaveing this as a breadcrumb in case we get inconsistent
            # labels at any point and consider this as an option.
            # if name == "label":
            #    self.label_set( value )

            # we could restrict this to only some attributes in the future
            self.__dict__["__modified__"] = True



    def __getattribute__(self, name):
        """magic method around object attribute access

        This method first attempts to access the objects inherent attributes and
        returns the value if one exists matching the passed name.

        If one is not found, then the properties dictionary is checked, and that
        value returned.

        This allows access like:

            <LopperNode Object>.compatible

        To get the compatible LopperProperty value.

        In practice, this is only of limited use, since many property names are
        not valid python attribute names.

        Args:
           name: attribute name

        Returns:
           The attribute value, or AttributeError if it doesn't exist.
        """
        try:
            return object.__getattribute__(self, name)
        except:
            try:
                return self.__props__[name].value
            except:
                raise AttributeError(name)


    def __int__(self):
        """magic method for int type conversion of LopperNode

        If a LopperNode is converted to an int, we use the node number

        Args:
            None

        Returns:
           int: the node number
        """
        # when casting to an int, return our node number
        return self.number

    def __str__(self):
        """magic method for string type conversion of LopperNode

        If a LopperNode is converted to a string, we use the absolute (full) path

        Args:
            None

        Returns:
           string: the abs path
        """
        if self.__dbg__ > 1:
            # this will be a raw object print, useful for debug
            return super().__str__()
        else:
            return self.abs_path

    def items( self ):
        """method to support items() iteration

        If the pure Iterators aren't used (__iter__, etc), and instead a dictionary
        style items() is requested for the Node. We can just return the items() from
        __props__ to support that style of access.

        Args:
            None

        Returns:
           LopperNode object: self
        """
        return self.__props__.items()

    def __iter__(self):
        """magic method to support iteration

        For iterating the properties of a LopperNode, we are the iterator.
        This is required by the iterator protocol.

        Args:
            None

        Returns:
           LopperNode object: self
        """
        return self

    def __eq__(self,other):
        """magic method for node comparision

        Support LopperNode comparisons: nodea == nodeb

        If the node numbers of two nodes match, we consider them equal.

        Args:
            other: LopperNode

        Returns:
           LopperNode object: self
        """
        if not isinstance( other, LopperNode ):
            return False
        else:
            if self.abs_path == other.abs_path:
                return True

            return False

    def __hash__(self):
        """magic method for hasing a node

        Used when searching for a node in a list (among other things). We return
        the hash of a nodes absolute path as the identity value.

        Args:
            None

        Returns:
           Integer hash for the node

        """
        return hash((self.abs_path))

    def __next__(self):
        """magic method for iteration on a node

        This routine uses the __current_property__ attribute to move
        through the properties of a node.

        If there are no properties, or we have iterated all properties,
        StopIteration is raised (as is required by the iterator protocol).

        Args:
            None

        Returns:
           LopperProp object or StopIteration exception
        """
        if not self.__props__:
            raise StopIteration

        # Ther are other ways to do this .., since we are making a list and just
        # indexing it. The __props__ is an ordered dictionary, so we could just
        # iterate the values() of it as well, but for now, we keep the control
        # of the indexing.
        self.__current_property__ = self.__current_property__ + 1
        prop_list = list(self.__props__)

        if self.__current_property__ >= len( prop_list ):
            self.__current_property__ = -1
            raise StopIteration
        else:
            return self.__props__[prop_list[self.__current_property__]]

    def __getitem__(self, key):
        """magic method for accessing LopperNode properties like a dictionary

        Allow accessing of properties as a dictionary:

            <Lopper Node Object>[<property name>]

        This abstracts the storage of the properties and allows direct access
        by name. Either the string name of the property may be used, or a
        LopperProp object itself.

        The standard KeyError exception is raised if the property is not valid for
        a node.

        For an exception free way of checking for a property, see the propval()
        method.

        Args:
            key: string or LopperProp

        Returns:
           LopperProp object or KeyError exception
        """
        # let the KeyError exception from an invalid key bubble back to the
        # user.
        if type(key) == str:
            access_key = key
        elif isinstance( key, LopperProp ):
            access_key = key.name
        else:
            raise KeyError(key)

        try:
            return self.__props__[access_key]
        except:
            # is it a regex ?
            # we tweak the key a bit, to make sure the regex is bounded.
            m = self.props( "^" + key + "$" )
            if m:
                # we get the first match, if you want multiple matches
                # call the "nodes()" method
                return m[0]

        raise KeyError(key)

    def __setitem__(self, key, val):
        """magic method for setting LopperNode properties like a dictionary

        Allow setting of properties as a dictionary:

            <Lopper Node Object>[<property name>] = <LopperProperty Object>

               or

            <Lopper Node Object>[<property name>] = [list of property values]


        This abstracts the storage of the properties and allows direct access
        by name.

        If a LopperProp is passed as 'val', it is directly assigned. If a list
        of values is passed, a LopperProp object is created, the values assigned
        and then placed in the property dictionary.

        Args:
            key: string
            val: LopperProp or string

        Returns:
           Nothing
        """
        if isinstance(val, LopperProp ):
            # we can try to assign
            self.__props__[key] = val
            val._node = self
            val.node = self
        else:
            np = LopperProp( key, -1, self, val, self.__dbg__ )
            self.__props__[key] = np
            np._node = self
            self.__props__[key].resolve()

            # throw an exception, since this is not a valid
            # thing to assign.
            # raise TypeError( "LopperProp was not passed as value" )

    @property
    def ref(self):
        """Node reference count getter

        Args:
           None

        Returns:
           int: The node refcount
        """
        return self._ref

    @ref.setter
    def ref(self,ref):
        """Node reference count setter

        Args:
           ref (int): > 0: the refcount increment, 0 to clear the refcount

        Returns:
           int: The node refcount
        """
        if ref > 0:
            self._ref += ref
        else:
            self._ref = 0

    def path(self,relative_to=None,sanity_check=False):
        """dynamically calculate the path of a node

        Args:
           relative_to (String): return the path relative to the
                                 passed path (not currently implemented)
           sanity_check (Boolean): default Faklse. Perform path sanity
                                   checking on the node.

        Returns:
           String: The absolute path of the node
        """
        npath = "/" + self.name

        node = self
        while node.parent:
            node = node.parent
            if node.name:
                npath = "/" + node.name + npath

        if sanity_check:
            if self.tree:
                try:
                    scheck_node = self.tree[npath]
                except Exception as e:
                    raise e

        return npath

    def phandle_set(self,value):
        # Get old phandle, defaulting to 0 if not yet set (during __init__)
        old_phandle = self.__dict__.get('phandle', 0)

        # Update the tree's phandle index if we are assigned to a tree
        if self.tree and value > 0:
            # Remove old phandle from index if it existed and is different
            if old_phandle > 0 and old_phandle != value:
                try:
                    del self.tree.__pnodes__[old_phandle]
                except:
                    pass
                # WARNING: Changing a node's phandle from one non-zero value to another
                # can orphan references. Only warn if phandle_change warning is enabled.
                # Check warnings only if non-empty (fast path for common case)
                if self.tree.warnings:
                    if "phandle_change" in self.tree.warnings or "all" in self.tree.warnings:
                        msg = (f"phandle_set: changing phandle from {old_phandle} to {value} "
                               f"for node {self.abs_path} - this may orphan numeric references")
                        if self.tree.werror:
                            lopper.log._error(msg, also_exit=1)
                        else:
                            _warning(msg)
            # Add new phandle to index
            # Note: duplicate phandle detection is done lazily at resolve() time
            # via lopper.audit.check_duplicate_phandles() for better performance
            self.tree.__pnodes__[value] = self
            self.tree._phandle_seen( value )

        # Set the phandle attribute (after index updates to avoid recursion via __setattr__)
        self.__dict__['phandle'] = value

        # Sync phandle property if it exists (used in printing)
        # Use __dict__ access to avoid __getattribute__ recursion during __init__
        props = self.__dict__.get('__props__')
        if props:
            phandle_prop = props.get("phandle")
            if phandle_prop:
                phandle_prop.value = value

    def label_set(self,value):
        # someone is labelling a node, the tree's lnodes need to be
        # updated
        if self.tree:
            if value:
                # is there an existing labelled node ?
                label_val = None
                count = 1
                while not label_val:
                    try:
                        existing_label = self.tree.__lnodes__[value]
                        # label exists, we need to be unique
                        value = value + "_" + str(count)
                        count = count + 1
                    except:
                        label_val = value

                self.tree.__lnodes__[value] = self
                # this avoids an infinite loop if this is called from
                # the nodes magic __setattr__ function
                # self.__dict__['label'] = value
                # but we don't currently need it, as there's no special
                # label processing
                self.label = value
        else:
            # there's no associated tree, so the __lnodes__ update
            # will have too come when the node is added.
            self.label = value
            # self.__dict__['label'] = value


    def resolve_all_refs( self, property_mask=[], parents=True ):
        """Resolve and Return all references in a node

        Finds all the references starting from a given node. This includes:

           - The node itself
           - The parent nodes
           - Any phandle referenced nodes, and any nodes they reference, etc

        Args:
           property_mask (list of regex): Any properties to exclude from reference
                                          tracking, "*" to exclude all properties
           parents (bool): flag indicating if parent nodes should be returned as
                           references. Default is True.

        Returns:
           A list of referenced nodes, or [] if no references are found

        """
        property_mask_check = property_mask
        if type(property_mask) != list:
            property_mask_check = [ property_mask ]

        # find all references in the tree, starting from node_name
        reference_list = []

        # always add ourself!
        reference_list.append( self )

        if parents:
            # and our parents, but we don't chase all of their links, just their
            # node numbers
            node_parent = self.parent
            while node_parent != None:
                reference_list.append( node_parent )
                node_parent = node_parent.parent

        props_to_consider = []
        for p in self:
            skip = False
            for m in property_mask_check:
                if re.search( m, p.name ):
                    # we are masked
                    skip = True

            if not skip:
                # process the property
                phandle_nodes = p.resolve_phandles()
                for ph_node in phandle_nodes:
                    # don't call in for our own node, or we'll recurse forever
                    if ph_node.abs_path != self.abs_path:
                        refs = ph_node.resolve_all_refs( property_mask_check, parents )
                        if refs:
                            reference_list.append( refs )

        # flatten the list
        flat_list = []
        for sublist in reference_list:
            if type(sublist) == list:
                for i in sublist:
                    # drop duplicates while we are at it
                    if i not in flat_list:
                        flat_list.append(i)
            else:
                if sublist not in flat_list:
                    flat_list.append(sublist)

        return flat_list

    def node_refs( self, search_tree=None, context_trees=None ):
        """Find all properties in a tree that reference this node

        Scans all properties in the search tree (or this node's tree if not
        specified) and returns those that contain phandle references to this
        node. This is the reverse of resolve_all_refs() - instead of finding
        what this node references, it finds what references this node.

        Args:
            search_tree (LopperTree, optional): The tree to search for references.
                                                If None, uses this node's tree.
            context_trees (list, optional): Additional trees for phandle resolution.
                                            If None, defaults to [self.tree] to enable
                                            cross-tree reference detection (e.g., finding
                                            base tree properties that reference overlay nodes).
                                            Pass [] to disable cross-tree resolution.

        Returns:
            list of tuples: [(node, prop_name, companion_prop_name or None), ...]
                           where companion_prop_name is the associated -names
                           property if one exists (e.g., clock-names for clocks)
        """
        if search_tree is None:
            if self.tree is None:
                return []
            search_tree = self.tree

        if self.phandle is None or self.phandle <= 0:
            return []

        # Default context_trees to [self.tree] for cross-tree resolution
        if context_trees is None:
            context_trees = [self.tree] if self.tree else []

        referencing_props = []

        # Get the list of property names that can contain phandles
        phandle_props = lopper.base.lopper_base.phandle_possible_properties()

        for node in search_tree:
            # Don't include self-references
            if node.abs_path == self.abs_path:
                continue

            for prop in node:
                # Skip internal/structural properties
                if prop.name.startswith('lopper-') or prop.name == 'phandle':
                    continue

                # Only check properties that can contain phandles
                if prop.name not in phandle_props:
                    continue

                # Use phandle_map() with context_trees to resolve phandles
                # across trees. Non-zero entries are resolved nodes.
                try:
                    phandle_records = prop.phandle_map(context_trees=context_trees)
                    if not phandle_records:
                        continue

                    # Check if any cell resolved to self
                    found_ref = False
                    for record in phandle_records:
                        for cell in record:
                            if cell != 0 and cell != "#invalid" and cell is self:
                                found_ref = True
                                break
                        if found_ref:
                            break

                    if found_ref:
                        companion = lopper.base.lopper_base.phandle_property_companion(prop.name)
                        referencing_props.append((node, prop.name, companion))

                except Exception:
                    continue

        return referencing_props

    def property_find(self, prop_name, inherit=True):
        """Find a property, optionally walking up the parent chain.

        Device tree properties like interrupt-parent, #address-cells, and
        #size-cells are commonly inherited from parent nodes. This method
        finds such properties by walking up the tree.

        Args:
            prop_name: Property name to find
            inherit: If True, walk up parent chain to find the property.
                     If False, only check this node. Default is True.

        Returns:
            Tuple of (property, defining_node) where:
                - property is the LopperProp object, or None if not found
                - defining_node is the node where the property was found

        Example:
            >>> # Find interrupt-parent (may be inherited) and resolve it
            >>> prop, _ = node.property_find('interrupt-parent')
            >>> if prop:
            ...     intc = node.tree.deref(prop.value[0])
            ...     print(f"Interrupt controller: {intc.abs_path}")

            >>> # Check only this node (no inheritance)
            >>> prop, _ = node.property_find('status', inherit=False)
        """
        search = self
        while search:
            if prop_name in search.__props__:
                return search[prop_name], search
            if not inherit:
                break
            search = search.parent
        return None, None

    def children( self ):
        """Return the immediate children of this node

        Args:
           None

        Returns:
           A list of child LopperNodes

        """
        # we are just a wrapper around the generic subnodes method
        return self.subnodes(max_depth=1,children_only=True)

    def subnodes( self, depth=0, max_depth=None, children_only=False, name=None ):
        """Return all the subnodes of this node

        Gathers and returns all the reachable subnodes of the current node
        (this includes nodes of children, etc).

        Args:
           None

        Returns:
           A list of child LopperNodes

        """
        if children_only:
            all_kids = []
        else:
            all_kids = [ self ]

        if depth and max_depth == depth:
            return all_kids

        for child_node in self.child_nodes.values():
            all_kids = all_kids + child_node.subnodes( depth + 1, max_depth  )

        # are we looking for a specific name/regex of nodes ?
        if name:
            matching_nodes = [node for node in all_kids if re.search(name, node.name)]
            all_kids = matching_nodes

        return all_kids

    def is_child( self, potential_child_node ):
        """test if a node is a child

        Returns true if the passed node is a child of this node,
        false otherwise.

        Args:
            potential_child_node (LopperNode) : node to test as descendant

        Returns:
             bool: returns True if the node is a chile, false otherwise
        """
        possible_children = self.subnodes()
        if potential_child_node in possible_children:
            return True

        return False

    def print( self, output=None, strict=None, as_string=False ):
        """print a node

        Print a node to the passed output stream. If it isn't passed, then
        the containg tree's output is used. If the tree has no output, stdout
        is the final fallback.

        The node  will be indented to match the depth of a node
        in a tree.

        Args:
           output (optional, output stream).
           strict (optional, default None) : resolve properties when printing
           as_string (optional, default False) : return output as a string

        Returns:
           Nothing or string if "as_string" is set

        """

        if as_string:
            sys.stdout = mystdout = StringIO()
            output = sys.stdout
        else:
            if not output:
                try:
                    output = self.tree.output
                except:
                    output = sys.stdout

        try:
            if self.tree._type == "dts":
                depth = self.depth
            elif self.tree._type == "dts_overlay":
                depth = self.depth - 1
            else:
                depth = self.depth
        except:
            depth = self.depth

        if depth < 0:
            depth = 0

        if self.indent_char == ' ':
            indent = depth * 8
        else:
            indent = depth

        nodename = self.name

        # we test for None, not "if strict", since we don't want an
        # explicitly passed "False" to not take us into the check.
        resolve_props = False
        if strict != None:
            if self.tree and self.tree.strict != strict:
                resolve_props = True

        if self.abs_path in _LOPPER_INTERNAL_NODES:
            # lopper-internal bookkeeping node — never emit to output
            return

        if self.name.startswith( LOPPER_COMMENT_CONTAINER ):
            # The node exists only to give the comment somewhere legal to sit for
            # the compile. Emit what it carries, not the node itself.
            #
            # A property indents itself to its node's depth, and the comment
            # belongs where the container sits rather than inside it, so stand the
            # container one level out for the duration.
            container_depth = self.depth
            self.depth -= 1
            try:
                for p in self:
                    p.print( output )
            finally:
                self.depth = container_depth
            return

        if self.abs_path != "/":
            plabel = ""
            try:
                if n['lopper-label.*']:
                    plabel = n['lopper-label.*'].value[0]
            except:
                label_all_nodes = False
                if not self.label:
                    if label_all_nodes:
                        self.label_set( Lopper.phandle_safe_name( nodename ) )
                else:
                    pass

                plabel = self.label

            # this non-zero check is for root node, not phandle printing as below
            if self.phandle != 0:
                if plabel:
                    outstring = plabel + ": " + nodename + " {"
                else:
                    # this is creating duplicate labels if the node names collide
                    # which they may
                    # outstring = Lopper.phandle_safe_name( nodename ) + ": " + nodename + " {"
                    outstring = nodename + " {"
            else:
                if plabel:
                    outstring = plabel + ": " + nodename + " {"
                else:
                    outstring = nodename + " {"

            print( "", file=output, flush=True )
            print(outstring.rjust(len(outstring)+indent, self.indent_char), file=output, flush=True )
        else:
            # root node
            # peek ahead to handle the preamble
            for p in self:
                if p.pclass == "preamble":
                    print( f"{p}", file=output, flush=True )

            print( "/dts-v1/;", file=output, flush=True )

            tree_type = "dts"
            try:
                tree_type = self.tree._type
            except:
                pass
            if tree_type == "dts":
                if self.tree and self.tree.__memreserve__:
                    mem_res_addr = hex(self.tree.__memreserve__[0] )
                    mem_res_len = hex(self.tree.__memreserve__[1] )
                    print( f"/memreserve/ {mem_res_addr} {mem_res_len};\n", file=output, flush=True )

                print( "/ {", file=output, flush=True )
            elif tree_type == "dts_overlay":
                print( "/plugin/;", file=output, flush=True )

        # special handling for phandles. They are not always explicitly
        # properties (they are only that if created and assigned to the tree
        # somewhere in the pipeline. If they are in the node like that, they'll
        # be printed normally, so to avoid a duplicate, we test for the property
        #
        # if the phandle is valid (not 0 or -1) then we print it here. We must
        # do this, since otherwise any numeric references to phandles would
        # be broken on a roundtrip.
        if self.phandle != 0 and self.phandle != -1:
            try:
                phandle_explicit_prop = self["phandle"]
            except:
                outstring = f"phandle = <{hex(self.phandle)}>;"
                print(outstring.rjust(len(outstring)+(depth*8)+8, self.indent_char), file=output, flush=True )

        # now the properties
        for p in self:
            if resolve_props:
                p.resolve( strict )

            p.print( output )

        # child nodes
        for cn in self.child_nodes.values():
            cn.print( output )

        # end the node
        outstring = ""
        if self.abs_path == "/":
            # root nodes, on non-dts output (i.e. overlays do not have
            # a node opening bracket, so we don't need to close it here)
            tree_type = "dts"
            try:
                tree_type = self.tree._type
            except:
                pass

            if tree_type == "dts":
                outstring = "};"
        else:
            outstring = "};"

        print(outstring.rjust(len(outstring)+indent, self.indent_char), file=output , flush=True)

        if as_string:
            sys.stdout = sys.__stdout__
            return mystdout.getvalue()


    def phandle_or_create( self ):
        """Access (and generate) a phandle for this node

        Invoked the containing tree (if available), ad creates a unique phandle
        for a node. This is basic tracking and is used since
        fdt_find_max_phandle is not fully exposed, and removes a binding to
        libfdt.

        Args:
           None

        Returns:
           phandle number

        """
        if not self.tree:
            return 0

        if self.phandle > 0:
            return self.phandle

        new_ph = self.tree.phandle_gen()
        self.phandle = new_ph

        # Update the tree's phandle index so pnode() lookups work
        self.tree.__pnodes__[new_ph] = self
        self.tree._phandle_seen( new_ph )

        _debug( "phandle {self.phandle} created for node {self.abs_path}" )

        all_explicit_phandles = False

        # we typically do not want or need all phandles as properties
        # in a node. Just the phandle attribute is enough and that is
        # what should be checked. But this check allows this to be
        # changed in the futre if that decision is proven wrong.
        if all_explicit_phandles:
            newprop = LopperProp(name='phandle',value=new_ph)
            self + newprop

        return new_ph

    def export( self ):
        """Export node details as a dictionary

        Export the details of a node in a dictionary. The format of the dictionary
        is suitable for loading() into a LopperTree, or syncing() to a flattened
        device tree by lopper.fdt.

        Internal / FDT properties are prefixed/suffixed with __.

        As part of exporting a node, if paths are detected as changed (a moved
        node, a renamed node, etc), then the are adjusted in the tree and
        exported in the dictionary.

        Note: This is not recursive, so child nodes are not exported

        Args:
           None

        Returns:
           Ordered Dict Describing a node

        """
        # node export to a dictionary
        dct = OrderedDict()

        # is the node resolved ? if not, it may have been added since we read the
        # tree and created things.
        if self.__nstate__ != "resolved":
            lopper.log._warning( f"node export: unresolved node, not syncing" )
        else:
            dct['__fdt_number__'] = self.number
            dct['__fdt_name__'] = self.name
            dct['__fdt_phandle__'] = self.phandle

            last_chunk_of_path = os.path.basename( self.abs_path )
            if last_chunk_of_path != self.name:
                lopper.log._debug( f"node export: name change detected, adjusting path" )
                self.abs_path = os.path.dirname( self.abs_path ) + "/" + self.name

            if self.parent:
                parent_chunk_of_path = os.path.dirname( self.abs_path )
                if parent_chunk_of_path != self.parent.abs_path:
                    lopper.log._debug( f"node export: path component change detected, adjusting path" )
                    self.abs_path = self.parent.abs_path + "/" + self.name

            self.abs_path = self.abs_path.replace( "//", "/" )
            lopper.log._debug( f"node export: start: [{self.number}][{self.abs_path}]" )

            dct['__path__'] = self.abs_path
            dct['__nodesrc__'] = self._source

            # property export
            for p in self.__props__.values():
                dct[p.name] = p.value
                if p.binary:
                    dct[f'__{p.name}_type__'] = LopperFmt.UINT8
                else:
                    dct[f'__{p.name}_type__'] = p.ptype

                dct[f'__{p.name}_pclass__'] = p.pclass

                dct[f'__{p.name}_phandle_resolution__'] = p.phandle_resolution

                lopper.log._debug( f"       node export: [{p.ptype}] property: {p.name} value: {p.value} (state:{p.__pstate__})(type:{dct[f'__{p.name}_type__']})" )

            if self.label:
                # there can only be one label per-node. The node may already have
                # a label that was created during processing, or read from a dtb.
                # if so, we overwrite that one with any label updates that may have
                # happened during processing. Otherwise, we create a special lopper
                # label attribute
                keys_to_delete = []
                existing_label = ""
                label_name = "lopper-label-0"
                for lp in dct.keys():
                    if re.match( r'lopper-label.*', lp ):
                        if existing_label:
                            keys_to_delete.append( lp )
                        else:
                            existing_label = lp
                            label_name = lp


                for k in keys_to_delete:
                    del dct[k]

                dct[label_name] = [ self.label ]

            self.__modified__ = False

        return dct


    def sync( self, fdt = None ):
        """sync a LopperNode to a backing FDT

        This routine looks for changes to the LopperNode and writes them back
        to the passed FDT.

        For the node itself, this is primarily a write back of a changed name.

        As part of the sync process, the node's number in the backing FDT is
        checked and the stored number changed to match as appropriate.

        We also check fo modified properties and sync them to the FDT.

        Removed properties are deleted from the FDT.

        And finally, the __modified__ flag is set to False.

        Args:
           fdt (FDT): device tree to sync against

        Returns:
           boolean: True if the node was sync'd, False otherwise

        """
        retval = True

        # TODO: this will either export a single node dictionary OR it will
        #       export and call lopper to sync it directly. For now, it is
        #       just marking everything sync'd, and is kept for compatibility

        # is the node resolved ? if not, it may have been added since we read the
        # tree and created things.
        if self.__nstate__ != "resolved":
            lopper.log._warning( f"node sync: unresolved node, not syncing" )
        else:
            lopper.log._debug( f"node sync start: [{self.number}][{self.abs_path}]" )

            self.__modified__ = False

        return retval

    def delete( self, prop ):
        """delete a property from a node

        Queues a property for deletion on the next sync of a node.

        Takes a property name or LopperProp object as the parameter, and if
        it is a valid property, queues it for deletion.

        The node is marked as modified, so on the next sync, it will be remove.

        Args:
           prop (string or LopperProp): the property to delete

        Returns:
           Nothing. KeyError if property is not found

        """
        if isinstance( prop, LopperProp ) or type(prop) == str:
            lopper.log._debug( f"deleting property {prop} from node {self}" )

            prop_to_delete = prop
            if type(prop) == str:
                try:
                    prop_to_delete = self.__props__[prop]
                except Exception as e:
                    raise e

            if not isinstance( prop_to_delete, LopperProp ):
                lopper.log._warning( f"invalid property passed to delete: {prop}" )

            self.__modified__ = True
            try:
                prop_to_delete.__pstate__ = "deleted"
                self.__props_pending_delete__[prop_to_delete.name] = prop_to_delete
                del self.__props__[prop_to_delete.name]
            except Exception as e:
                raise e
        elif isinstance( prop, LopperNode):
            try:
                del self.child_nodes[prop.abs_path]
                self.__modified__ = True
            except:
                lopper.log._debug( f"node {prop.abs_path} not found, and could not be deleted" )

    def props( self, name ):
        """Access a property or list of properties described by a name/regex

        Looks through the properties of a node and returns any that match
        the name or regex passed to the routine.

        Args:
           name (string): property name or property regex

        Returns:
           list: list of LopperProp objects that match the name/regex, or [] if none match

        """
        pmatches = []
        try:
            pmatches = [self.__props__[name]]
        except:
            # maybe it was a regex ?
            for p in self.__props__.keys():
                if re.search( name, p ):
                    pmatches.append( self.__props__[p] )

        return pmatches

    # a safe (i.e. no exception) way to fetch a propery value
    def propval( self, pname, ptype=None ):
        """Access the value of a property

        This is a safe (no Exception) way to access the value of a named property,
        versus access it through the dictionary accessors.

        Args:
           name (string): property name
           ptype(Optional): the format of the returned value

        Returns:
           list: list of values for the property, or [""] if the property name is invalid

        """
        if not ptype:
            try:
                prop = self.__props__[pname]
                return prop.value
            except:
                return [""]
        else:
            try:
                # we are doing a type cast
                if ptype == dict:
                    return dict(self.__props__[pname])
                elif ptype == list:
                    if type(self.__props__[pname].value) == list:
                        return self.__props__[pname].value
                    else:
                        return [ self.__props__[pname].value ]
                else:
                    return self.__props__[pname].value
            except:
                return [""]

    def is_compatible(self, compat_string, match_type="substring"):
        """Check if the node is compatible with the given string(s).

        This method checks the node's type attribute (populated from the
        'compatible' property) against the provided compatibility string(s).
        Use this instead of directly accessing node['compatible'].value.

        Args:
            compat_string: A string or list of strings to match against.
                          For lists, returns True if ANY string matches.
            match_type: How to match the strings:
                       - "substring" (default): compat_string is a substring
                         of any compatible value (e.g., "noc" matches "xlnx,axi-noc")
                       - "exact": compat_string exactly equals a compatible value
                       - "regex": compat_string is a regex pattern

        Returns:
            bool: True if the node is compatible, False otherwise.
                  Returns False if the node has no type/compatible.

        Examples:
            # Substring match (default)
            node.is_compatible("cortex-a72")  # matches "arm,cortex-a72"
            node.is_compatible("xlnx,axi-noc")  # matches "xlnx,axi-noc-2.0"

            # Exact match
            node.is_compatible("arm,cortex-a72", match_type="exact")

            # Regex match
            node.is_compatible(r"xlnx,axi-noc.*", match_type="regex")

            # Multiple strings (any match)
            node.is_compatible(["arm,gic-v3", "arm,gic-400"])
        """
        if not self.type or self.type == [""]:
            return False

        # Normalize to list
        if isinstance(compat_string, str):
            compat_strings = [compat_string]
        else:
            compat_strings = compat_string

        for cs in compat_strings:
            for node_compat in self.type:
                if match_type == "exact":
                    if cs == node_compat:
                        return True
                elif match_type == "regex":
                    if re.search(cs, node_compat):
                        return True
                else:  # substring (default)
                    if cs in node_compat:
                        return True

        return False

    def reset(self):
        """reset the iterator of the node

        Sets the node iteration index to the starting value.

        Args:
           None

        Returns:
           None

        """
        self.__current_property__ = -1

    def __add__( self, other ):
        """magic method for adding a property to a node

        Supports adding a property to a node through "+"

            node + <LopperProp object>

        Args:
           other (LopperProp): property to add

        Returns:
           LopperNode: returns self, Exception on invalid input

        """
        self.add( other )

        return self

    def __sub__( self, other ):
        """magic method for removing a property from a node

        Supports removing a property from a node through "-"

            node - <LopperProp object>

        Args:
           other (LopperProp): property to remove

        Returns:
           LopperNode: returns self

        """
        if not isinstance( other, LopperProp ) and not isinstance( other, LopperNode ):
            return self

        self.delete( other )

        return self

    def __delitem__(self, key):
        """magic method for removing a property from a node dictionary style

        ** Not currently implemented **, overridden to prevent use

        Supports removing a property from a node through "del"

            del <node>[prop]

        Args:
           key (LopperProp): property/index to remove

        Returns:
           Nothing

        """
        pass

    def add( self, prop ):
        """Add a property or subnode to a node

        Supports adding a property or node to a node through

            node.add( prop )

        After adding the new elelent, the node is tagged as modified to it
        can be sync'd in the future.

        Args:
           prop (LopperProp or LopperNode): element to add

        Returns:
           LopperNode: returns self, raises Exception on invalid parameter

        """
        if isinstance( prop, LopperProp ):
            lopper.log._debug( f"node {self.abs_path} adding property: {prop.name}" )

            prop_to_add = True
            if prop.name == 'phandle':
                if isinstance( prop.value, list):
                    test_val = prop.value[0]
                else:
                    test_val = prop.value

                # if the phandle is -1 or 0, there's no reason to
                # assign it, or create the phandle property
                if test_val == -1:
                    prop_to_add = False
                    self.phandle = test_val
                elif test_val == 0:
                    prop_to_add = False
                    # don't assign zero at all
                else:
                    self.phandle = test_val

            if prop_to_add:
                self.__props__[prop.name] = prop
                prop.node = self

                # indicates that we should be sync'd
                self.__modified__ = True
        elif isinstance( prop, LopperNode):
            node = prop
            # this isn't ideal. We don't have a path, but are getting
            # subnodes added. So we assume that our path is /<name> and
            # will adjust it later if that is wrong
            if not self.abs_path:
                self.abs_path = "/" + self.name

            node.abs_path = self.abs_path + "/" + node.name
            node.parent = self
            node.tree = self.tree

            self.child_nodes[node.abs_path] = node

            # this gets the node fully into the tree's tracking dictionaries
            if self.tree:
                self.tree.add( node )

            self.resolve()

            lopper.log._debug( f"node {self.abs_path} added Node: {node.name}" )

        return self

    def merge( self, other_node ):
        """merge a secondary node into the target

        This routine updates the target node with the properties of secondary.

        It is additive/modification only, no properties are removed as part of
        the processing.

        Args:
           other_node (LopperNode): The other to merge

        Returns:
           Nothing

        """
        lopper.log._debug( f"merging secondary node: {other_node.abs_path} into: {self.abs_path}")
        # export the dictionary (properties)
        o_export = other_node.export()

        # Preserve the target node's identity - we only want to merge properties,
        # not change the path/name/phandle of the target node
        o_export['__path__'] = self.abs_path
        o_export['__fdt_name__'] = self.name
        o_export['__fdt_number__'] = self.number
        o_export['__fdt_phandle__'] = self.phandle

        # load them into the node, keep children intact, this is a single
        # node operation
        self.load( o_export, clear_children = False, update_props = True )

        # If the source node came from YAML, resolve any phandle references
        # (e.g., "&label" strings) now that we have access to the full tree.
        if other_node._source == "yaml" and self.tree:
            self.tree.label_refs_resolve( self )

    def _label_to_phandles(self):
        """Resolve phandle references in this node's properties.

        Walks through properties looking for phandle references and resolves
        them by looking up the label/node in the tree.

        This enables YAML input to use phandle references in two styles:

        1. Quoted ampersand syntax (explicit):
             memory-region:
               - "&ethernet_reserved"

        2. Bare label for known phandle properties (per simplified YAML spec):
             interrupt-parent: interrupt-controller

        The second form only applies to properties listed in phandle_possible_properties().
        """
        if not self.tree:
            return

        # Get known phandle properties for bare-label resolution
        import lopper.base
        phandle_props = lopper.base.lopper_base.phandle_possible_properties()

        for prop_name, prop in self.__props__.items():
            if prop.value is None:
                continue

            # Skip JSON-encoded properties - they have complex structures
            # that shouldn't be processed for simple phandle resolution
            if prop.pclass == "json":
                continue

            # Check for explicit "&label" syntax first
            resolved = self.tree.label_to_phandle(prop.value)

            # If no resolution happened and this is a known phandle property,
            # try bare label lookup (per simplified YAML spec)
            if resolved == prop.value and prop_name in phandle_props:
                resolved = self.tree.label_to_phandle(prop.value, bare_label=True)

            if resolved != prop.value:
                lopper.log._debug(f"resolved phandle ref in {self.abs_path}:{prop_name}: {prop.value} -> {resolved}")
                prop.__dict__["value"] = resolved
                prop.__modified__ = True
                # Clear json pclass since value is no longer a JSON string
                if prop.pclass == "json":
                    prop.pclass = None

    def load( self, dct, parent_path = None, clear_children = True, update_props = False):
        """load (calculate) node details against a property dictionary

        Some attributes of a node are not known at initialization time, or may
        change due to tree operations.

        This method calculates those values using information in the node and in
        the passed property dictionary

        If clear_children is set to True (the default), children nodes will be
        dropped with the expectation that they will be re-added when the children
        themselves are loaded. When set to False, the children are not modified,
        and this is used when updating a node from a dictionary.

        If update_props is set to True (the default is False), then existing
        properties will be updated with the contents of the passed dictionary.
        This is set to true when a dictionary should override all values in
        a node.

        Fields resolved (see class for descriptions)
           - name
           - abs_path
           - phandle
           - depth
           - children
           - type
           - __props__
           - __nstate__
           - __modified__

        Args:
           Property dictionary: Dictionary with the node details/properties
           parent_path (Optional,string)
           clear_children (Optional,boolean): default is True
           update_props (Optional,boolean): default is False

        Returns:
           Nothing

        """
        # resolve the rest of the references based on the passed device tree
        # self.number must be set before calling this routine.

        self.dct = dct

        #
        # tree add currently takes care of this, but it might be better if
        # done here, since that way it is properly recursive and self contained.
        # keeping this here as a reference / placeholder
        #
        # if self.child_nodes:
        #     for p,c in list(self.child_nodes.items()):
        #         print( "loading child node %s" % c.name )
        #         # TODO: To be complete, we could add the properites of the node
        #         #       into the dictionary when calling load, that way we don't
        #         #       count on the current behaviour to not drop the properties.
        #         c.load( { '__path__' : self.abs_path + c.name,
        #                   '__fdt_name__' : c.name,
        #                   '__fdt_phandle__' : 0 },
        #                 self.abs_path )

        if dct:
            strict = self.tree.strict

            # we may not need to save this, temp.
            self.dct = dct

            self.abs_path = dct['__path__']

            if clear_children:
                # children will find their way back during the load process, so clear
                # the existing ones
                self.child_nodes = OrderedDict()

            lopper.log._debug( f"node load start [{self}][{self.number}]: {self.abs_path}" )

            saved_props = self.__props__
            self.__props__ = OrderedDict()

            self.name = dct['__fdt_name__']

            self.phandle = dct['__fdt_phandle__']

            last_chunk_of_path = os.path.basename( self.abs_path )
            if last_chunk_of_path != self.name:
                self.abs_path = os.path.dirname( self.abs_path ) + "/" + self.name

            # parent and depth
            if self.number != 0:
                if self.tree:
                    try:
                        self.parent = self.tree[parent_path]
                    except:
                        self.parent = None
                    if self.parent:
                        # the child dictionary is ordered. So we delete a
                        # key and re-assign it to make sure ordering is up
                        # to date
                        try:
                            if self.parent.child_nodes[self.abs_path]:
                                del self.parent.child_nodes[self.abs_path]
                        except:
                            pass

                        self.parent.child_nodes[self.abs_path] = self

                depth = len(re.findall( r'/', self.abs_path ))
            else:
                depth = 0

            self.depth = depth

            # First pass: we look at the properties in the FDT. If they were in our
            # saved properties dictionary from above, we copy them back in. Re-resolving
            # and decoding unchanged properties is slow, so we avoid that step where
            # possible.
            self.type = []
            label_props = []

            node_source = ""
            ## TODO: in a --schema none run, this should return nothing, so
            ##       we don't use it.
            resolver = lopper.schema.get_schema_manager().resolver

            for prop, prop_val in dct.items():
                if re.search( r"^__", prop ) or prop.startswith( r'/' ):
                    # internal property, skip
                    # if there was a __nodesrc__ hint, let's latch it for hints
                    # when looking at properties (this is mainly for json/yaml, but
                    # there's no need to be specific here
                    if prop == "__nodesrc__":
                        node_source = prop_val

                    continue

                dtype = LopperFmt.UINT8
                try:
                    # see if we got a type hint as part of the input dictionary
                    dtype = dct[f'__{prop}_type__']
                    if resolver:
                        try:
                            fmt_type = LopperFmt.UNKNOWN
                            if resolver:
                                fmt_type = resolver.get_property_type(prop, self.abs_path)

                            if fmt_type != LopperFmt.UNKNOWN:
                                dtype = fmt_type
                        except Exception as e:
                            pass

                except Exception as e:
                    pass

                lopper.log._debug( f"node [{self}] load: [{dtype}] prop: {prop} val: {prop_val}" )

                try:
                    # see if we got a property class as part of the input dictionary
                    pclass = dct[f'__{prop}_pclass__']
                except Exception as e:
                    if re.search( r'lopper-comment-.*', prop ):
                        pclass = "comment"
                    elif re.search( r'lopper-label-.*', prop ):
                        pclass = "label"
                    else:
                        pclass = ""

                try:
                    node_source = dct['__nodesrc__']
                except:
                    node_source = None

                # special handling for 'compatible', we bubble it up as the node "type"
                if prop == "compatible":
                    self.type += prop_val
                    for p in prop_val:
                        if re.search( r"phandle-desc.*", p ):
                            strict = False

                # create property objects, and resolve them
                try:
                    existing_prop = saved_props[prop]
                except Exception as e:
                    existing_prop = None

                if existing_prop:
                    # same prop name, same parent node .. it is the same. If this
                    # somehow changes, we'll need to call resolve on this as well.
                    self.__props__[prop] = existing_prop
                    if update_props:
                        if self.__props__[prop].value != prop_val:
                            lopper.log._debug( f"existing prop detected ({self.__props__[prop].name}), updating value: {self.__props__[prop].value} -> {prop_val}" )
                            lopper.log._debug( f"    type: {type(prop_val)} type2: {type(self.__props__[prop].value)}" )

                            ## 1) create a temporary property, using our yaml source hint from above to set
                            ##    it as json.
                            ## 2) merge the two properties via a property merge call.
                            property_to_be_merged = LopperProp( prop, -1, None, prop_val )
                            if node_source == "yaml":
                                property_to_be_merged.pclass = "json"

                            try:
                                self.__props__[prop].merge( property_to_be_merged )
                            except Exception as e:
                                self.__props__[prop].value = prop_val

                else:
                    if prop == "phandle":
                        # placeholder for resolution and validation, we can never
                        # have a phandle of 0x0, it is invalid
                        # we shouldn't create an explicit phandle property for everything
                        _debug( f"node {self} skipping creation of explicit phandle property (via input dict)" )
                        _debug( f"   phandle is currently: {self.phandle}" )
                    else:
                        self.__props__[prop] = LopperProp( prop, -1, self,
                                                           prop_val, self.__dbg__ )
                        self.__props__[prop]._node = self

                        if dtype == LopperFmt.UINT8:
                            self.__props__[prop].binary = True

                        self.__props__[prop].ptype = dtype
                        self.__props__[prop].pclass = pclass

                        if node_source:
                            self._source = node_source

                        # Don't sync companions during tree load - only at final output
                        self.__props__[prop].resolve( strict, sync_companions=False )
                        self.__props__[prop].__modified__ = False

                        # if our node has a property of type label, we bubble it up to the node
                        # for future use when replacing phandles, etc.
                        if self.__props__[prop].pclass == "label":
                            self.label = self.__props__[prop].value[0]
                            label_props.append( self.__props__[prop] )


            # second pass: re-resolve properties if we found some that had labels
            if label_props:
                # we had labels, some output strings in the properities may need to be
                # update to reflect the new targets
                for p in self.__props__:
                    # Don't sync companions during tree load - only at final output
                    self.__props__[p].resolve( strict, sync_companions=False )
                    self.__props__[p].__modified__ = False

                # now delete the lopper-prop-* property, we'll just run with
                # the node.label property during our tree processing routines.
                for p in label_props:
                    try:
                        del self.__props__[p.name]
                    except Exception as e:
                        lopper.log._debug( f"{e}")

            # 3rd pass: did we have any added, but not sync'd properites. They need
            #           to be brought back into the main property dictionary.
            for p in saved_props:
                if saved_props[p].__pstate__ != "deleted":
                    self.__props__[p] = saved_props[p]
                    self.__props__[p].node = self
                    self.__props__[p]._node = self

            if not self.type:
                self.type = [ "" ]

            # this ensures any phandle properties are in sync
            # with the phande assigned to the node
            self.phandle_set( self.phandle )

            self.__nstate__ = "resolved"
            self.__modified__ = False

        lopper.log._debug( f"node load end: {self}" )

    def resolve( self, fdt = None, resolve_children=True ):
        """resolve (calculate) node details against a FDT

        Some attributes of a node are not known at initialization time, or may
        change due to tree operations.

        This method calculates those values using information in the node and in
        the passed FDT. If no FDT is passed only partial resolution is done.

        The only value that must be set in the node before resolve() is called
        is the node number. Which simply means it should have been added to the
        FDT first (see LopperTree.add()) and then resolved.

        Fields resolved (see class for descriptions)
           - name
           - abs_path
           - phandle
           - depth
           - children
           - type
           - __props__
           - __nstate__
           - __modified__

        Args:
           fdt (FDT): flattened device tree to sync to or None if no
                      tree is available
           resolve_children (Boolean): default True. When resolving the
                                       node, also resolve any child nodes.

        Returns:
           Nothing

        """
        # resolve the rest of the references based on the passed device tree
        # self.number must be set before calling this routine.
        lopper.log._debug( f"node resolution start [{self}][{self.number}]: {self.abs_path}" )

        ## This may be converted to a dictionary export -> call to lopper fdt
        ## to do a partial sync. But for now, it is just changing the state as
        ## the new load() function takes care of these details.

        ## We also may use this as recursive subnode resolve() call, so we
        ## can apply changes to a nodes properties and all subnode properties

        ## Note:  if the node is not in a tree, the path will change to
        ##        /<name>, and will likely need to be adjusted later
        ## Note2: While keeping the interface simpler for adding nodes,
        ##        this can break node move detection, and causes more
        ##        issues. So until we resolve them, we comment out this
        ##        helper.
        # self.abs_path = self.path()

        if self.abs_path == "/":
            self.depth = 0
        else:
            self.depth = len(re.findall( r'/', self.abs_path ))

        lopper.log._debug( f"node resolve: calculating depth {self.abs_path} for: {self.depth}" )

        self.__nstate__ = "resolved"
        self.__modified__ = False

        if resolve_children:
            lopper.log._debug( f"node resolve: resolving child nodes: {self.child_nodes}" )

            for cn in self.child_nodes.values():
                cn.resolve( fdt, resolve_children )

        for p in self.__props__.values():
            try:
                p.resolve( self.tree.strict )
            except Exception as e:
                # if we aren't in a tree, the exception will fire, but
                # that's ok, since we can't resolve in that case anyway
                pass

        # The other half of the symbol maintenance described in
        # LopperTree.resolve(): that clears the entries, each node puts its own
        # back at the path it now holds. The label is the node's own and does
        # not change here; only the path the symbol points at does.
        if self.tree and (self.tree.__symbols__
                          or "/__symbols__" in self.tree.__nodes__):
            try:
                symbol_node = self.tree['/__symbols__']
                if self.label:
                    # A list, not a bare string: these are read back with
                    # propval(...)[0], which on a bare string hands out its
                    # first character rather than the path.
                    symbol_node[self.label] = [ self.abs_path ]
            except:
                pass

        lopper.log._debug( f"node resolution end: {self}" )

    def address(self, child_addr=None, nest_count=1):
        """Get the translated Address of the node.

        Returns the unit address of the node as translated by the ranges
        of the device tree.

        Args:
           child_addr (int): current translated address
           nest_count (int,optional): recursion count

        Returns:
            translated node address (int): translated address, or None
            if no translation is possible
        """

        lopper.log._debug( f"{chr(0x20)*nest_count}address translation for: {self.abs_path} ({self.name})" )

        unit_address = child_addr
        if not child_addr:
            try:
                unit_address = int(self.name.split('@')[1],16)
                lopper.log._debug( f"{chr(0x20)*nest_count}unit address: {hex(unit_address)}" )
            except Exception as e:
                lopper.log._debug( f"node {self.name} has no unit address: {unit_address}" )
                # No @ or it isn't a hex, so we have nothing to translate
                return None

        # translate the address

        # Do we have a parent node with a ranges property ? If not, then
        # the translation is just the unit address
        if self.parent:
            pranges = self.parent.props("ranges")
            if not pranges:
                lopper.log._debug( f"{chr(0x20)*nest_count}no parent ranges, "
                                   f"returning address: {hex(unit_address)}" )
                return unit_address

            lopper.log._debug( f"{chr(0x20)*nest_count}parent ranges: {pranges[0]}" )

            pranges_values = pranges[0].value

            # if the node had just "ranges;", we continue up to the parent
            # since this means the child and parent are 1:1 mapping
            if len(pranges[0]) == 1:
                lopper.log._debug( f"{chr(0x20)*nest_count}'ranges;' found, "
                                   f"recursing to parent: {self.parent.abs_path}" )
                return self.parent.address( unit_address, nest_count + 4 )
        else:
            # no parent
            return unit_address

        # do the translation

        address_cells = self.propval( "#address-cells" )[0]
        if not address_cells:
            address_cells = 2

        parent_address_cells = self.parent.propval( "#address-cells" )[0]
        if not parent_address_cells:
            parent_address_cells = 2

        size_cells = self.propval( "#size-cells" )[0]
        if not size_cells:
            size_cells = 1

        lopper.log._debug( f"{chr(0x20)*nest_count}address cells in: {self.abs_path} and {self.parent.abs_path}"
                           f"       {chr(0x20)*nest_count}child address cells: {address_cells}"
                           f"       {chr(0x20)*nest_count}parent address cells: {parent_address_cells}"
                           f"       {chr(0x20)*nest_count}child size cells: {size_cells}" )

        # Break things into chunks and translate

        # https://elinux.org/Device_Tree_Usage#Ranges_.28Address_Translation.29

        # Each entry in the ranges table is a tuple containing the child address,
        # the parent address, and the size of the region in the child address space

        # The size of each field is determined by taking the child's #address-cells value,
        # the parent's #address-cells value, and the child's #size-cells value

        item_size = int(size_cells) + int(address_cells) + int(parent_address_cells)
        address_chunks = chunks(pranges_values,item_size)

        for address_entry in address_chunks:
            lopper.log._debug( f"{chr(0x20)*nest_count}address entry: {address_entry}" )

            child_address = address_entry[0:address_cells]
            child_address = lopper.base.lopper_base.encode_byte_array( child_address )
            child_address = int.from_bytes(child_address,"big")

            parent_address = address_entry[address_cells:address_cells + parent_address_cells]
            parent_address = lopper.base.lopper_base.encode_byte_array( parent_address )
            parent_address = int.from_bytes(parent_address,"big")

            region_size = address_entry[-size_cells:]
            region_size = lopper.base.lopper_base.encode_byte_array( region_size )
            region_size = int.from_bytes(region_size,"big")

            lopper.log._debug( f"       {chr(0x20)*nest_count}child address: {child_address}"
                               f"       {chr(0x20)*nest_count}parent_address: {hex(parent_address)}"
                               f"       {chr(0x20)*nest_count}region_size: {hex(region_size)}" )

            if child_address <= unit_address <= child_address + region_size:
                lopper.log._debug( f"{chr(0x20)*nest_count}unit address {unit_address} is "
                                   "within a translation range, recursively translating" )
                return self.parent.address( parent_address + unit_address - child_address, nest_count + 4 )

        return unit_address

    def children_by_path( self ):
        """
        Get the children of the node sorted by path

        Args:
           None
        Returns:
           OrderedDict: A dictionary of child nodes sorted by path
        """
        return dict(sorted(self.child_nodes.items(), key=lambda item: item[0].split('/')[1]))

    def reorder_child(self, path_to_move, path_to_move_next_to, after=True, debug=False):
        """
        (re)order a specified child node next to another specified child

        Args:
           path_to_move(String): the path of the child to move / order
           path_to_move_next_to (String): the path next to which the specified child path will be moved
           after (boolean):  if True (default), move after path_to_move_next_to; if False, move before path_to_move_next_to

        Returns:
           OrderedDict - the modified ordered dictionary
        """

        od = self.child_nodes

        missing_paths = []
        if path_to_move not in od:
            missing_paths.append( path_to_move )
        elif path_to_move_next_to not in od:
            missing_paths.append( path_to_move_next_to )

        if missing_paths:
            message = f"nodes with path {missing_paths} were not found in the node '{self}' (or its children)"
            _warning( message )
            if debug:
                node_details = self.print( as_string=True )
                _warning( f"dumping node {self}" )
                _warning( node_details )
            raise KeyError( message )

        items = list(od.items())
        item_to_move = (path_to_move, od[path_to_move])

        # Remove the item to move
        items = [item for item in items if item[0] != path_to_move]

        # Find the position to insert
        pos = next(i for i, item in enumerate(items) if item[0] == path_to_move_next_to)
        if after:
            pos += 1

        # Insert the item at the new position
        items.insert(pos, item_to_move)

        self.child_nodes = OrderedDict(items)

        # Create a new OrderedDict from the reordered items
        return OrderedDict(items)

class LopperTree:
    """Class for walking a device tree, and providing callbacks at defined points

    This class implements:
       - a node iterator
       - dictionary access to nodes by path or node number
       - a tree walker / exec() that has callbacks for: tree start, node start,
         property start, node end, tree end
       - debug level
       - tree wide reference tracking control: clear, get
       - sync(): to sync changes to a backing FDT
       - export(): to export the tree description as a dictionary
       - node manipulatins: add, delete, filter, subnodes
       - phandle access to nodes
       - label access to nodes
       - node search by regex

    A LopperTree object is instantiated for an easier/structure interface to a backing
    device tree store (currently only a flattened device tree from libfdt). It provides
    the ability to add/delete/manipulate nodes on a tree wide basis and can sync those
    changes to the backing store.

    When initialized, the tree is created from an exported description of the
    FDT. If the changes made by the tree  are to be indepdendent, then the FDT
    should not be re-exported and loaded by the tree. But if other components are
    changing the FDT, it can be reloaded to synchronize the tree and the backing
    store.

    During the walking of a tree via exec(), callbacks are made (if set) at defined
    points in the process. This makes it easy to implement structured output of a
    tree, without the need to have deep encoding/understanding of the underlying
    structure.

    Callbacks are functions of the form: <fn>( <node or property>, FDT )

    Attributes:
       - __nodes__: The nodes of the tree, ordered by absolute path indexing
       - __nnodes__: The nodes of the tree, ordered by node number
       - __pnodes__: The nodes of the tree, ordered by phandle
       - __dbg__: treewide debug level
       - __must_sync__: flag, true when the tree must be syncd to the FDT
       - __current_node__: The current node in an iteration
       - __start_node__: The starting node for an iteration
       - __new_iteration__: Flag set to start a new iteration
       - __node_iter__: The current iterator
       - start_tree_cb, start_node_cb, end_node_cb, property_cb, end_tree_cb: callbacks
       - depth_first: not currently implemented
       - strict: Flag indicating if strict property resolution should be enforced

    """
    ## TODO: Should this take a dictionary as an argument, and call  "load"
    ##       at the end ??
    def __init__(self, snapshot = False, depth_first=True ):
        # nodes, indexed by abspath
        self.__nodes__ = OrderedDict()
        # nodes, indexed by node number
        self.__nnodes__ = OrderedDict()
        # nodes, indexed by phandle
        self.__pnodes__ = OrderedDict()
        # highest phandle this tree has ever handed out. __pnodes__ only knows
        # what is live, so deleting the highest numbered node would otherwise
        # lower the mark and let the next allocation reuse that number. See
        # phandle_gen().
        self.__phandle_watermark__ = 0
        # nodes, indexed by label
        self.__lnodes__ = OrderedDict()
        # nodes. indexed by aliases
        self.__aliases__ = OrderedDict()
        # aliases bound to a node by alias_set(), rather than authored as a
        # path in the input. these follow their node through a rename or a
        # move, and are dropped when it is deleted. indexed by alias name.
        self.__alias_identity__ = OrderedDict()
        # nodes. selected. default/fallback for some operations
        self.__selected__ = []

        # memreserve section
        self.__memreserve__ = []

        # callbacks
        # these can even be lambdas. i.e lambda n, fdt: print( "start the tree!: %s" % n )
        # TODO: the callbacks could return False if we want to abort the tree walk
        self.start_tree_cb = ""
        self.start_node_cb = ""
        self.end_node_cb = ""
        self.end_tree_cb = ""
        self.property_cb = ""

        # state
        self.__dbg__ = 0
        self.__must_sync__ = False
        self.__current_node__ = "/"
        self.__start_node__ = "/"
        self.__new_iteration__ = True
        self.__node_iter__ = None

        self.__symbols__ = False

        self.dct = None

        # type:
        #   - dts
        #   - dts_overlay
        self._type = "dts"
        self.depth_first = depth_first

        self.phandle_resolution = True
        self.phandle_static_map = None

        # Unified tree metadata - tracks relationships between trees
        self._metadata = {
            'type': 'primary',           # 'primary' | 'extracted' | 'overlay' | 'domain'
            'name': None,                # Name used as key in sdt.subtrees
            'source': None,              # Path this tree was extracted/derived from
            'parent': None,              # Tree this was extracted/derived from
            'child_trees': [],           # Trees derived from this one
            'external_trees': [],        # Trees to search during phandle resolution
        }

        self.strict = True
        # None: a node's label references are resolved as it is added.
        # A list: they are being held, see label_refs_defer().
        self._deferred_label_refs = None
        self.warnings = []
        self.warnings_issued = {}
        # Per-tree regex patterns whose matching nodes the invalid_phandle audit
        # skips, on top of the static __phandle_exclude__ metadata list. Fed by
        # the CLI (-W invalid_phandle=exclude:<pat>) and by phandle_exclude_add()
        # so an assist can opt a subtree (e.g. /domains, kept for traceability)
        # out of the check without deleting it.
        self.phandle_excludes = []
        self.werror = []
        self.__check__ = False

        # see the convience unctions in schema to enable
        # these elements
        self.schema = None
        self._resolver = None
        self._validator = None

        # output/print information
        self.indent_char = ' '

        # ensure that we have a root node available immediately
        i_dct = {  '__path__' : '/',
                   '__fdt_name__' : "",
                   '__fdt_number__' : 0,
                   '__fdt_phandle__' : -1 }
        self.load( i_dct )

    def __deepcopy__(self, memo):
        """Deep copy a LopperTree.

        Python's default deepcopy recurses through __dict__ via __reduce__,
        which can hit recursion limits on large trees.  This override drives
        the copy explicitly so the memo dict short-circuits cycles and keeps
        the stack depth bounded.  Used by _build_overlay_tree() to clone the
        base tree before merging overlay nodes into the copy.
        """
        import copy
        cls = self.__class__
        result = cls.__new__(cls)
        memo[id(self)] = result
        for k, v in self.__dict__.items():
            result.__dict__[k] = copy.deepcopy(v, memo)
        return result

    @property
    def _external_trees(self):
        """Backward compatible property: return external_trees from metadata

        This allows existing code that accesses self._external_trees to
        continue working unchanged while we transition to unified metadata.

        Returns:
            list: Trees to search during phandle resolution
        """
        return self._metadata.get('external_trees', [])

    @_external_trees.setter
    def _external_trees(self, value):
        """Backward compatible setter: set external_trees in metadata

        Args:
            value (list): Trees to set for phandle resolution
        """
        self._metadata['external_trees'] = value

    def child_trees(self, tree_type=None):
        """Return child trees, optionally filtered by type

        Child trees are trees that were derived from this tree, such as
        extracted nodes or overlays. They are tracked in the metadata
        for reconstruction and verification purposes.

        Args:
            tree_type (str, optional): Filter by tree type. Valid values are
                'extracted', 'overlay', 'domain'. If None, returns all child trees.

        Returns:
            list: List of LopperTree objects that are children of this tree
        """
        children = self._metadata.get('child_trees', [])
        if tree_type:
            return [t for t in children if t._metadata.get('type') == tree_type]
        return children


    def overlay_trees(self):
        """Return all overlay trees

        Overlay trees are trees that extend this tree via the overlay_of()
        mechanism. They reference this tree for phandle resolution.

        Returns:
            list: List of LopperTree objects that are overlays of this tree
        """
        return self.child_trees('overlay')

    def overlay_tree(self, name):
        """Return a complete merged LopperTree for the named condition.

        The result is built once (deep-copy of this tree with the named overlay
        subtree merged in) and cached. Subsequent calls with the same name
        return the cached tree. The base tree is never modified.

        Args:
            name: str — condition/overlay name (e.g. 'linux', 'zephyr', 'mmi_dc')

        Returns:
            LopperTree — an independent merged tree, or None if 'name' has no
            registered overlay subtree.
        """
        if '_overlay_trees' not in self.__dict__:
            self.__dict__['_overlay_trees'] = {}
        if name not in self._overlay_trees:
            subtrees = self._metadata.get('overlay_subtrees', {})
            if name not in subtrees:
                return None
            self._overlay_trees[name] = self._build_overlay_tree(name)
        # NOTE: the cached result is a snapshot taken at first-call time.
        # If the base tree is mutated between two calls for the same name
        # (e.g. phandles renumbered, nodes renamed) the second call returns the
        # stale first snapshot rather than a fresh merge.  This is intentional
        # for the common single-use flow (domain_access calls once, replaces
        # sdt.tree) but would silently produce wrong results if the same name
        # were requested across mutations.  If that becomes necessary, consider
        # checksumming the base tree's node/phandle table and invalidating the
        # cache on mismatch.
        return self._overlay_trees[name]

    def _build_overlay_tree(self, name):
        """Build a fully merged LopperTree for a named overlay condition.

        Deep-copies the base tree, merges every node in
        _metadata['overlay_subtrees'][name] into the copy using
        _merge_node_into_tree(), resolves any dtc phandle placeholders, then
        re-resolves the whole tree so string_val is current for DTS output.

        Internal: callers should use overlay_tree(name) which wraps this with
        lazy evaluation and caching.

        Args:
           name (str): overlay condition name (e.g. 'linux', 'my-overlay')

        Returns:
           LopperTree: a new, self-contained merged tree; base tree is unchanged

        """
        import copy
        result = copy.deepcopy(self)
        # Don't inherit cached overlay trees or staged overlay metadata
        result.__dict__['_overlay_trees'] = {}
        result._metadata.pop('overlay_subtrees', None)
        result._metadata.pop('staged_overlays', None)

        # LopperNode.__deepcopy__ intentionally clears .tree to None so that
        # copied nodes don't accidentally mutate the source tree.  Re-wire
        # every node in the result tree to point back to result so that
        # prop.resolve() / tree.deref() work correctly on the copy.
        for node in result.__nodes__.values():
            node.tree = result

        # Shift the overlay clear of this tree's numbering before merging.
        # __pnodes__ is keyed by phandle, so an overlay node arriving on a
        # number the base already uses silently evicts the base's entry and
        # the references to it stop resolving.
        self.apply_potential_overlay( name )

        for ov_node in self._metadata.get('overlay_subtrees', {}).get(name, []):
            _merge_node_into_tree(result, ov_node)

        # Resolve phandle placeholders left by dtc plugin compilation.
        # Plain YAML overlays have no fixups entry so this is a no-op for them.
        fixups = self._metadata.get('overlay_fixups', {}).get(name)
        if fixups:
            _resolve_overlay_fixups(result, fixups)

        # Re-resolve the whole tree so string_val is current for DTS output
        result.resolve()

        # In-overlay (__local_fixups__) references point at overlay nodes whose
        # phandles are only final after the merge + resolve above, so resolve
        # them here against the finalized tree.
        local_fixups = self._metadata.get('overlay_local_fixups', {}).get(name)
        if local_fixups:
            _resolve_overlay_local_fixups(result, local_fixups)

        # Register overlay __symbols__ labels on the merged nodes (labels are
        # not carried by phandle/fixup resolution).
        symbol_labels = self._metadata.get('overlay_symbol_labels', {}).get(name)
        if symbol_labels:
            _apply_overlay_symbol_labels(result, symbol_labels)

        return result

    def __iter__(self):
        """magic method to support iteration

        For iterating the nodes of a LopperTree, we are the iterator.
        This is required by the iterator protocol.

        Args:
            None

        Returns:
           LopperTree object: self
        """
        return self

    def __next__(self):
        """magic method for iteration on a tree

        This routine uses the next() method to move through the nodes of a
        tree.

        If there are no nodes, or we have iterated all nodes, StopIteration is
        raised (as is required by the iterator protocol).

        Args:
            None

        Returns:
           LopperNode object or StopIteration exception

        """
        n = self.next()
        #if n.number == -1:
        #    raise StopIteration

        return n

    def __setattr__(self, name, value):
        """magic method to check the setting of a LopperTree attribute

        If the attribute being set is __current_node__ or __start_node__
        then the new iteration flag is set to trigger the start of a new
        iteration. When setting these attributes, value can either be a
        node number or a node name. When it is a name, it is internally
        converted to a number on behalf of the caller.

        If the attribute is __dbg__, then the debug setting is chained
        to contained nodes.

        Args:
           name: attribute name
           value: attribute value

        Returns:
           Nothing
        """
        # TODO: we could detect if dct is assigned/writen and re-run a load
        if name == "__current_node__" or name == "__start_node__":
            if type(value) == int:
                try:
                    node = self.__nnodes__[value]
                    self.__dict__[name] = node.abs_path
                except:
                    self.__dict__[name] = "/"
            else:
                # try:
                #     nn = self.tree[value].number
                # except:
                #     nn = -1
                # self.__dict__[name] = nn
                self.__dict__[name] = value
                # it's always a new iteration when you start via a path
                self.__new_iteration__ = True
        elif name == "__dbg__":
            # set all the nodes to debug
            self.__dict__[name] = value
            for n in self.__nodes__.values():
                n.__dbg__ = value
        elif name == "_external_trees":
            # Route through the metadata for backward compat
            if '_metadata' in self.__dict__:
                self.__dict__['_metadata']['external_trees'] = value
            else:
                # During __init__, _metadata may not exist yet
                self.__dict__[name] = value
        else:
            self.__dict__[name] = value

    # tree
    def __getattribute__(self, name):
        """magic method around object attribute access

        This method first attempts to access the objects inherent attributes and
        returns the value if one exists matching the passed name.

        If one is not found, then the node dictionary is checked, and that
        value returned.

        This allows access like:

            <LopperTree Object>.path_to_node

        To get the LopperNode at that path

        In practice, this is only of limited use, since many node paths are
        not valid python attribute names.

        Args:
           name: attribute name

        Returns:
           The attribute value, or AttributeError if it doesn't exist.
        """
        # try first as an attribute of the object, then, as an index into the
        # nodes by name (but since most names are not valid python member names,
        # it isn't all that useful. more useful are the __*item*__ routines.
        try:
            x = object.__getattribute__(self, name)
            return x
        except:
            try:
                # a common mistake is to leave a trailing / on a node
                # path. Drop it to make life easier.
                access_name = name.rstrip('/')
                return self.__nodes__[access_name]
            except:
                raise AttributeError(name)

    def __getitem__(self, key):
        """magic method for accessing LopperTree nodes like a dictionary

        Allow accessing of nodes as a dictionary:

            <Lopper Tree Object>[<node path>]

        This abstracts the storage of nodesand allows direct access by name,
        by number or by node regex.

        Either the string name of the node path, the node number, a LopperNode
        object, or a node path with a regex can be used to access a node.

        Note that on a regex search, the first match is returned. For multiple
        node returns, use the nodes() method.

        The standard KeyError exception is raised if the node is not valid for
        a tree

        Args:
            key: string, int or LopperNode

        Returns:
           LopperNode object or KeyError exception

        """
        # let the KeyError exception from an invalid key bubble back to the user.
        if type(key) == int:
            return self.__nnodes__[key]

        if isinstance( key, LopperNode ):
            return self.__nodes__[key.abs_path]

        try:
            # a common mistake is to leave a trailing / on a node
            # path. Drop it to make life easier.
            access_name = key
            if access_name != "/":
                # but if we rstrip just "/", we have nothing!
                access_name = key.rstrip('/')

            return self.__nodes__[access_name]
        except Exception as e:
            # is it a label :
            try:
                return self.__lnodes__[access_name]
            except Exception as e:
                # is it a regex ?
                # we tweak the key a bit, to make sure the regex is bounded.
                # avoid looking for "^/$" accross all nodes. It's a common
                # search and can't match anything but the root node
                regex = "^" + key + "$"
                if not regex == "^/$":
                    m = self.nodes( regex )
                    if m:
                        # we get the first match, if you want multiple matches
                        # call the "nodes()" method
                        return m[0]

                # nothing, let the exception bubble up
                raise e

    def __setitem__(self, key, val):
        """magic method for setting LopperTree nodes like a dictionary

        Allow setting of properties as a dictionary:

            <Lopper Tree Object>[<node name>] = <LopperNode Object>

               or

            <Lopper Tree Object>[<node number>] =  <LopperNode Object>

        During assignment of the node, access is created by name, number and
        phandle as appropriate

        Args:
            key: string or int
            val: LopperNode

        Returns:
            Nothing, raises TypeError on invalid parameters
        """

        if isinstance(val, LopperNode ):
            # we can try to assign
            if type(key) == int:
                self.__nnodes__[key] = val
            self._register_node(val)
        else:
            # thrown an exception, since this is not a valid
            # thing to assign.
            raise TypeError( "LopperNode was not passed as value" )

    def __contains__(self, item):
        """magic method for testing whether a tree holds a node

        Supports asking by path, or with the node itself

            if "/axi" in tree:
            if node in tree:

        Without this, "in" falls back to walking the tree and comparing each
        node it yields against the operand. A path never equals a node, so the
        question was answered False however the tree was shaped, and a caller
        guarding on it took the other branch every time.

        A node is held if the tree has that node at that path, rather than
        some other node that happens to share it.

        Args:
           item (str or LopperNode): path to look for, or node to look for

        Returns:
           Boolean: True if the tree holds it, False otherwise

        """
        if isinstance(item, str):
            return item in self.__nodes__

        node_path = getattr(item, "abs_path", None)
        if node_path is None:
            return False

        return self.__nodes__.get(node_path) is item

    def __delitem__(self, key):
        """magic method for removing a property from a tree dictionary style

        ** Not currently implemented **, overridden to prevent use

        Supports removing a node from a tree through "del"

            del <tree>[node]

        Args:
           key (LopperNode): node/index to remove

        Returns:
           Nothing

        """
        # not currently supported
        pass

    def phandle_exclude_add( self, *patterns ):
        """Exclude subtree(s) from the invalid_phandle audit.

        Adds one or more regex patterns to this tree's phandle_excludes. A node
        whose abs_path matches any of them is skipped by the invalid_phandle
        check (report_invalid_phandles / check_invalid_phandles), in addition to
        the static __phandle_exclude__ metadata list. This lets an assist opt a
        subtree it is deliberately leaving with dangling references -- e.g.
        /domains, kept for traceability after a domain prune -- out of the check
        without deleting it, the same way the CLI does with
        -W invalid_phandle=exclude:<pattern>.

        Patterns are matched with re.search against the node's abs_path, so
        '/domains' covers /domains and everything under it.

        Args:
           *patterns (str): regex pattern(s) to add. Duplicates are ignored.

        Returns:
           Nothing
        """
        for p in patterns:
            if p and p not in self.phandle_excludes:
                self.phandle_excludes.append( p )

    def warn( self, warnings, context_str = "", extra_info = None ):
        """issue a warning against the tree

        This method issues a warning (or error) against the tree as
        indicated by the caller.

        Before issuing the warning it is checked if the warning is
        enabled.

        "werror" is also checked to promote a warning to an error

        Args:
          warnings (list)      : a list of warning types to issue
          context_str (string) : extra context to add to the warning
                                 message

        Returns:
          Nothing
        """
        # was checking enabled ?
        if not self.__check__:
            return

        if self.warnings:
            for w in warnings:
                if w in self.warnings or "all" in self.warnings:
                    outstring = f"{w}: " + context_str
                    try:
                        count = self.warnings_issued[outstring]
                        self.warnings_issued[outstring] += 1
                    except:
                        self.warnings_issued[outstring] = 1
                        count = 0

                    if not count:
                        if self.werror:
                            lopper.log._error( outstring, also_exit=1 )
                        else:
                            lopper.log._warning( outstring )

                        if extra_info:
                            if self.__dbg__ > 1:
                                node_string=extra_info.print(as_string=True)
                                node_string="node:" + node_string
                                lopper.log._warning( node_string )

    def link_for_resolution( self, parent_tree ):
        """Resolve this tree's references against parent_tree, without overlaying.

        Registers parent_tree as an external tree so that phandle and label
        references in this tree which aren't satisfied locally resolve against
        parent_tree (see the trees_to_check list in the phandle resolver). This
        is the resolution half of overlay_of(), factored out so callers that
        need a *standalone* subtree copied out of a base — one whose
        cross-references must still resolve against that base, but whose output
        must remain a plain device tree rather than a dtc overlay — can get
        just that behavior.

        Unlike overlay_of(), this does NOT change self._type, does NOT register
        self as a child overlay of parent_tree, does NOT strip local phandle
        properties, and does NOT generate overlay fragments.

        Args:
            parent_tree (LopperTree): tree to resolve unresolved references against
        """
        if parent_tree not in self._metadata['external_trees']:
            self._metadata['external_trees'].append( parent_tree )

    def overlay_of( self, parent_tree, name=None, exclude_props=None, exclude_nodes=None ):
        """Make this tree an overlay of parent_tree

        Sets up this tree to be an overlay that extends parent_tree. The overlay
        will use parent_tree for phandle resolution and will be registered as a
        child tree of parent_tree for tracking purposes.

        Args:
            parent_tree (LopperTree): The base tree this overlays
            name (str, optional): Name for tracking in sdt.subtrees. If None,
                                  generates a name like 'overlay_1'
            exclude_props (list, optional): List of property names to remove from
                                           overlay (e.g., ['address-map', 'interrupt-map'])
            exclude_nodes (list, optional): List of node paths/patterns to remove
                                           from overlay
        """
        # we are becoming an overlay_of the passed tree
        self._type = "dts_overlay"

        # remove all phandle properties that might be printed
        phandles_to_delete = []
        for n in self:
            for p in n:
                if p.name == "phandle":
                    phandles_to_delete.append( n )

        for n in phandles_to_delete:
            del n.__props__['phandle']

        # store the parent tree, this is used for resolving
        # labels and phandles before printing (shared with link_for_resolution)
        self.link_for_resolution( parent_tree )

        # Set metadata for this overlay
        if name is None:
            name = f"overlay_{len(parent_tree._metadata.get('child_trees', [])) + 1}"

        self._metadata['type'] = 'overlay'
        self._metadata['name'] = name
        self._metadata['parent'] = parent_tree

        # Register with parent (for tracking, NOT resolution)
        if self not in parent_tree._metadata.get('child_trees', []):
            parent_tree._metadata['child_trees'].append(self)
            lopper.log._debug( f"Registered overlay '{name}' with parent tree" )

        # Auto-generate fragments for base tree properties that reference overlay nodes
        # This ensures cross-tree references remain valid when the overlay is applied
        # Done BEFORE filtering so exclude_props/exclude_nodes can filter fragment content too
        auto_fragments = parent_tree.fragment_add_for_refs(self, exclude_props=exclude_props)
        self._metadata['auto_fragments'] = auto_fragments
        if auto_fragments:
            lopper.log._debug( f"Auto-generated {len(auto_fragments)} fragment(s) for cross-tree references" )

        # Apply property filtering if requested (runs after fragment generation)
        if exclude_props:
            for node in self:
                for prop_name in exclude_props:
                    if prop_name in node.__props__:
                        del node.__props__[prop_name]
                        lopper.log._debug( f"Removed property '{prop_name}' from {node.abs_path}" )

        # Apply node filtering if requested (runs after fragment generation)
        if exclude_nodes:
            for pattern in exclude_nodes:
                for node in list(self.nodes(pattern)):
                    self.delete(node)
                    lopper.log._debug( f"Removed node {node.abs_path} matching pattern '{pattern}'" )

    def tree_refs( self, target_tree ):
        """Find properties in this tree that reference nodes in target_tree

        Scans all nodes in target_tree and uses each node's node_refs()
        method to find properties in this tree that reference them. This is
        useful for finding properties that will become invalid when target_tree
        nodes are extracted into an overlay.

        Args:
            target_tree (LopperTree): The tree containing nodes that might
                                      be referenced

        Returns:
            list of tuples: [(node, prop_name, companion_prop_name or None), ...]
                           where companion_prop_name is the associated -names
                           property if one exists (e.g., clock-names for clocks)
        """
        referencing_props = []

        # For each node in target_tree, find properties in self that reference it
        for target_node in target_tree:
            refs = target_node.node_refs(self)
            referencing_props.extend(refs)

        return referencing_props

    def fragment_create( self, source_node, property_names, include_companions=True ):
        """Create an overlay fragment node with only specified properties

        Creates an overlay fragment (a node using &label syntax) containing
        only the specified properties from the source node. This is used to
        create partial overlays where only certain properties need to override
        the base tree.

        Args:
            source_node (LopperNode): The node to extract properties from
            property_names (list): List of property names to include
            include_companions (bool): If True, automatically include companion
                                       -names properties (e.g., clock-names
                                       when clocks is specified)

        Returns:
            LopperNode: The created fragment node, or None if source_node has
                        no label or no properties were found

        Example:
            # Create fragment: &mmi_dc { clocks = <...>; clock-names = "..."; };
            fragment = tree.fragment_create(mmi_dc_node, ["clocks"])
        """
        if not source_node.label:
            lopper.log._warning(f"Node {source_node.abs_path} has no label, cannot create overlay fragment")
            return None

        # Expand property list to include companions
        all_props = set(property_names)
        if include_companions:
            for prop_name in property_names:
                companion = lopper.base.lopper_base.phandle_property_companion(prop_name)
                if companion:
                    all_props.add(companion)

        # Create fragment node with reference name
        fragment_name = "&" + source_node.label
        fragment = LopperNode(name=fragment_name)
        fragment.label = ""  # Fragment itself doesn't need a label

        props_added = 0
        for prop_name in all_props:
            try:
                prop = source_node[prop_name]
                if prop:
                    # Use deepcopy which handles property copying correctly
                    # (uses __dict__ assignment to avoid triggering resolution)
                    new_prop = copy.deepcopy(prop)
                    new_prop.node = fragment
                    fragment.__props__[prop_name] = new_prop
                    props_added += 1
            except (KeyError, TypeError):
                pass

        if props_added == 0:
            return None

        return fragment

    def fragment_add_for_refs( self, overlay_tree, exclude_props=None ):
        """Add overlay fragments for all cross-tree content needed by the overlay.

        Two sources of fragments are handled:

        1. Phandle cross-references: scans this tree for properties containing
           phandle references to nodes in overlay_tree.  For each such property,
           creates a fragment with that property (and its companion -names property
           if applicable).  This ensures properties referencing extracted PL nodes
           remain valid when the overlay is applied.

        2. User overlay subtrees: walks self._metadata['overlay_subtrees'], which
           holds clean LopperNode objects produced when lopper core compiled each
           -i overlay file.  Each node's full set of overlay-specified props and
           children is emitted as a &label fragment.

        Dangling Phandle Handling (source 1):
            After nodes are extracted to an overlay, the base tree may contain
            properties with phandle references to those (now missing) nodes.
            This function does NOT remove those properties from the base tree.
            Instead, Lopper's write-time strict mode drops properties containing
            invalid phandle references, so the property ends up only in the
            overlay fragment.

        Args:
            overlay_tree (LopperTree): The overlay tree to add fragments to.
                                       Modified in place.
            exclude_props (list, optional): Property names to skip when building
                                            fragments. Prevents empty fragment
                                            shells when a fragment would contain
                                            only excluded properties.

        Returns:
            list: Fragment nodes added to overlay_tree.
        """
        exclude_set = set(exclude_props) if exclude_props else set()
        fragments_added = []
        # overlay name -> [(real path of the fragment's target, fragment)],
        # for the local fixup pass once every fragment exists
        emitted = {}

        # --- source 1: phandle cross-references ---
        referencing = self.tree_refs(overlay_tree)

        node_props = {}
        for node, prop_name, companion in referencing:
            if prop_name in exclude_set:
                continue
            key = node.abs_path
            if key not in node_props:
                node_props[key] = {'node': node, 'props': set()}
            node_props[key]['props'].add(prop_name)
            if companion and companion not in exclude_set:
                node_props[key]['props'].add(companion)

        for path, info in node_props.items():
            node = info['node']
            props = list(info['props'])
            try:
                fragment = self.fragment_create(node, props)
                if fragment:
                    overlay_tree.add(fragment)
                    fragments_added.append(fragment)
                    lopper.log._info(f"Added overlay fragment for {node.label} with properties: {props}")
            except Exception as e:
                lopper.log._warning(f"Failed to create overlay fragment for {node.abs_path}: {e}")

        # --- source 2: user overlay subtrees (-i files) ---
        subtrees = self._metadata.get('overlay_subtrees', {})
        for stem, nodes in subtrees.items():
            # Writing an overlay out beside this tree's content is a form of
            # applying it: both end up in one file, and a number means one
            # thing there. The overlay was compiled on its own and numbered
            # from 1, as this tree did, so shift it clear before anything is
            # transcribed. Per overlay and in order, so several of them clear
            # each other as well as the base.
            self.apply_potential_overlay( stem )

            for ov_node in nodes:
                if not ov_node.label:
                    lopper.log._warning(f"overlay subtree node {ov_node.abs_path} has no label, skipping")
                    continue

                fragment_name = f"&{ov_node.label}"
                fragment = LopperNode(name=fragment_name)
                fragment.label = ""

                for prop in ov_node.__props__.values():
                    if prop.name in exclude_set:
                        continue
                    new_prop = copy.deepcopy(prop)
                    new_prop.node = fragment
                    fragment.__props__[prop.name] = new_prop

                for child in ov_node.child_nodes.values():
                    fragment.add(copy.deepcopy(child))

                # Bind the dtc placeholders before the fragment is emitted.
                #
                # A reference leaving the overlay is compiled to 0xffffffff
                # with the label recorded in __fixups__, because dtc compiled
                # the overlay without a base to resolve against.  Nothing
                # resolves that on this path: _resolve_overlay_fixups() runs
                # when an overlay is *merged*, and this one is transcribed
                # into a fragment instead, so the placeholder reached the
                # output and the property was dropped for not resolving.
                #
                # Here is the right moment for it.  self is the base tree and
                # it is final -- resolving any earlier risks binding to a node
                # an assist later prunes.  Only the value needs setting: the
                # emitted form comes from dereferencing it, and overlay_of()
                # has already registered the base as an external tree, so the
                # target is reachable and the reference is written as its
                # label rather than a bare number.
                self._bind_fragment_fixups(stem, fragment, overlay_tree,
                                           frag_label=ov_node.label)

                # A fragment for this target may already be here. An assist
                # contributes its own &label fragments to the overlay tree
                # before overlay_of() runs -- one that moves a block of
                # hardware out of the base and into an overlay will name the
                # same node an author does -- so a user overlay naming that
                # node is the second one to arrive.
                #
                # tree.add() takes the children of a node that collides and
                # discards its properties, so the subtree an author wrote
                # lands and the properties they wrote on the target itself
                # do not. Carry them over by hand rather than merging in the
                # tree: this is the one place that knows the second node is
                # a user overlay contributing to a target, and what that
                # should mean. Changing add() would decide it for every
                # caller.
                existing = overlay_tree.__nodes__.get( "/" + fragment_name )

                if existing is None:
                    overlay_tree.add(fragment)
                else:
                    # Two sources want this fragment. A base node whose
                    # property referenced something the overlay took is
                    # emitted as a fragment to repair that reference, and a
                    # user overlay naming the same node arrives second.
                    #
                    # tree.add() has no notion of contributing to a node
                    # that is already there: it takes the children and
                    # discards the properties with a debug line, so the
                    # subtree an author wrote lands and what they wrote on
                    # the target itself does not.
                    #
                    # Merge instead, which is what applying this fragment on
                    # top of the other one means and is already written:
                    # properties replace, children merge, children with no
                    # counterpart stay. Say when a property is replaced --
                    # the displaced value was computed from the hardware
                    # description, and losing it silently is how this went
                    # unnoticed.
                    for prop_name in fragment.__props__:
                        if prop_name in existing.__props__:
                            lopper.log._warning(
                                f"overlay '{stem}': '{prop_name}' on "
                                f"&{ov_node.label} replaces the value already "
                                f"in the overlay" )

                    _merge_node_into_tree( overlay_tree, fragment )
                    fragment = existing

                fragments_added.append(fragment)
                emitted.setdefault(stem, []).append((ov_node.abs_path, fragment))
                lopper.log._info(f"Added user overlay fragment '&{ov_node.label}' from '{stem}'")

        # Internal references last, once every fragment exists: one can cross
        # from one fragment to another, and the target's fragment may not have
        # been built when the holder's was.

        # Internal references last, once every fragment exists: one can cross
        # from one fragment to another, and the target's fragment may not have
        # been built when the holder's was.
        self._bind_fragment_local_fixups(emitted)

        return fragments_added

    def _bind_fragment_local_fixups( self, emitted ):
        """Rebind an overlay's internal references across its emitted fragments

        __local_fixups__ records a reference from one overlay node to another
        by position, and the cell still holds the number dtc gave the target
        when the overlay was compiled on its own. That number means nothing
        here: the overlay has been shifted clear of this tree, and before the
        shift it was worse than meaningless, since it could name an unrelated
        node of ours and be written out as a reference to it.

        We recorded these as paths rather than values precisely so they can be
        rebound to whatever the target ends up with, which is why this has to
        run after apply_potential_overlay() and never before.

        Args:
            emitted (dict): overlay name -> [(real path of the fragment's
                            target, fragment node)], for the fragments just
                            written
        """
        for stem, frags in emitted.items():
            fixups = self._metadata.get( 'overlay_local_fixups', {} ).get( stem )
            if not fixups:
                continue

            # One flat index of this overlay's emitted nodes by real path.
            # A fragment's own nodes still carry dtc's /fragment@N/... paths
            # below the first level, so the real path is rebuilt from the
            # fragment's target downwards rather than read off the node.
            index = {}

            def _record( node, real ):
                index[real] = node
                for child in node.child_nodes.values():
                    _record( child, real.rstrip( "/" ) + "/" + child.name )

            for root_real, frag in frags:
                _record( frag, root_real )

            for holder_path, prop_name, byte_offset, target_path in fixups:
                try:
                    holder = index.get( holder_path )
                    if holder is None or prop_name not in holder.__props__:
                        continue

                    target = index.get( target_path )
                    if target is None or not target.phandle or target.phandle < 0:
                        lopper.log._warning(
                            f"overlay local fixup: target '{target_path}' was not "
                            f"found among the emitted fragments, reference left "
                            f"unresolved" )
                        continue

                    prop = holder.__props__[prop_name]
                    val = list( prop.__dict__.get( 'value', [] ) )
                    idx = int( byte_offset ) // 4
                    if idx < len( val ):
                        val[idx] = target.phandle
                        prop.__dict__['value'] = val
                        try:
                            prop.resolve()
                        except Exception:
                            pass
                except Exception as e:
                    lopper.log._warning( f"overlay local fixup {holder_path}: {e}" )

    def _bind_fragment_fixups( self, stem, fragment, overlay_tree=None,
                               frag_label=None ):
        """Patch dtc phandle placeholders in a fragment about to be emitted.

        The overlay's __fixups__ were recorded as (fragment_label,
        relative_path, prop_name, byte_offset), keyed by the label of the node
        the reference points at.  Resolve each against self -- the base tree,
        which is final at emit time -- and write the phandle into the copied
        property, so the reference is emitted rather than dropped.

        This is the transcription counterpart of _resolve_overlay_fixups(),
        which serves the merge path.  It stays separate because the two halves
        live in different trees here: the target is in self, while the node
        holding the property exists only in the fragment being built.

        An overlay holds the fixups for every fragment in its file, and a
        fixup's path is recorded relative to its own fragment root rather than
        as an absolute one, so that a later rename or move of the target is
        picked up automatically.  Two fragments with the same internal shape --
        two instances of one IP, each wired to its own sink -- therefore record
        the same relative path, and matching on that alone would write both
        fixups into both fragments.  The fragment each one belongs to is
        recorded alongside it, and dtc guarantees labels are unique within a
        compilation unit, so that is what separates them.

        Args:
            stem (string): overlay name the fixups were registered under
            fragment (LopperNode): the fragment node, children already copied
            overlay_tree (LopperTree,optional): searched for targets before self
            frag_label (string,optional): label of this fragment's target node.
                                          Fixups recorded against a different
                                          fragment are skipped when it is given
        """
        fixups = self._metadata.get('overlay_fixups', {}).get(stem)
        if not fixups:
            return

        # index the fragment's nodes by their path below the fragment root, so
        # a fixup's relative_path can be looked up directly
        by_rel = {}
        def _index( node, rel ):
            by_rel[rel] = node
            for child in node.child_nodes.values():
                _index( child, rel + "/" + child.name )
        _index( fragment, "" )

        # Look in the overlay first.  An overlay usually references something
        # alongside it rather than in the base: this assist has just extracted
        # the PL subtree into overlay_tree, so a reference to a PL node finds
        # its target there and not in what is left of the base.
        search = [ t for t in (overlay_tree, self) if t is not None ]

        for label, refs in fixups.items():
            target = None
            owner = None
            for tree in search:
                found = tree.lnodes( label, exact=True )
                if found:
                    target, owner = found[0], tree
                    break

            if target is None:
                lopper.log._warning(
                    f"overlay fixup: '{label}' was not found in the overlay or "
                    f"the base tree, reference left unresolved" )
                continue

            if not target.phandle or target.phandle < 0:
                # Referenced only by the overlay, so dtc never gave it one.
                # It has to be distinct across both trees rather than just the
                # one the target sits in, since each numbered its phandles
                # without knowing about the other.
                others = [ t for t in search if t is not owner ]
                new_phandle = owner.phandle_gen( also=others )

                # The fragment is not in a tree yet -- it is added once this
                # returns -- so the phandles it carries are in neither index
                # and phandle_gen() cannot see them. They are the ones most
                # likely to collide, being numbered from 1 by the standalone
                # overlay compile, so step over them explicitly.
                for node in fragment.subnodes():
                    if node.phandle and node.phandle >= new_phandle:
                        new_phandle = node.phandle + 1

                target.phandle = new_phandle

            for ref in refs:
                try:
                    ref_frag_label, relative_path, prop_name, byte_offset = ref
                    if frag_label and ref_frag_label != frag_label:
                        # belongs to a different fragment of the same overlay
                        continue
                    holder = by_rel.get( relative_path )
                    if holder is None or prop_name not in holder.__props__:
                        continue

                    prop = holder.__props__[prop_name]
                    val = list( prop.__dict__.get( 'value', [] ) )
                    idx = int( byte_offset ) // 4
                    if idx < len(val):
                        val[idx] = target.phandle
                        prop.__dict__['value'] = val
                        try:
                            prop.resolve()
                        except Exception:
                            pass
                except Exception as e:
                    lopper.log._warning( f"overlay fixup {ref}: {e}" )

    def tree_refs( self, target_tree ):
        """Find properties in this tree that reference nodes in target_tree

        Scans all nodes in target_tree and uses each node's node_refs()
        method to find properties in this tree that reference them. This is
        useful for finding properties that will become invalid when target_tree
        nodes are extracted into an overlay.

        Args:
            target_tree (LopperTree): The tree containing nodes that might
                                      be referenced

        Returns:
            list of tuples: [(node, prop_name, companion_prop_name or None), ...]
                           where companion_prop_name is the associated -names
                           property if one exists (e.g., clock-names for clocks)
        """
        referencing_props = []

        # For each node in target_tree, find properties in self that reference it
        for target_node in target_tree:
            refs = target_node.node_refs(self)
            referencing_props.extend(refs)

        return referencing_props

    def fragment_create( self, source_node, property_names, include_companions=True ):
        """Create an overlay fragment node with only specified properties

        Creates an overlay fragment (a node using &label syntax) containing
        only the specified properties from the source node. This is used to
        create partial overlays where only certain properties need to override
        the base tree.

        Args:
            source_node (LopperNode): The node to extract properties from
            property_names (list): List of property names to include
            include_companions (bool): If True, automatically include companion
                                       -names properties (e.g., clock-names
                                       when clocks is specified)

        Returns:
            LopperNode: The created fragment node, or None if source_node has
                        no label or no properties were found

        Example:
            # Create fragment: &mmi_dc { clocks = <...>; clock-names = "..."; };
            fragment = tree.fragment_create(mmi_dc_node, ["clocks"])
        """
        if not source_node.label:
            lopper.log._warning(f"Node {source_node.abs_path} has no label, cannot create overlay fragment")
            return None

        # Expand property list to include companions
        all_props = set(property_names)
        if include_companions:
            for prop_name in property_names:
                companion = lopper.base.lopper_base.phandle_property_companion(prop_name)
                if companion:
                    all_props.add(companion)

        # Create fragment node with reference name
        fragment_name = "&" + source_node.label
        fragment = LopperNode(name=fragment_name)
        fragment.label = ""  # Fragment itself doesn't need a label

        props_added = 0
        for prop_name in all_props:
            try:
                prop = source_node[prop_name]
                if prop:
                    # Use deepcopy which handles property copying correctly
                    # (uses __dict__ assignment to avoid triggering resolution)
                    new_prop = copy.deepcopy(prop)
                    new_prop.node = fragment
                    fragment.__props__[prop_name] = new_prop
                    props_added += 1
            except (KeyError, TypeError):
                pass

        if props_added == 0:
            return None

        return fragment

    def phandles( self ):
        """Utility function to get the active phandles in the tree

        Args:
           None

        Returns:
           list (numbers): list of in use phandles in the tree

        """
        return list(self.__pnodes__.keys())

    def apply_potential_overlay( self, name ):
        """Shift a held overlay's phandles clear of this tree, without merging

        A standalone overlay compile numbers its phandles from 1, exactly as
        this tree did, so the two have handed the same numbers to different
        nodes. libfdt settles that at fdt_overlay_apply() time by shifting
        every phandle in the overlay past the base's maximum before anything
        is merged, which makes a clash arithmetically impossible rather than
        something to detect and repair.

        This is that step on its own. The overlay is renumbered and this
        tree's mark is raised past it, but nothing is merged and this tree is
        not modified. An overlay may still be written out separately as its
        own source afterwards -- that is a form of apply rather than a
        different operation, and it is where an unshifted overlay does its
        damage: a base property holding a number the overlay also uses
        resolves to the overlay's node and is written as a reference to it.

        The shift accumulates. Each call takes its delta from the mark the
        last one raised, so a second overlay clears this tree *and* the first
        overlay, which is what libfdt gets by applying them in sequence.

        Renumbering is in place. Nothing is lost by it -- a phandle number
        carries no meaning beyond being distinct within its tree -- so an
        overlay can be shifted again later if it is applied somewhere else.

        The overlay's own internal references still hold their original
        numbers in the property cells. Those are rebound by path rather than
        by value, so they pick up whatever the target ends up with, which
        means resolution has to run after this and never before.

        What this deliberately does not do is publish the overlay's symbols.
        libfdt's last apply step folds an applied overlay's __symbols__ into
        the base so later overlays can reference them, but that is a
        consequence of really applying: the base gained the nodes. Nothing is
        applied here and the base is untouched, so an overlay referencing a
        label defined in another overlay does not resolve. dtc has no cross
        overlay notion when compiling either -- that resolution only exists
        at apply time against a live base -- so there is nothing to carry
        over when overlays are written out as source.

        Args:
           name (string): overlay name (stem), as registered

        Returns:
           int: the delta applied, 0 if there was nothing to shift
        """
        nodes = self._metadata.get( 'overlay_subtrees', {} ).get( name )
        if not nodes:
            return 0

        delta = getattr( self, '__phandle_watermark__', 0 )
        if self.__pnodes__:
            delta = max( delta, max( self.__pnodes__.keys() ) )

        if delta <= 0:
            return 0

        highest = 0

        def _shift( node ):
            nonlocal highest
            if node.phandle and node.phandle > 0:
                node.phandle = node.phandle + delta
                highest = max( highest, node.phandle )
            for child in node.child_nodes.values():
                _shift( child )

        for n in nodes:
            _shift( n )

        self._phandle_seen( highest )

        lopper.log._debug( f"overlay '{name}': phandles shifted by {delta}" )

        return delta

    def _phandle_seen( self, phandle ):
        """Record that this tree has carried this phandle number.

        Called wherever __pnodes__ gains an entry, so the allocator's mark
        covers every number the tree has ever held rather than only the ones
        it minted itself. A phandle that arrived from dtc or was loaded from
        a dtb has to retire exactly as one from phandle_gen() does -- the
        reference left behind when its node is deleted does not care where
        the number originally came from.

        Args:
           phandle (int): the number now in use
        """
        try:
            if phandle and phandle > getattr( self, '__phandle_watermark__', 0 ):
                self.__phandle_watermark__ = phandle
        except Exception:
            pass

    def phandle_gen( self, also=None ):
        """Generate a phandle for use in a node

        Creates a unique phandle for a node. This is basic tracking and is
        used since fdt_find_max_phandle is not fully exposed, and removes
        a binding to libfdt.

        Unique within this tree by default, which is all a phandle has to be
        while it stays here. A node that will be referenced from somewhere
        else needs more than that: a tree compiled on its own starts numbering
        from 1, so two trees brought together have numbered the same phandles
        independently, and one minted from either alone collides with the
        other. Pass the trees it has to be distinct from as `also`.

        Args:
           also (list of LopperTree, optional): further trees the result must
                                                not collide with

        Returns:
           phandle number

        """
        trees = [ self ] + list( also or [] )

        highest_phandle = 0
        # (see _phandle_seen() for how the watermark is maintained)
        for tree in trees:
            pnodes = getattr( tree, '__pnodes__', None )
            if pnodes:
                highest_phandle = max( highest_phandle, max( pnodes.keys() ) )
            # A number that has been handed out before must not come back,
            # even once the node holding it is gone. __pnodes__ only knows
            # what is live, so deleting the highest numbered node lowers that
            # maximum and the next allocation lands exactly on the number it
            # just freed. Properties elsewhere are still holding it: deleting
            # a node does not rewrite the references to it, so such a
            # reference is left pointing at a bare integer. While that integer
            # resolves to nothing the reference is dangling, and write time
            # strict mode drops it, which is the visible failure we want.
            # Reissue the number and it silently resolves again, to whatever
            # unrelated node now holds it.

            highest_phandle = max( highest_phandle,
                                   getattr( tree, '__phandle_watermark__', 0 ) )

        ret_phandle = highest_phandle + 1
        if ret_phandle == 0:
            _warning( "phandle of 0 (invalid) was generated, tree may be corrupted" )
            ret_phandle = ret_phandle + 1

        # Record against every tree the caller asked this to be distinct from,
        # since the number is now spoken for across all of them regardless of
        # which one the node ends up in.
        for tree in trees:
            try:
                if ret_phandle > getattr( tree, '__phandle_watermark__', 0 ):
                    tree.__phandle_watermark__ = ret_phandle
            except Exception:
                pass

        return ret_phandle

    def ref_all( self, starting_node, parent_nodes=False ):
        """Increment the refcount for a node and its subnodes (and optionally parents)

        Creates a reference to a node and its subnodes.

        If parent_nodes is set to True, parent nodes will be also referenced.

        Args:
           starting_node (LopperNode): node to reference
           parent_nodes (boolean,optional): flag to indicate if parent nodes
                                            should be referenced

        Returns:
           Nothing

        """
        if parent_nodes:
            refd_nodes = starting_node.resolve_all_refs( [".*"] )
        else:
            refd_nodes = []

        subnodes_to_ref = starting_node.subnodes()

        nodes_to_ref = []
        for n in refd_nodes + subnodes_to_ref:
            if n not in nodes_to_ref:
                nodes_to_ref.append(n)

        for n in nodes_to_ref:
            n.ref = 1


    def ref( self, value, node_regex = None ):
        """Tree wide setting of a refcount

        Sets a refcount for all nodes in the tree, or a regex contained set
        of nodes.

        Calling this routine with zero, is a treewide reset of all refcounts.

        If a regex is passed, only matching nodes will be set/cleared.

        Args:
           value (int): refcount value by which to increment
           node_regex (string,optional): node path regex to restrict scope of
                                         refcount operations

        Returns:
           Nothing

        """
        if node_regex:
            nodes = self.nodes( node_regex )
        else:
            nodes = self.__nodes__.values()

        for n in nodes:
            n.ref = value

    def refd( self, node_regex="" ):
        """Get a list of referenced nodes

        When refcounting is enabled, this routine returns the list of nodes
        that have been referenced.

        We use the name, rather than the offset, since the offset can change if
        something is deleted from the tree. But we need to use the full path so
        we can find it later.

        Args:
           node_regex: limit returned nodes to those that match the regex, which
                       is applied to the path of the nodes.

        Returns:
           list (strings): list of referenced nodes, or [] if there are no referenced nodes

        """
        rnodes = []
        for n in self:
            if n.ref > 0:
                rnodes.append(n)

        if node_regex:
            ret_nodes = []
            for n in rnodes:
                if re.search( node_regex, n.abs_path ):
                    ret_nodes.append( n )
        else:
            ret_nodes = rnodes

        return ret_nodes


    def export(self, start_path = "/" ):
        """Export a tree to a dictionary

        This routine takes a LopperTree, and exports the nodes and properties
        to a dictionary.

        Args:
            start_path (String,optional): the starting path for export

        Returns:
             dictionary
        """
        lopper.log._debug( f"tree export start: {start_path}" )

        try:
            # tree export to a nested dictionary!
            start_node = self[start_path]
        except:
            return {}

        subnodes = start_node.subnodes( 0, 1 )

        # we'll loop forever if we leave ourself in the subnodes
        subnodes.remove( start_node )

        dct = start_node.export()

        for i,n in enumerate(subnodes):
            # node_dct = self.export(n)
            # dct[node_dct['__path__']] = node_dct
            nd = self.export(n.abs_path)
            if nd:
                dct[n.abs_path] = nd
            else:
                # keep me. This was causing an exception
                lopper.log._warning( f"node with no properties (tree corruption?): {n.abs_path}" )

        if start_path == "/":
            if self.__memreserve__:
                lopper.log._debug( f"tree export: memreserve for tree: {self}" )
                dct["/memreserve"] = { '__fdt_number__' : -1,
                                       '__fdt_name__' : "memreserve",
                                       '__fdt_phandle__' : -1,
                                       '__path__' : "/memreserve",
                                       '__memreserve__' : self.__memreserve__
                                     }

        return dct

    def print(self, output = None):
        """print the contents of a tree

        Outputs the tree to the passed output stream, if not passed the tree's
        output stream is used. If the tree has no output stream, stdout is the
        final fallback.

        Args:
           output (optional,output stream).

        Returns:
           Nothing

        """
        if not output:
            try:
                output = self.output
            except:
                output = sys.stdout
        else:
            # confirm if output is an iostream
            try:
                if type( output ) == str:
                    output = open( output, "w")
                else:
                    output = open( output.name, "w")

                if not output:
                    lopper.log._warning( f"{output} is not writable" )
                    return

            except (UnicodeDecodeError, AttributeError) as e:
                lopper.log._warning( f"{output} is not a writable {e}" )
                return

        # Re-resolve all properties before output so that any tree transformations
        # (e.g., node deletions by assists) are reflected in property string values.
        # Without this, cached string_val entries for properties like address-map may
        # still reference deleted nodes, causing stale phandle records in the output.
        if self.strict:
            # Pass A: drop dangling path-ref properties.
            # Any string property whose value is an absolute node path that no longer
            # exists in the tree is removed (e.g. stale /aliases entries after
            # domain_access filters out a node).
            try:
                aliases_node = self["/aliases"]
            except Exception:
                aliases_node = None

            # Only properties whose *type* resolves to path-ref are eligible for
            # pruning. A value starting with '/' is path-ref ONLY when the property
            # name isn't already typed as something else (string / alias-ref /
            # boolean) — mirror the schema resolver's name-based exclusions
            # (lopper/schema learned.py _determine_property_type) so we never drop
            # e.g. bootargs ("/dev/mmcblk0 ...") or a label that starts with '/'.
            non_path_ref_names = self._non_path_ref_names()

            for n in self:
                props_to_delete = []
                for p in n:
                    raw = self._prop_path_ref_value( p.name, p.value, non_path_ref_names )
                    if raw is None:
                        continue
                    try:
                        self[raw]
                    except Exception:
                        props_to_delete.append(p)
                        lopper.log._warning(
                            f"strict: dropping dangling path-ref "
                            f"'{n.abs_path}/{p.name}' -> '{raw}' (node gone)")
                for p in props_to_delete:
                    n - p

            # Pass B: drop dangling alias-ref properties.
            # Properties like stdout-path reference an alias name; if that alias was
            # removed in pass A (or never existed), the property is also stale.
            # Only check properties explicitly registered as alias-ref to avoid false
            # positives from generic string properties whose values look like identifiers.
            if aliases_node is not None:
                try:
                    alias_ref_props = set(
                        lopper.schema.PROPERTY_TYPE_HINTS.get('alias_ref_properties', [])
                    )
                except Exception:
                    alias_ref_props = {'stdout-path', 'linux,stdout-path'}
                for n in self:
                    props_to_delete = []
                    for p in n:
                        if p.name not in alias_ref_props:
                            continue
                        val = p.value
                        if not isinstance(val, list) or len(val) != 1 or not isinstance(val[0], str):
                            continue
                        raw = val[0].strip().strip('"')
                        alias_name = raw.split(':')[0]
                        if alias_name and aliases_node.propval(alias_name) == ['']:
                            props_to_delete.append(p)
                            lopper.log._warning(
                                f"strict: dropping dangling alias-ref "
                                f"'{n.abs_path}/{p.name}' -> alias '{alias_name}' "
                                f"(no longer in /aliases)")
                    for p in props_to_delete:
                        n - p

            for n in self:
                for p in n:
                    p.resolve()

        self["/"].print( output )

        # Comments written at the top level of the source come last. They were
        # parked in a holder node to get them through the compile, since a
        # property is legal there and a bare comment is not; the holder itself is
        # never emitted, only what it carries.
        #
        # Known and accepted: comments scattered between several top-level blocks
        # all arrive here together, in the order they were written, rather than
        # back at the blocks they sat beside. Those blocks do not survive into the
        # output -- a '&label { }' is merged into the node it names -- so the
        # position they had has nowhere to be restored to.
        try:
            holder = self[LOPPER_COMMENT_HOLDER_PATH]
        except Exception:
            holder = None

        if holder is not None:
            # Written out directly rather than through the property printer: that
            # indents to the depth of the node holding the property, and these
            # belong at the top level, outside everything, where the author put
            # them. The text is the comment, delimiters and all.
            for p in holder:
                for chunk in p.value:
                    if isinstance(chunk, (bytes, bytearray)):
                        chunk = chunk.decode( "utf-8", errors="replace" )
                    print( chunk, file=output, flush=True )

    def resolve( self, check=False ):
        """resolve a tree

        Iterates all the nodes in a tree, and then the properties, making
        sure that everyting is fully resolved.

        Args:
           check (boolean,optional): flag indicating if the tree should be checked

        Returns:
           Nothing
        """

        # Maintained whenever the tree carries the node, not only when symbol
        # generation was asked for. A tree compiled with dtc -@ arrives with
        # /__symbols__ already in it, and its entries are label -> path
        # strings: a move or a rename changes the path while leaving the label
        # alone, so an entry that is not rewritten goes on naming a path that
        # nothing occupies. Keeping it current is the tree's bookkeeping, not
        # something each caller that moves a node should have to remember.
        if self.__symbols__ or "/__symbols__" in self.__nodes__:
            try:
                symbol_node = self['/__symbols__']

                # Drop the entries whose node is gone, and only those. A move
                # or a rename needs nothing here: the node rewrites its own
                # entry to the path it now holds as it resolves. Deletion is
                # the case that cannot be handled that way, because there is
                # no longer a node to do the rewriting.
                #
                # Emptying the whole table instead would be simpler, and was
                # what this did, but it assumes every entry can be put back.
                # The rebuild reads node.label, and a tree whose labels live
                # only here -- anything loaded from a dtb, where dtc records
                # them in this node and not on the nodes -- has none to read.
                # Those entries would be cleared with nothing able to restore
                # them, taking the table with them.
                for prop in list( symbol_node.__props__.values() ):
                    try:
                        path = prop.value[0] if isinstance( prop.value, list ) \
                               else prop.value
                        if isinstance( path, str ) and path not in self.__nodes__:
                            del symbol_node.__props__[prop.name]
                    except Exception:
                        continue
            except:
                pass

        # if check is set to true, we'll throw warnings/errors
        # during the resolution process
        self.__check__ = check

        # walk each node, and individually resolve
        for n in self:
            n.resolve()
            # n.resolve() also resolves properties, so we can
            # eventually drop this properties iteration after
            # some extensive testing
            for p in n:
                p.resolve()

        # the alias lookup is resolved against the tree, so it has to be
        # rebuilt here or alias_node() keeps reporting nodes that are gone
        self._alias_refresh()

        # Check for invalid phandle references if warning is enabled
        # This fires regardless of --permissive since user explicitly requested it
        if "invalid_phandle" in self.warnings or "all" in self.warnings:
            lopper.audit.report_invalid_phandles(self, werror=self.werror)

        # Check for duplicate phandle values if warning is enabled
        # This is done lazily here rather than on every phandle assignment for performance
        if "duplicate_phandle" in self.warnings or "all" in self.warnings:
            lopper.audit.report_duplicate_phandles(self, werror=self.werror)

        self.__check__ = False


    def sync( self, fdt = None, only_if_required = False, follow_renames = False ):
        """Sync a tree to a backing FDT

        This routine walks the FDT, and sync's changes from any LopperTree nodes
        into the backing store.

        Once complete, all nodes are resolved() to ensure their attributes reflect
        the FDT status.

        Args:
           fdt (FDT,optional): the flattended device tree to sync to. If it isn't
                               passed, the stored FDT is use for sync.
           only_if_required(boolean,optional): flag to indicate that we should only
                                               sync if something is dirty
           follow_renames(boolean,optional): if True, follow path references to
                                             nodes renamed in place during this
                                             sync (same-parent leaf changes),
                                             rewriting /aliases, chosen, and other
                                             path-ref values to the new path.
                                             Default False preserves prior
                                             behavior. Moves are never followed.

        Returns:
           Nothing

        """

        if only_if_required:
            if not self.__must_sync__:
                lopper.log._debug( f"not syncing, since __must_sync__ is not set" )
                return


        lopper.log._debug( f"[{fdt}]: tree sync start: {self}" )

        #
        # This triggers the "load" operation on the entire tree. That block
        # of code is responsible for fixing up paths, looking for renames,
        # etc.
        #
        # Note: this no longer writes to the FDT, that should be done by the
        #       Lopper.sync() call.
        #
        new_dct = self.export()

        # If asked, capture in-place renames so we can follow path references to
        # the renamed nodes after the reload. At this point __nodes__ is still
        # keyed by the OLD paths while each node's abs_path already holds the NEW
        # path (export() adjusted it). The dirname-equality gate admits only
        # same-parent leaf renames and excludes every move (and the descendants
        # of a move), whose references deliberately do not follow.
        rename_map = None
        if follow_renames:
            rename_map = {
                old_p: node.abs_path
                for old_p, node in self.__nodes__.items()
                if old_p != node.abs_path
                and os.path.dirname( old_p ) == os.path.dirname( node.abs_path )
            }

        self.load( new_dct )

        # Apply the rewrites AFTER load() so they land on the reloaded tree
        # (load() would otherwise overwrite edits made before it). Longest old
        # path first so nested renames rewrite correctly.
        if rename_map:
            for old_p in sorted( rename_map, key=len, reverse=True ):
                self.update_path_refs( old_p, rename_map[old_p] )

        lopper.log._debug( f"[{fdt}]: tree sync end: {self}" )

        # resolve and details that may have changed from the sync
        self.__must_sync__ = False


    # in case someone wants to do "tree" - "node"
    def __sub__( self, other ):
        """magic method for removing a node from a tree

        Supports removing a node from a tree through "-"

            tree - <LopperNode object>

        Args:
           other (LopperNode): Node to remove

        Returns:
           LopperTree: returns self

        """
        if not isinstance( other, LopperNode ):
            return self

        self.delete( other )

        return self

    def delete( self, node, delete_from_parent = True, force=False ):
        """delete a node from a tree

        If a node is resolved and syncd to the FDT, this routine deletes it
        from the FDT and the LopperTree structure.

        Args:
           node (int or LopperNode): the node to delete
           delete_fom_parent (bool): flag indicating if the node should be
                                     removed from the parent node.
           force (bool): force deletion even if node is not resolved

        Returns:
           Boolean: True if deleted, False otherwise. KeyError if node is not found

        """
        n = node
        # not a great idea to delete by number, but we support it as
        # a transitional step
        if type(node) == int:
            # let any exceptions bubble back up
            n = self.__nnodes__[node]

        if force:
            n.__nstate__ = "resolved"

        lopper.log._debug( f"{self} attempting to delete [{[n]}] node {n.abs_path}, state: {n.__nstate__}" )
        if n.__nstate__ == "resolved" and self.__must_sync__ == False:
            lopper.log._debug( f"{self} deleting [{[n]}] node {n.abs_path}" )

            if n.child_nodes:
                for cn_path,cn in list(n.child_nodes.items()):
                    self.delete( cn, False, force=force )

            self._unregister_node( n )

            # snip the link if we are the first call, otherwise, the
            # recursive call above, will clear the delete flag. Otherwise, we
            # can't snip a node + subnodes and maintain them for another
            # location in the tree.

            # but the dictionary deletes above will ensure that the subnodes
            # are not accessibly directly fom the main tree dictionaries and
            # are hence still fundamentally deleted. As does the flagging as
            # state "deleted" below
            if n.parent and delete_from_parent:
                try:
                    ### we could try and iterate and check for object identity vs using the path here.
                    del n.parent.child_nodes[n.abs_path]
                except Exception as e:
                    lopper.log._warning( f"tree inconsistency. could not delete {n.abs_path} from {n.parent.abs_path}" )
                    lopper.log._warning( f"   parent child nodes: {n.parent.child_nodes}" )
                    for pp,cn in n.parent.child_nodes.items():
                        lopper.log._warning( f"       checking ids: {id(cn)} vs {id(n)}" )

            n.__nstate__ = "deleted"
            n.__modified__ = True

        return False

    def __add__( self, other ):
        """magic method for adding a node to a tree

        Supports adding a node to a tree through "+"

            tree + <LopperNode object>

        Args:
           other (LopperNode): node to add

        Returns:
           LopperTree: returns self, Exception on invalid input

        """
        if not isinstance( other, LopperNode ):
            raise Exception( "LopperNode was not passed" )

        self.add( other )

        return self

    def _rename_node( self, node, new_path ):
        """Re-key a node (and its descendants) to new_path, same object.

        The identity-preserving mechanism shared by move() (reparent) and
        rename() (leaf-name change): the one node object is unhooked from the
        indices, its name and absolute path are set from new_path, and it is
        re-registered -- with its descendants re-pathed -- so anything holding
        the node follows. This is Layer-1 plumbing: the caller validates the
        request and decides what happens to path references (move leaves them
        dangling, rename rewrites them via update_path_refs). O(subtree): no
        tree-wide export/load rebuild.

        Args:
           node (LopperNode): the node to re-key.
           new_path (str): destination absolute path; its basename becomes the
                           node's new leaf name.

        Returns:
           bool: True on success; False if the re-key failed and the node was
           restored to its original path.
        """
        old_path = node.abs_path
        self.delete( node )
        node.name = os.path.basename( new_path )
        node.abs_path = new_path
        try:
            self.add( node, dont_sync=True, merge=True )
            # delete() left the node "deleted"; add(dont_sync) does not run the
            # sync that would re-resolve it. Resolve the re-keyed subtree so it
            # is "resolved" (export() skips anything else) with its string-form
            # current for the new path. O(subtree), not O(tree).
            node.resolve()
        except Exception:
            lopper.log._warning(
                f"could not re-key node from '{old_path}' to '{new_path}', "
                f"restoring it" )
            node.name = os.path.basename( old_path )
            node.abs_path = old_path
            self.add( node, dont_sync=True )
            node.resolve()
            return False
        return True

    def move( self, node, old_path, new_path, dont_sync = False ):
        """Move a node to a new parent, carrying the node itself across.

        The same node object is registered at new_path, so anything holding a
        reference to it -- a bound alias, for instance -- follows the move.

        This is a move and nothing else. It does not rename (new_path must end
        in the node's current name; use rename() to change that, which also
        rewrites the path references pointing at the node). It does not merge
        (a path that is already occupied is refused rather than absorbed).
        Path references to the moved node deliberately do not follow it: use a
        phandle where identity has to survive a reparent.

        Args:
           node (LopperNode): the node to move
           old_path (str): the node's current path. Advisory -- the node's own
                           path is what is used, and a mismatch is reported.
           new_path (str): the destination path, ending in the node's name
           dont_sync (bool): skip the tree sync that would follow the move

        Returns:
           Boolean: True if the node was moved, False if it was not (the
           destination is occupied, or the move failed and the node was put
           back). Raises ValueError if new_path would rename the node.

        """
        if old_path and old_path != node.abs_path:
            lopper.log._warning(
                f"move: told the node is at '{old_path}', but it is at "
                f"'{node.abs_path}'. Moving the node from where it actually is." )

        # A move changes the parent a node sits under, not what the node is
        # called. The two are not interchangeable: path references follow a
        # rename and deliberately do not follow a move, so a new_path that
        # also renames does not say which of those should apply. Renaming
        # here would quietly give a rename without its reference rewriting.
        new_name = os.path.basename( new_path )
        if new_name != node.name:
            raise ValueError(
                f"move: '{new_path}' would rename '{node.name}' to '{new_name}'. "
                f"A move reparents a node, it does not rename one (renaming is a "
                f"rename, and path references follow it). Use rename() for the "
                f"name, move() for the parent." )

        # A move carries this node object across to the new path, which is what
        # lets a bound alias follow it. Dropping it into a path that is already
        # occupied cannot do that: the node that is there would have to absorb
        # this one, and this object would cease to exist. Folding a node into
        # another node is a merge, and the caller has to ask for it as one.
        occupant = self.__nodes__.get( new_path )
        if occupant is not None and occupant is not node:
            lopper.log._warning(
                f"move: {new_path} is already occupied, not moving {node.abs_path} "
                f"onto it. To combine the two, merge this node into that one and "
                f"delete it -- a move cannot, since it would destroy the node it "
                f"was asked to move." )
            return False

        # The reparent is the shared identity-preserving re-key. A move does
        # not rewrite path references (that is rename()'s job), so nothing else
        # follows here.
        return self._rename_node( node, new_path )

    @staticmethod
    def _non_path_ref_names():
        """Property names that are never path-refs even if their value starts
        with '/'. Built from the learned schema hints (string / alias-ref /
        boolean), so classification stays in sync with the schema resolver."""
        try:
            _hints = lopper.schema.PROPERTY_TYPE_HINTS
            return (
                set(_hints.get('string_properties', []))
                | set(_hints.get('alias_ref_properties', []))
                | set(_hints.get('boolean_properties', []))
            )
        except Exception:
            return set()

    @staticmethod
    def _prop_path_ref_value(name, value, non_path_ref_names):
        """Return the absolute path a property references, or None.

        A property is a path-ref when its name is not typed as something else
        (string / alias-ref / boolean) and its single string value, stripped of
        surrounding quotes/whitespace, starts with '/'. Mirrors the schema
        resolver's name-based exclusions so we never treat e.g. bootargs
        ("/dev/mmcblk0 ...") as a path-ref."""
        if name in non_path_ref_names:
            return None
        # A comment carries the text the author wrote, and a block comment
        # opens with '/*' -- which is not a reference to a node named '/* ... */'.
        # Everything enhanced processing preserves is held in one of these, so
        # reading them as paths discards every comment in the tree.
        if name.startswith( "lopper-comment" ):
            return None
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], str):
            return None
        raw = value[0].strip().strip('"')
        if raw.startswith('/'):
            return raw
        return None

    def update_path_refs( self, old_path, new_path ):
        """Follow path references when a node is renamed.

        Rewrites path-bearing property values (schema path-ref values, e.g.
        /aliases entries and any absolute-path property) from old_path to
        new_path: a value equal to old_path, or under old_path + '/', has that
        prefix rewritten. The '/' prefix rule follows references to a descendant
        of the renamed node via the ancestor's mapping.

        The /__symbols__ node is skipped -- it is rebuilt from each node's
        current abs_path on resolve(). alias-ref properties (e.g. stdout-path)
        reference an alias *name*, which is stable across the target's rename;
        they are handled transitively when the /aliases/<name> value is
        rewritten here.

        This intentionally follows renames only. Callers use it after an
        in-place rename; it is not a move (path-refs do not follow a reparent).

        Args:
           old_path (str): the node's path before the rename
           new_path (str): the node's path after the rename
        """
        if not old_path or not new_path or old_path == new_path:
            return
        non_path_ref_names = self._non_path_ref_names()
        prefix = old_path + "/"
        for n in self:
            if n.abs_path == "/__symbols__":
                continue
            for p in n:
                raw = self._prop_path_ref_value( p.name, p.value, non_path_ref_names )
                if raw is None:
                    continue
                if raw == old_path:
                    new_raw = new_path
                elif raw.startswith( prefix ):
                    new_raw = new_path + raw[len(old_path):]
                else:
                    continue
                # Preserve any surrounding quotes/whitespace in the stored value.
                p.value = [ p.value[0].replace( raw, new_raw, 1 ) ]
                p.resolve()

    def rename( self, node, new_name, full_sync = False ):
        """Rename a node in place and follow path references to it.

        Changes the node's leaf name (same parent) and rewrites path-bearing
        properties that referenced the node -- /aliases, chosen, and other
        path-ref values -- to the new path, so they are preserved across the
        rename instead of being dropped as dangling by strict output.

        This is a rename, not a move: new_name is a leaf name, not a path.
        Reparenting is out of scope, and path-refs deliberately do not follow a
        move (use a phandle for identity references).

        Returned-object semantics: the same node object is re-keyed to the new
        path and handed back, so a holder of it follows the rename -- the same
        way a move() carries its node across. What makes this a rename and not a
        move is the reference rewriting: path references to the node follow it
        here; a move's deliberately do not. The default path is O(subtree);
        full_sync uses the historical whole-tree rebuild.

        Args:
           node (LopperNode): the node to rename
           new_name (str): the new leaf name (must not contain '/')
           full_sync (bool,optional): use the historical full export->load
                                      rebuild instead of rebuilding only the
                                      renamed subtree. Default False.

        Returns:
           LopperNode: the live renamed node (at the new path)
        """
        if "/" in new_name:
            raise ValueError(
                f"rename: new_name '{new_name}' must be a leaf name, not a path "
                f"(reparenting is a move, not a rename)" )
        old_path = node.abs_path
        new_path = ( os.path.dirname( old_path ) + "/" + new_name ).replace( "//", "/" )
        if old_path == new_path:
            return node

        if full_sync:
            # Opt-in: the historical full export->load rebuild of the whole
            # tree. Return the live node at the new path rather than the stale
            # pre-sync object the old code handed back.
            node.name = new_name
            self.sync()
            self.update_path_refs( old_path, new_path )
            return self[new_path]

        # Default: identity-preserving re-key of the one node object to the new
        # path (the move() mechanism), then rewrite the path references that
        # pointed at it. That reference-following is the whole of the difference
        # between a rename and a move. O(subtree); the returned object is the
        # live tree node.
        if not self._rename_node( node, new_path ):
            # the re-key failed and restored the node to old_path; do not rewrite
            # references for a rename that did not happen.
            return node
        self.update_path_refs( old_path, new_path )
        return node

    def _register_node(self, node):
        """Insert a node into all tree index dicts atomically.

        Writes the node into __nodes__, __nnodes__, __pnodes__, and __lnodes__
        in one call, keeping all four indices consistent.  Duplicate labels are
        disambiguated via label_set() so __lnodes__ always holds unique keys.

        This is the single correct way to register a fully-constructed node
        object.  Callers that write to __nodes__ directly will leave __lnodes__
        (and potentially __pnodes__) stale, which causes lnodes() to silently
        miss the node.  Use this method instead.

        Args:
            node (LopperNode): node to register; node.abs_path must be set.
        """
        self.__nodes__[node.abs_path] = node
        if node.number >= 0:
            self.__nnodes__[node.number] = node
        if node.phandle > 0:
            self.__pnodes__[node.phandle] = node
            self._phandle_seen( node.phandle )
        if node.label:
            try:
                if self.__lnodes__[node.label]:
                    node.label_set(node.label)
            except KeyError:
                pass
            self.__lnodes__[node.label] = node

    def _unregister_node(self, node):
        """Remove a node from all tree index dicts, symmetric to _register_node().

        Removes the node from __nodes__, __nnodes__, __pnodes__ and __lnodes__.
        The first three are keyed by attributes on the node (abs_path, number,
        phandle) and only removed when the stored value is actually this node,
        so a path/number/phandle that another node has since taken is left
        alone.  __lnodes__ is cleared by value-identity: label_set() appends a
        collision suffix (label -> label_1), so del __lnodes__[node.label] can
        miss the suffixed key and leave a ghost entry pointing at a node that is
        gone.  Walking for the value removes it wherever it was filed.

        Args:
            node (LopperNode): node to remove from the indices.
        """
        if self.__nodes__.get(node.abs_path) is node:
            del self.__nodes__[node.abs_path]
        try:
            if self.__nnodes__.get(node.number) is node:
                del self.__nnodes__[node.number]
        except TypeError:
            pass
        try:
            if self.__pnodes__.get(node.phandle) is node:
                del self.__pnodes__[node.phandle]
        except TypeError:
            pass
        for k in [k for k, v in self.__lnodes__.items() if v is node]:
            del self.__lnodes__[k]

    def label_refs_defer( self ):
        """Hold the label references of nodes being added until told otherwise.

        A node that came from YAML can refer to another node by label
        ("&label"). That is resolved against the tree when the node is
        added, which only works if the node it names is already there. When
        several nodes are added as one unit -- a YAML input, or a set of
        them -- their order must not matter: a node may name one that is
        further down the same file, or in a file given later.

        Between this call and label_refs_flush(), the nodes are collected
        and nothing is resolved.
        """
        if self._deferred_label_refs is None:
            self._deferred_label_refs = []

    def label_refs_flush( self ):
        """Resolve the label references held since label_refs_defer().

        Every node added in between is now in the tree, so each reference
        is looked up against all of them. One that still names nothing is
        reported, as it would have been when the node was added.
        """
        held = self._deferred_label_refs
        self._deferred_label_refs = None
        seen = set()
        for node in held or []:
            if id(node) in seen or node.tree is not self:
                continue
            seen.add( id(node) )
            node._label_to_phandles()

    def label_refs_resolve( self, node ):
        """Resolve a node's label references now, or hold them if deferring."""
        if self._deferred_label_refs is not None:
            self._deferred_label_refs.append( node )
        else:
            node._label_to_phandles()

    def add( self, node, dont_sync = False, merge = False ):
        """Add a node to a tree

        Supports adding a node to a tree through:

            tree.add( <node> )

        The node is added to the FDT, resolved and syncd. It is then available
        for use in any tree operations.

        Args:
           node (LopperNode): node to add
           dont_sync (boolean, optional): don't invoke a tree wide sync when
                                          complete

        Returns:
           LopperTree: returns self, raises Exception on invalid parameter

        """

        # do we already have a node at this path ?
        try:
            existing_node = self.__nodes__[node.abs_path]
            # we should drop any old phandles from that node
        except:
            # was it a label that was used ?
            try:
                existing_node = self.__lnodes__[node.name]
                node.abs_path = existing_node.abs_path
                node.label = node.name
                node.name = existing_node.name
            except:
                existing_node = None

        lopper.log._debug( f"tree: [{self}]: node add: [{node.name}] {[ node ]} ({node.abs_path})({node.number})"
                           f" phandle: {node.phandle} label: {node.label}" )

        node_full_path = node.abs_path

        # if a node is being added, we should check to see if the object
        # is in the nodes list under a different path. because if it is
        # there, we can have issues with an inconsistent tree. In this
        # situation, it is really a move.
        move = None
        for pp,vv in self.__nodes__.items():
            # Note: We could also do a path compare here
            if id(vv) == id(node):
                lopper.log._debug( f"   reference detected for node: {node}, will copy, and trigger a move ({vv} == {node})" )
                lopper.log._debug( f"   ids are: {id(vv)} and {id(node)}" )
                # make a copy, since we are going to be updating the path ensure
                # it is fully deleted.
                move = vv()
                move.__nstate__ = "resolved"
                move.abs_path = pp
                move.resolve()
                # we need the parent, so that it can be removed
                # from the parents subnodes(). We could consider
                # making this part of the deepcopy ... but a copied
                # node really isn't part of the parent.
                move.parent = vv.parent

        if move:
            lopper.log._debug( f"move detected, will delete node: {move} state: {move.__nstate__}" )
            self.delete( move )
            existing_node = None

        # check all the path components, up until the last one (since
        # that's why this routine was called). If the nodes don't exist, we
        # need to add them, since that means we are trying to add a child
        # node
        if node_full_path != "/":
            for p in os.path.split( node_full_path )[:-1]:
                try:
                    intermediate_existing_node = self.__nodes__[p]
                except:
                    intermediate_existing_node = None

                if not intermediate_existing_node:
                    # an intermediate node is missing, we need to add it
                    i_node = LopperNode( -1, p )
                    self.add( i_node, True, merge )

        # if the node already exists, we need to merge the passed node's properties
        # into the existing one BUT we need to keep processing to pickup any child
        # nodes it may have
        if existing_node:
            if not merge:
                lopper.log._debug( f"add: node: {node.abs_path} already exists ({existing_node.abs_path})" )
            else:
                lopper.log._debug( f"add: node: {existing_node.abs_path} exists, merging properties from {node.abs_path}" )
                existing_node.merge( node )
        else:
            node.tree = self
            node.__dbg__ = self.__dbg__

            node.phandle_resolution = self.phandle_resolution

            if node_full_path == "/":
                node.number = 0

            if not node.name:
                node.name = os.path.basename( node.abs_path )

            # pop one chunk off our path for the parent.
            parent_path = os.path.dirname( node.abs_path )

        # save the child nodes, they are cleared by load (and the
        # load routine is not recursive yet), so we'll need them
        # later.
        saved_child_nodes = list(node.child_nodes.values())

        # aka "new node"
        if not existing_node:
            # we delete any explict phandle properties on added nodes
            # as we process them. The node variable "phandle" tracks
            # this and we don't want them to get out of sync. So only
            # having one wherever possible is better

            # Set a default of 0, since there are existing tests for it
            # note: a phandle of 0 is invalid, and this will never be
            #       output if it stays at zero. Only using -1 would be
            #       better but we'd have to convert all users to a
            #       function or double conditional

            # A node that is being added (this routine) has come
            # programatically. node's from FDTs are brought in via
            # load(). So if there's a phandle in this new node, and we
            # don't trust the caller, we clear it, since it could be
            # from another tree context and not useful here.

            # We are currently forcing "trusted caller" until there's
            # a programtic way to deferentiate between a move vs an
            # external add

            # Also note that if we store (via schema) tye symbolic
            # value of the phandle, we can just clear all phandles on
            # add() and recreated them via the symbolic reference But
            # currently, the property value is numeric, and is the
            # phandle number of the node, as such, we can't clear
            # phandles on the way in, unless we were to search the
            # tree and update phandle referneces with new values on a
            # move (delete + add))

            trust_caller = True
            if trust_caller:
                if node.phandle == -1:
                    node.phandle = 0
            else:
                if node.phandle != -1:
                    try:
                        pprop = node.__props__["phandle"]
                        node - pprop
                    except Exception as e:
                        pass

                    node.phandle = 0

            # if the node is ever referenced, it will GET a phandle
            # created then. Once that phandle is written to the FDT,
            # it will never change, so numeric values are persistently
            # valid.

            # TODO: To be complete, we could add the properites of the node
            #       into the dictionary when calling load, that way we don't
            #       count on the current behaviour to not drop the properties.

            # The following only runs in the trusted caller case,
            # since otherwise we set the phandle to zero above
            if node.phandle > 0:
                # we need to generate a new phandle on a collision
                try:
                    if self.__pnodes__[node.phandle]:
                        lopper.log._debug( f"node add: would duplicate phandle: {hex(node.phandle)} ({node.phandle})" )
                        new_phandle = self.phandle_gen()
                        node.phandle_set( new_phandle )
                except:
                    pass

            node.load( { '__path__' : node.abs_path,
                         '__fdt_name__' : node.name,
                         '__fdt_phandle__' : node.phandle },
                       parent_path )

            lopper.log._debug( f"node add: {node.abs_path}, after load. depth is : {node.depth}"
                               f"         phandle: {node.phandle} tree: {node.tree}" )

            self._register_node(node)

            # Check to see if the node has any children. If it does, are they already in
            # our node dictionary ? If they aren't, it means we are not just adding one
            # node but a node + children.

            # we clear the node's child dict, since if they are new / valid, then
            # they'll be re-added to the dictionary with adjusted paths, etc.
            # saved_child_nodes = list(node.child_nodes.values())
            node.child_nodes = OrderedDict()

        for child in saved_child_nodes:
            lopper.log._debug( f"add node: {node.abs_path}, processing child: {child.name}" )
            try:
                existing_child_node = self.__nodes__[node.abs_path + child.name]
            except:
                existing_child_node = None

            if not existing_child_node:
                lopper.log._debug( f"     node add: adding child: {child.abs_path} ({[child]})")

                # this mainly adjusts the path, since it hasn't been sync'd yet.
                child.number = -1
                # Trying this ...
                child.abs_path = node.abs_path + "/" + child.name

                # in case the node has properties that were previously sync'd, we
                # need to resync them
                for p in child.__props__.values():
                    p.__pstate__ = "init"
                    p.__modified__ = True

                child.resolve()

                self.add( child, True, merge = merge )

                lopper.log._debug( f"     node add: child add complete: {child.abs_path} ({[child]})")

        if not existing_node:
            # in case the node has properties that were previously sync'd, we
            # need to resync them
            # TODO: we can likely drop this with the dictionary scheme
            for p in node.__props__.values():
                p.__pstate__ = "init"
                p.__modified__ = True

            # If this is a new node from YAML, resolve phandle references
            if node._source == "yaml":
                self.label_refs_resolve( node )

            lopper.log._debug( f"node added: [{[node]}] {node.abs_path} ({node.label})" )
            if self.__dbg__ > 2:
                for p in node:
                    lopper.log._debug( f"      property: {p.name} {p.value} (state:{p.__pstate__})" )

        # we can probably drop this by making the individual node sync's smarter and
        # more efficient when something doesn't need to be written
        #self.__must_sync__ = True
        self.__must_sync__ = False
        if dont_sync:
            lopper.log._debug( f"\n\n{self}: {sys._getframe(0).f_lineno}/{sys._getframe(0).f_code.co_name}: treewide sync inhibited" )
        else:
            lopper.log._debug( f"\n\n {self}: {sys._getframe(0).f_lineno}/{sys._getframe(0).f_code.co_name}: treewide sync started" )

            # Note: doesn't actually do anything except fixup states,
            #       but also does an export -> load, which means that
            #       node object values (addresses/ids) can change.
            self.sync()

        return self

    def subnodes( self, start_node, node_regex = None ):
        """return the subnodes of a node from a tree

        Returns a list of all subnodes from a given starting node.

        If a node regex is passed, those nodes that do not match the
        regex are removed from the returned value.

        Args:
           start_node (LopperNode): the starting node
           node_regex (string,optional): node mask

        Returns:
           list: returns a list of all subnodes (or matching subnodes)

        """
        # this is from the tree, the node has a confusingly similar
        # function and implementation.

        # gets you a list of all looper nodes under starting node
        all_kids = [ start_node ]
        for n in start_node.child_nodes.values():
            all_kids = all_kids + self.subnodes( n )

        all_matching_kids = []
        if node_regex:
            # we are filtering on a regex, drop nodes that don't match
            for n in all_kids:
                if re.search( node_regex, n.abs_path ):
                    all_matching_kids.append( n )
        else:
            all_matching_kids = all_kids

        kids_as_strings = ""
        for i in all_matching_kids:
            kids_as_strings += " " + i.abs_path

        return all_matching_kids


    def compare( self, other, key = "path" ):
        """Structurally compare this tree against another.

        Returns a lopper.tree_compare.Delta describing how ``other`` (the
        target) differs from ``self`` (the source), at node and property
        granularity. The delta is format-agnostic; renderers consume it.

        Args:
           other (LopperTree): the target tree to compare against.
           key (string): node-matching key -- "path" (default), "label",
                         "address", or "name".

        Returns:
           lopper.tree_compare.Delta
        """
        import lopper.tree_compare
        return lopper.tree_compare.compare( self, other, key = key )

    def nodes( self, nodename, strict = False ):
        """Get nodes that match a given name or regex

        Looks for a node at a name/path, or nodes that match a regex.

        Args:
           nodename (string): node name or regex
           strict (boolean,optional): indicates that regex matches should be exact/strict

        Returns:
           list: a list all nodes that match the name or regex

        """
        matches = []
        if strict:
            nodename = "^" + nodename + "$"

        try:
            matches = [self.__nodes__[nodename]]
        except:
            # maybe it was a regex ?
            try:
                for n in self.__nodes__.keys():
                    if re.search( nodename, n ):
                        matches.append( self.__nodes__[n] )
            except:
                pass

        return matches


    def deref( self, phandle_or_label_or_alias, context_trees=None ):
        """Find a node by a phandle or label

        dereferences a phandle or label to find the target node.

        Args:
           phandle_or_label_or_alias (int or string)
           context_trees (list, optional): Additional trees to search for resolution.
                                           These are checked after self and _external_trees.

        Returns:
           LopperNode: the matching node if found, None otherwise

        """
        try:
            tgn = None
            trees_to_check = [ self ] + self._external_trees
            if context_trees:
                trees_to_check = trees_to_check + context_trees
            for t in trees_to_check:
                try:
                    if tgn:
                        break
                    tgn = t.pnode( phandle_or_label_or_alias )
                    if tgn == None:
                        # if we couldn't find the target, maybe it is in
                        # as a string. So let's check that way.
                        tgn2 = t.nodes( phandle_or_label_or_alias )
                        if not tgn2:
                            tgn2 = t.lnodes( re.escape(phandle_or_label_or_alias) )

                        if tgn2:
                            tgn = tgn2[0]

                        if not tgn:
                            tgn2 = t.alias_node( phandle_or_label_or_alias )
                            if tgn2:
                                print( f'debug: deref by alias worked: orig: {tgn} alias: {tgn2}')
                                tgn = tgn2
                except:
                    pass
        except Exception as e:
            tgn = None

        return tgn

    def pnode( self, phandle ):
        """Find a node in a tree by phandle

        Safely (no exception raised) returns the node that can be found
        at a given phandle value.

        Args:
           phandle (int): node phandle to check

        Returns:
           LopperNode: the matching node if found, None otherwise

        """
        try:
            return self.__pnodes__[phandle]
        except:
            return None


    def alias_node( self, alias ):
        """Find a node via an alias

        Safely (no exception raised) returns the node that can be found
        at a given alias.

        Args:
           alias (string): node alias to check

        Returns:
           node (LopperNode): the alias nodes if found, None otherwise
        """
        try:
            node = self.__aliases__[alias]
        except:
            node = None

        return node


    def _alias_target( self, value ):
        """Resolve an /aliases value to a node

        The value of an alias is a path. If that path doesn't resolve, the
        first component is retried as a label, which is how an alias written
        as a label reference can appear once trees have been merged.

        Args:
           value (string): the alias value (a node path)

        Returns:
           LopperNode: the target node, None if it doesn't resolve
        """
        if not value:
            return None

        try:
            return self[value]
        except:
            pass

        components = value.split('/')
        try:
            base_component = components[1]
        except:
            return None

        try:
            label_node = self.__lnodes__[base_component]
        except:
            return None

        if not label_node:
            return None

        _, _, rest = value.partition( base_component )
        try:
            return self[ label_node.abs_path + rest ]
        except:
            return None


    def _alias_value( self, prop ):
        """The string value of an /aliases property

        A property value may be stored as a list (the usual case, coming from
        a flattened tree) or as a bare string (when assigned directly), so
        normalize to a string here rather than at each call site.

        Args:
           prop (LopperProp): the alias property

        Returns:
           string: the alias value, "" if it has none
        """
        value = prop.value
        if isinstance( value, list ):
            value = value[0] if value else ""

        if not isinstance( value, str ):
            value = ""

        return value


    def aliases( self, resolve = False ):
        """Walk the aliases of a tree

        Returns the contents of /aliases without the caller having to reach
        into the node's properties.

        Args:
           resolve (bool,optional): if True, each entry's second element is
                                    the target LopperNode, or None when the
                                    alias does not resolve. If False (the
                                    default), it is the raw path value.

        Returns:
           list: [ (name, value) ], or [ (name, LopperNode or None) ] when
                 resolve is True. Empty list if the tree has no /aliases.
        """
        try:
            alias_node = self['/aliases']
        except:
            return []

        entries = []
        for name, prop in alias_node.__props__.items():
            value = self._alias_value( prop )

            if resolve:
                entries.append( (name, self._alias_target( value )) )
            else:
                entries.append( (name, value) )

        return entries


    def alias_prune( self, dry_run = False ):
        """Drop aliases that no longer resolve

        Checks each /aliases entry against the live tree and removes those
        whose target is gone. This is the on-demand form of what the strict
        output pass does at write time, for a caller that wants /aliases
        consistent at a point of its choosing.

        Args:
           dry_run (bool,optional): report what would be dropped, without
                                    dropping it

        Returns:
           list: [ (name, value) ] of the aliases dropped (or that would be)
        """
        try:
            alias_node = self['/aliases']
        except:
            return []

        dropped = [ (name, value) for name, value in self.aliases()
                    if self._alias_target( value ) is None ]

        if not dry_run:
            for name, value in dropped:
                lopper.log._debug(
                    f"alias_prune: dropping '{name}' -> '{value}' (node gone)" )
                try:
                    alias_node.delete( name )
                except:
                    pass
                self.__aliases__.pop( name, None )
                self.__alias_identity__.pop( name, None )

        return dropped


    def alias_set( self, name, node ):
        """Bind an alias to a node

        An alias that arrives in the input is a path: it is honoured as
        authored, and is dropped if that path stops resolving. An alias bound
        here is an identity reference to a node instead. It follows the node
        through a rename and through a move, and is dropped when the node is
        deleted -- without a warning, since the caller named a node and the
        node is gone.

        An existing alias of the same name is overwritten.

        Args:
           name (string): the alias name. The devicetree specification limits
                          /aliases property names to lowercase letters,
                          digits and '-'.
           node (LopperNode): the node the alias designates

        Returns:
           LopperNode: the /aliases node

        Raises:
           ValueError: on an invalid alias name, or no node
        """
        if not name or not re.match( r'^[0-9a-z-]+$', name ):
            raise ValueError(
                f"alias_set: invalid alias name '{name}': /aliases names may "
                "contain only lowercase letters, digits and '-'" )

        if node is None:
            raise ValueError( f"alias_set: no node passed for alias '{name}'" )

        try:
            alias_node = self['/aliases']
        except:
            self.add( LopperNode( -1, "/aliases" ) )
            alias_node = self['/aliases']

        if name in alias_node.__props__:
            lopper.log._debug(
                f"alias_set: overwriting alias '{name}': "
                f"'{self._alias_value( alias_node.__props__[name] )}' -> "
                f"'{node.abs_path}'" )

        alias_node[name] = [ node.abs_path ]
        self.__alias_identity__[name] = node
        self.__aliases__[name] = node

        return alias_node


    def _alias_refresh( self ):
        """Bring alias state back in step with the tree

        Two things are done here:

          - aliases bound with alias_set() have their value re-derived from
            the node they designate, so they follow a rename or a move. If
            that node has left the tree, the alias is dropped.
          - the lookup that alias_node() reads is rebuilt from the current
            /aliases values. It is otherwise resolved once, when the tree is
            loaded, and never revisited -- so it goes on reporting a node
            that has since been deleted, and never learns about an alias
            added afterwards.

        Authored alias values are not rewritten here. They are the user's,
        and a path that stops resolving is reported and removed by the strict
        output pass (or alias_prune()).
        """
        if self.__alias_identity__:
            self._alias_identity_refresh()

        self.__aliases__ = OrderedDict()

        for name, target in self.aliases( resolve = True ):
            if target:
                self.__aliases__[name] = target


    def _alias_identity_refresh( self ):
        """Re-derive the aliases that were bound to a node

        See alias_set(). Called from _alias_refresh() when there is anything
        bound.
        """
        try:
            alias_node = self['/aliases']
        except:
            self.__alias_identity__ = OrderedDict()
            return

        for name, node in list(self.__alias_identity__.items()):
            if name not in alias_node.__props__:
                # removed by other means, stop tracking it
                del self.__alias_identity__[name]
                continue

            # is the bound node still in the tree, at whatever path it holds
            # now ? move() carries the same object across to the new path, so
            # this is what lets a bound alias follow a reparent.
            if self.__nodes__.get( node.abs_path ) is node:
                if self._alias_value( alias_node.__props__[name] ) != node.abs_path:
                    alias_node[name] = [ node.abs_path ]
                continue

            # rename() replaces the tree's object for that path, but it also
            # rewrites the path references to it -- so re-resolve through the
            # alias value, which is already correct, and re-bind to the node
            # that is there now.
            target = self._alias_target(
                         self._alias_value( alias_node.__props__[name] ) )
            if target is not None:
                self.__alias_identity__[name] = target
                continue

            # the node is gone. drop the alias, without a warning: the caller
            # named a node, and that node no longer exists.
            try:
                alias_node.delete( name )
            except:
                pass
            del self.__alias_identity__[name]


    def lnodes( self, label, exact = True ):
        """Find nodes in a tree by label

        Safely (no exception raised) returns the node that can be found
        at a given label value.

        Args:
           label (string): node string  to check
           strict (boolean): flag indicating if exact or fuzzy matching

        Returns:
           list (LopperNode): the matching nodes if found, [] otherwise

        """
        nodes = []
        try:
            for l in self.__lnodes__.keys():
                if exact:
                    if re.search( "^" + label + "$", l ):
                        nodes.append( self.__lnodes__[l] )
                else:
                    if re.search( label, l ):
                        nodes.append( self.__lnodes__[l] )
        except:
            return nodes

        if not nodes:
            # __lnodes__ is built from label attributes in the source DTS.
            # When loading from a compiled DTB, labels may only survive in
            # the __symbols__ node (present when compiled with dtc -@).
            # Consult it as a fallback so callers don't need to know about
            # the difference between source and binary tree origins.
            try:
                symbols = self['/__symbols__']
                for prop in symbols:
                    match = re.search( "^" + label + "$", prop.name ) if exact else re.search( label, prop.name )
                    if match:
                        path = prop.value[0] if isinstance(prop.value, list) else prop.value
                        node = self[path]
                        if node and node not in nodes:
                            nodes.append(node)
            except Exception:
                pass

        return nodes

    def labels_from_symbols( self ):
        """Attach the labels recorded in /__symbols__ to the nodes they name

        dtc keeps labels out of the nodes themselves -- they are compile time
        identifiers -- and preserves them in /__symbols__ when asked with -@.
        Lopper otherwise infers a node's label from a label typed property,
        which only exists for a node that carries properties at all. An empty
        node, a graph endpoint with nothing in it but a label, ends up with
        none.

        The label then survives only as an entry in this tree's index, so it
        does not travel when the node is copied or moved into another tree:
        the node arrives unlabelled and the index entry is left behind in a
        tree the node is no longer part of. A later lookup finds neither.

        __symbols__ is what the author wrote, so read it directly rather than
        inferring. A node that had no label has no entry, so nothing is
        invented and nothing is lost.

        Returns:
           int: number of labels attached
        """
        try:
            symbols = self['/__symbols__']
        except Exception:
            return 0

        attached = 0
        for prop in symbols:
            try:
                path = prop.value[0] if isinstance( prop.value, list ) else prop.value
                if not isinstance( path, str ):
                    continue
                node = self.__nodes__.get( path )
                if node is not None and node.label != prop.name:
                    node.label = prop.name
                    attached += 1
            except Exception:
                continue

        if attached:
            lopper.log._debug( f"labels_from_symbols: attached {attached} label(s)" )

        return attached

    def label_to_phandle(self, value, strict=False, fallback_tree=None, bare_label=False):
        """Resolve a phandle reference string to a numeric phandle.

        This handles values like "&ethernet_reserved" or bare labels like
        "interrupt-controller" by looking up the label in the tree (via lnodes
        or nodes) and returning/generating the phandle.

        This method consolidates the phandle resolution logic used in both
        YAML input processing and lop file processing.

        Args:
            value: The value to check/resolve (string, list, or other)
            strict (bool): If True, use strict node matching
            fallback_tree (LopperTree, optional): Secondary tree to search
                (e.g., lop tree) if not found in this tree
            bare_label (bool): If True, treat value as a bare label reference
                (no & prefix required). Used for simplified YAML spec compliance.

        Returns:
            The resolved value - phandle integer if resolved, original value otherwise.
            For lists, returns a new list with resolved elements.
        """
        if value is None:
            return value

        if isinstance(value, str):
            # Check for &label syntax (phandle reference) or bare_label mode
            if value.startswith('&'):
                ref_str = value[1:]  # Strip leading &
            elif bare_label:
                ref_str = value
            else:
                return value

            # Handle optional property dereference syntax: &label#property
            node_part = ref_str.split('#')[0]
            prop_part = ref_str.split('#')[1] if '#' in ref_str else None

            # Search order: lnodes (label), nodes (name), then fallback tree
            target_nodes = self.lnodes(node_part)
            if not target_nodes:
                target_nodes = self.nodes(node_part, strict)
            if not target_nodes and fallback_tree:
                target_nodes = fallback_tree.lnodes(node_part)
                if not target_nodes:
                    target_nodes = fallback_tree.nodes(node_part, strict)

            if target_nodes:
                target_node = target_nodes[0]

                if prop_part:
                    # Dereference a property within the target node
                    try:
                        return target_node[prop_part].value
                    except:
                        lopper.log._warning(f"phandle ref {value}: property '{prop_part}' not found")
                        return target_node.phandle if target_node.phandle else 0
                else:
                    # Return/generate phandle
                    if target_node.phandle == 0:
                        target_node.phandle = self.phandle_gen()
                    return target_node.phandle
            else:
                lopper.log._warning(f"phandle reference '{value}' could not be resolved")
                return value

        elif isinstance(value, list):
            # Recursively resolve list elements
            resolved = []
            for item in value:
                resolved.append(self.label_to_phandle(item, strict, fallback_tree, bare_label))
            return resolved

        else:
            return value

    def cnodes( self, compatible_string ):
        """Returns the nodes in a tree that are compatible with the passed type

        Utility function to search a tree for nodes of a given "type"

        Args:
           compatible_string (string): compatibility string to match

        Returns:
           list (LopperNode): the matching nodes if found, [] otherwise

        """
        matching_nodes = []
        for n in self:
            try:
                compat_prop = n["compatible"]
                if compat_prop and compatible_string in compat_prop.value:
                    matching_nodes.append( n )
            except:
                pass

        return matching_nodes

    def addr_node(self, address):
        """Find a node in the tree based on an address

        This routine searches the tree for a node (device) that is
        at a given address. Only nodes with @ in their name are
        considered, since by the device tree spec, these are the
        required unit address.

        Note: the unit adress is only the starting point. Each
        identified node has its device translation performed (using
        the address() function). It is those translated addresses
        which are used to locate a target node (if one exists).

        Args:
          address (int): target translated address to match

        Returns:
          target node list (LopperNode): the matching node(s), empty otherwise
        """

        lopper.log._debug( f"addr_node {address}" )

        target_node = None

        # TODO: this may be better to calculate once, and then cache
        #       in a dictionary indexed by address, or add an
        #       "address" field to each node and consult it. But we
        #       would have to recalculate it on tree operations that
        #       modify properties that impact memory mapping.

        # gather the nodes with @ in their name
        address_nodes = []
        for n in self.__nodes__.values():
            if "@"  in n.name:
                address_nodes.append( n )

        # calculate all the addresses
        address_dict = {}
        for n in address_nodes:
            node_address = n.address()
            if node_address:
                lopper.log._debug( f"node {n.abs_path} has address: {hex(node_address)}" )
                try:
                    existing_addr_node = address_dict[hex(node_address)]
                    if existing_addr_node == n.parent:
                        lopper.log._debug( f"  parent node {n.parent} is already @ the addreess, {n} has the same range" )
                    else:
                        lopper.log._debug( f"  non parent node {n.parent} is already @ the addreess, {n} has the same range" )

                    # we add our node with the same address. This should be a child
                    # node with a parent with "ranges;" .. but we've logged which case
                    # it is above for later debug.
                    address_dict[hex(node_address)].append( n )
                except Exception as e:
                    address_dict[hex(node_address)] = [ n ]

        try:
            target_node = address_dict[address]
        except:
            target_node = None

        return target_node

    def accessible_by(self, target):
        """Find which CPU clusters can access a device or address.

        This method searches all CPU cluster nodes (nodes with address-map
        property) and returns those whose address-map includes the target.

        Args:
            target: Either:
                    - A LopperNode (checks if node's phandle is in address-map)
                    - An int (checks if address falls within any mapping)
                    - A string (resolved via deref: path, label, or alias)

        Returns:
            List of LopperNode objects representing CPU clusters that can
            access the target. Empty list if no cluster can access it.

        Example:
            >>> clusters = tree.accessible_by(uart_node)
            >>> if clusters:
            ...     print(f"UART accessible by: {[c.abs_path for c in clusters]}")
            >>> clusters = tree.accessible_by(0xff000000)
            >>> clusters = tree.accessible_by('/uart@ff000000')
            >>> clusters = tree.accessible_by('serial0')  # alias
            >>> clusters = tree.accessible_by('uart0')    # label
        """
        # Lazy import to avoid circular dependency
        from lopper.assists import lopper_lib

        # Resolve target to node if string (path, label, or alias)
        target_node = None
        target_address = None

        if isinstance(target, int):
            target_address = target
        elif isinstance(target, str):
            # Use deref for full resolution: path -> label -> alias
            target_node = self.deref(target)
            if target_node is None:
                lopper.log._debug(f"accessible_by: could not resolve target: {target}")
                return []
        else:
            # Assume it's a node
            target_node = target

        # Find all CPU cluster nodes (nodes with address-map property)
        matching_clusters = []

        for node in self.__nodes__.values():
            if 'address-map' not in node.__props__:
                continue

            addr_map_prop = node.__props__['address-map']
            is_accessible = False

            if target_node is not None:
                # Use resolve_phandles() to get referenced nodes
                phandle_targets = addr_map_prop.resolve_phandles()
                if target_node in phandle_targets:
                    is_accessible = True
            elif target_address is not None:
                # For address lookup, we need the parsed entries with address ranges
                try:
                    address_map = addr_map_prop.value
                    na = node['#ranges-address-cells'].value[0]
                    ns = node['#ranges-size-cells'].value[0]
                    entries = lopper_lib.parse_address_map(address_map, na, ns)
                    if lopper_lib.find_address_in_map(entries, target_address) is not None:
                        is_accessible = True
                except (KeyError, IndexError, TypeError):
                    continue

            if is_accessible:
                matching_clusters.append(node)

        return matching_clusters

    def exec_cmd( self, node, cmd, env = None, module_list=[], module_load_paths=[] ):
        """Execute a (limited) code block against a node

        Execute a python clode block with the 'node' context set to the
        value passed to this routine.

        The "cmd" python code, runs in a constructed/safe environment to ensure
        that the code won't cause harmful sideffects to the execution
        environment.

        The following functions and variables are currently available in the
        safe_dict:

            len
            print
            verbose

        When executing in the code context, the following variables are
        available to the python code block.

            tree : the LopperTree object containing the node
            node : the LopperNode being processed
            __selected__ : the list of LopperNodes being processed
            node_name : the name of the node (as defined by the dts/dtb)
            node_number : the number of the node being processed

        The return value of the block is sent to the caller, so it can act
        accordingly.

        Args:
            node (LopperNode or string): starting node
            cmd (string): block of python code to execute
            env (dictionary,optional): values to make available as
                                       variables to the code block
            module_list (list,optional): list of assists to load before
                                         running the code block
            module_load_paths (list,optional): additional load paths to use
                                               when loading modules

        Returns:
            Return value from the execution of the code block

        """
        # only sync if required
        self.sync( None, True )

        n = node

        if node == None:
            return False

        if type(node) == str:
            n = self[node]

        # make a list of seed safe functions
        safe_list = []

        # this should work, but isn't resolving the local vars, so we have to add them again in the
        # loop below.
        # references: https://stackoverflow.com/questions/701802/how-do-i-execute-a-string-containing-python-code-in-python
        #             http://code.activestate.com/recipes/52217-replace-embedded-python-code-in-a-string-with-the-/
        safe_dict = dict([ (k, locals().get(k, None)) for k in safe_list ])
        safe_dict['len'] = len
        safe_dict['print'] = print
        safe_dict['fdt'] = None
        safe_dict['verbose'] = self.__dbg__
        safe_dict['tree'] = self

        lopper.log._debug( f"filter: base safe dict: {safe_dict}"
                           f"filter: node: {node}" )

        # build up the device tree node path
        # node_name = node_prefix + n
        node_name = n.abs_path
        node_number = n.number
        prop_list = n.__props__

        # add any needed builtins back in
        safe_dict['node'] = n
        safe_dict['node_number'] = node_number
        safe_dict['node_name' ] = node_name
        safe_dict['__selected__'] = self.__selected__

        if env:
            for e in env:
                safe_dict[e] = env[e]

        if module_list:
            mod_load = "assist_dir = os.path.dirname(os.path.realpath(__file__)) + '/assists/'\n"
            mod_load += "sys.path.append(assist_dir)\n"
            for m in module_load_paths:
                mod_load += f"sys.path.append('{m}')\n"
            mod_load += "import importlib\n"
        else:
            mod_load = ""

        for m in module_list:
            mod_load += f"{m} = importlib.import_module( '.{m}', package='lopper.assists' )\n"

        tc = cmd

        # we wrap the test command to control the ins and outs
        __nret = False
        # indent everything, its going in a function
        tc_indented = textwrap.indent( tc, '    ' )
        # define the function, add the body, call the function and grab the return value
        tc_full_block = mod_load + "def __node_test_block():\n" + tc_indented + "\n__nret = __node_test_block()"

        lopper.log._debug( f"node exec cmd:\n{tc_full_block}" )

        # compile the block, so we can evaluate it later
        b = compile( tc_full_block, '<string>', 'exec' )

        x = locals()
        y = globals()

        # we merge the locals and globals into a single dictionary, so that
        # the local variables of *this* function (i.e. node, node_name) that
        # change each loop, will be availble when calling the code block as
        # globals in that context.
        m = {**x, **y, **safe_dict}

        # TODO: we could restrict the locals and globals a bit more, but
        #       in this function context, the side effects are limited to
        #       the dictionary 'm'.
        #
        #       BUT we should ensure that modules like 'os' aren't available
        #       to be mis-used
        #          x = eval( b, {"__builtins__" : None }, locals() )
        #       or
        #          x = eval( b, {"__builtins__" : None }, safe_dict )
        try:
            eval( b, m, m )
        except Exception as e:
            lopper.log._warning( f"Exception ({e}) raised by code block:\n{tc_full_block}")
            os._exit(1)

        lopper.log._debug( f"return code was: {m['__nret']}" )

        if m['__nret']:
            return m['__nret']
        else:
            return False


    def filter( self, node_prefix, action, test_cmd, fdt=None, verbose=0 ):
        """Filter tree nodes and perform an action

        Starting from the supplied path (node_prefix), this function walks
        the device tree and executes a block of python code to test each
        node.

        If the block of code (test_cmd) returns True, then the action is
        taken. If false, nothing is done.

        Currently defined actions:

           - delete: delete the node
           - report: (not currently implemented)
           - whitelist: (not currently implemented)
           - blacklist: (not currently implemented)

        The "test_cmd" python code, runs in a constructed/safe environment to
        ensure that the code won't cause harmful sideffects to the execution
        environment. See the exec_cmd method for details of the command
        execution.

        A standard python "return True" and "return False" should be used to
        indicate the result of the test.

        Args:
            node_prefix (string): starting node path
            action (LopperAction): action to take in the True condition
            test_cmd (string): block of python code to test against each node
            fdt (FDT,optional): flattended device tree for reference
            verbose (int,optional): verbosity level to use.

        Returns:
            Nothing

        """
        # only sync if required
        self.sync( fdt, True )

        lopper.log._debug( f"filtering nodes root: {node_prefix}" )

        if not node_prefix:
            node_prefix = "/"

        try:
            start_node = self[node_prefix]
            node_list = start_node.subnodes()
        except:
            # try stripping trailing slash in case caller passed "path/"
            try:
                alt_prefix = str(node_prefix).rstrip("/") or "/"
                start_node = self[alt_prefix]
                node_list = start_node.subnodes()
            except:
                start_node = None
                node_list = []
                lopper.log._error( f"no nodes found that match prefix {node_prefix}" )

        lopper.log._debug( "filter: node list:", level=lopper.log.TRACE )
        for nn in node_list:
            lopper.log._debug( f"    {nn.abs_path}", level=lopper.log.TRACE )
        lopper.log._debug( "", level=lopper.log.TRACE )

        for n in node_list:
            lopper.log._debug( f"filter node cmd:\n{test_cmd}" )

            test_cmd_result = self.exec_cmd( n, test_cmd )

            lopper.log._debug( f"return code was: {test_cmd_result}" )

            # did the block set the return variable to True ?
            if test_cmd_result:
                if action == LopperAction.DELETE:
                    lopper.log._info( f"deleting node {n.abs_path}" )
                    self.delete( n )
            else:
                pass

        return test_cmd_result

    def exec(self):
        """Start a tree walk execution, with callbacks executed as required

        Starts walking the tree, beginning at the preamble, and then through a depth
        first walking of the nodes.

        If the tree has registered callbacks, they are executed before the walk
        starts, at the start/end of each node, at each property and at the end of
        the tree.

        See the class description for details on the callbacks

        Args:
           None

        Returns:
           Nothing

        """
        # only sync if required
        self.sync( None, True )

        if self.__dbg__ > 4:
            lopper.log._debug( "LopperTree exec start" )

        last_children = []
        chain_close_dict = {}
        for n in self:
            if self.__dbg__ > 4:
                lopper.log._debug( f"node: {n.name}:{n.number} [{n.phandle}] parent: {n.parent} children: {n.child_nodes}" )

            if n.number == 0 or n.abs_path == "/":
                if self.start_tree_cb:
                    self.start_tree_cb( n )

            if n.child_nodes:
                last_child = list(n.child_nodes.values())
                last_child = last_child[-1]

                # add the last child in our list, we'll use it to know when to end a node.
                # we could remove these on the close, if memory becomes an issue
                if self.__dbg__ > 4:
                    lopper.log._debug( f"node {n.number} ({n.abs_path}) has last child {last_child}" )

                if not n.abs_path in last_children:
                    last_children.append( n.abs_path )

                last_children.append( last_child.abs_path )
                chain_close_dict[last_child.abs_path] = n
                if self.__dbg__ > 4:
                    lopper.log._debug( f"mapped chain close {n.number} ({n.abs_path}) to {last_child}" )

            if self.start_node_cb:
                self.start_node_cb( n )

            # node stuff
            # i.e. iterate the properties and print them
            for p in n:
                if self.property_cb:
                    self.property_cb( p )

            # check to see if we are closing the node.
            #if last_children and n.number == last_children[-1]:
            if last_children and n.abs_path == last_children[-1]:
                if self.__dbg__ > 4:
                    lopper.log._debug( f"{n.abs_path} matches last {last_children} ({last_children[-1]})" )

                # we are closing!
                if self.end_node_cb:
                    self.end_node_cb( n )

                # pop the last child
                del last_children[-1]

                cc_close = n.abs_path
                to_close = n.abs_path
                while cc_close in list(chain_close_dict.keys()):
                    if self.__dbg__ > 4:
                        lopper.log._debug( f"chain close" )

                    to_close = chain_close_dict[cc_close]

                    if self.__dbg__ > 4:
                        lopper.log._debug( f"would close {to_close.abs_path} {to_close}" )

                    if last_children[-1] == to_close.abs_path:
                        del last_children[-1]
                        del chain_close_dict[cc_close]
                    else:
                        lopper.log._warning( f"tree exec: inconsistency found walking tree" )

                    if self.end_node_cb:
                        self.end_node_cb( to_close )

                    cc_close = to_close.abs_path
            elif not n.child_nodes:
                # we are closing!
                if self.end_node_cb:
                    if self.__dbg__ > 4:
                        lopper.log._debug( f"no children, closing node" )
                    self.end_node_cb( n )

        if self.end_tree_cb:
            self.end_tree_cb( -1 )

    def reset(self):
        """reset a tree

        Resets certain parts of the tree to their initial values. Specifically
        it resets the tree for a new iteration.

        Args:
           None

        Returns:
           Nothing

        """
        self.__current_node__ = 0
        self.__new_iteration__ = True

    def load(self, dct = None ):
        """load a tree

        Loads the details around the nodes of a tree, and completes values that
        are not possible at initialization time.

        In particular, it updates the path, node and phandle ordered
        dictionaries to reflect the dictionary. This is often done after a node
        is added to ensure that iterations will see the new node in tree order,
        versus added order.

        Args:
           dct (Dictionary): dictionary from a lopper.fdt export, or a tree export

        Returns:
           Nothing

        """

        cached_tree_loading = False
        # consider this in combination with the modified flag on the
        # tree. load() get called a lot and a early exit on no changes
        # will save a lot
        if cached_tree_loading and dct == self.dct:
            return

        if dct:
            self.dct = dct
        else:
            dct = self.dct

        # take the dictionary format, which is a series of nested dicts
        # representing nodes and properties. We'd rather not recurse to do our
        # processing below, so we unroll the recursion into an ordered list of
        # nodes and properties.

        # we have a list of: containing dict, value, parent
        dwalk = [ [dct,dct,None]  ]
        node_ordered_list = []
        while dwalk:
            firstitem = dwalk.pop()
            if type(firstitem[1]) is OrderedDict: # or type(firstitem[1]) is dict:
                node_ordered_list.append( [firstitem[1], firstitem[0]] )
                for item,value in reversed(firstitem[1].items()):
                    dwalk.append([firstitem[1],value,firstitem[0]])
            elif type(firstitem[1]) is dict:
                node_ordered_list.append( [firstitem[1], firstitem[0]] )
                for item,value in firstitem[1].items():
                    dwalk.append([firstitem[1],value,firstitem[0]])
            else:
                pass

        # We are checking the __must_sync__ flag. Since this routine will throw
        # away unsync'd nodes, due to the fact that it reads from the FDT
        # and re-establishes nodes based on that. We can also check for
        # nodes in the "init" state, or with node number -1 and save them .. but
        # only if this check and exit starts catching valid use cases we can't fix
        if self.__must_sync__:
            lopper.log._error( f"tree should be sync'd before loading. Some nodes may be lost" )
            lopper.log._debug( f"     caller: {sys._getframe(1).f_lineno}/{sys._getframe(1).f_code.co_name}" )
            sys.exit(1)

        if self.depth_first:
            nodes_saved = dict(self.__nodes__)

            # clear the old dictionaries, we want to track the order by this
            # resolution, since it may be a re-resolve

            # nodes, indexed by abspath
            self.__nodes__ = OrderedDict()
            # nodes, indexed by node number
            self.__nnodes__ = OrderedDict()
            # nodes, indexed by phandle
            self.__pnodes__ = OrderedDict()
            # nodes, indexed by label
            self.__lnodes__ = OrderedDict()
            # nodes. indexed by alias
            self.__aliases__ = OrderedDict()

            lopper.log._debug( f"tree load start: {self}" )

            for n_item in node_ordered_list:
                node_in = n_item[0]
                node_in_parent = n_item[1]
                node_path = node_in['__path__']
                abs_path = node_path
                nn =  node_in['__fdt_number__']
                try:
                    # we try and re-use the node if possible, since that keeps
                    # old references valid for adding more properties, etc
                    node = nodes_saved[abs_path]
                except:
                    # node didn't exist before, create it as something new
                    node = LopperNode( nn, "", self )
                    node.indent_char = self.indent_char

                if "__lopper-phandles__" in node_path:
                    pmap = lopper_base.decode_phandle_map_from_dtb( node_in )
                    self.phandle_static_map = pmap

                # special node processing
                if abs_path == "/memreserve":
                    lopper.log._debug( f"tree load: memreserve found: {node_in['__memreserve__']}" )
                    self.__memreserve__ = node_in["__memreserve__"]
                    continue

                node.__dbg__ = self.__dbg__

                # resolve the details against the dictionary
                node.load( node_in, node_in_parent['__path__'] )

                try:
                    node_check = self.__nodes__[node.abs_path]
                    if node_check:
                        lopper.log._error( f"tree inconsistency found, two nodes with the same path ({node_check.abs_path})" )
                except:
                    pass

                # we want to find these by name AND number (but note, number can
                # change after some tree ops, so make sure to check the state of
                # a tree/node before using the number
                self._register_node(node)

            for node_abs_path in nodes_saved:
                # invalidate nodes, in case someone is holding a reference
                # to them
                try:
                    state = self.__nodes__[node_abs_path]
                except:
                    # the node didn't get copied over, invalidate the state
                    nodes_saved[node_abs_path].__nstate__ = "*invalid*"

            # setup aliases
            try:
                alias_node = self.__nodes__["/aliases"]
                lopper.log._debug( f"aliases node found, registering aliases" )
                for alias in alias_node:
                    lopper.log._debug( f"alias: {alias.name} {alias.value[0]}" )
                    try:
                        alias_target = self.__nodes__[ alias.value[0] ]
                    except Exception as e:
                        alias_target = None

                        # TODO: this should be moved to a generic lookup routine so
                        #       it can be used everywhere for label path based lookups
                        # was the first component a label ?
                        components = alias.value[0].split('/')
                        try:
                            base_component = components[1]
                        except:
                            base_component = None

                        label_node = None
                        if base_component:
                            try:
                                label_node = self.__lnodes__[base_component]
                            except:
                                pass

                        if label_node:
                            label_chunk, _, rest = alias.value[0].partition( base_component )
                            label_adjusted_path = label_node.abs_path + rest
                            lopper.log._debug( f"alias: looking for node via label path: {label_adjusted_path}" )
                            try:
                                alias_target = self.__nodes__[ label_adjusted_path ]
                            except:
                                alias_target = None

                    if alias_target:
                        lopper.log._debug( f"alias target node found: {alias_target.abs_path}" )
                        self.__aliases__[alias.name] = alias_target
            except:
                pass

            # this is time consuming and we are using a learned pattern technique for
            # unknown phandle properties. If we start using this phandle map as more
            # than static, this needs to be re-enabled
            if self.phandle_static_map and False:
                self.phandle_static_map = lopper_base.update_phandle_values( self, self.phandle_static_map)

        else:
            # breadth first. not currently implemented
            pass

    def next(self):
        """Returns the next node in a tree iteration

        This method maintains the iteration state of a tree and returns
        the next LopperNode in the iteration.

        Three types of iterations are common:

          - full iteration: a depth first walk of every node in the tree
          - subnode iteration: a depth first walk of all nodes under a given
                               starting point
          - startnode iteration: A depth first walk starting at a given node
                                 and continuing to the end of the tree

        Args:
           None

        Returns:
           LopperNode

        """
        node = None

        if self.__new_iteration__:
            self.__new_iteration__ = False

            if "/" in self.__nodes__:
                child_nodes = self.subnodes( self.__nodes__[ "/"] )
            else:
                # Rootless tree (e.g. compiled overlay DTB): top-level nodes have
                # no parent or a parent path of "/".  Collect them all and walk their
                # subtrees so normal iteration works on fragment@N / __fixups__ etc.
                top_nodes = [ n for n in self.__nodes__.values()
                               if n.parent is None or n.parent.abs_path == "/" ]
                child_nodes = []
                for n in top_nodes:
                    child_nodes.extend( self.subnodes(n) )
            self.__node_iter__ = iter( child_nodes )

            if self.__current_node__ == "/" and self.__start_node__ == "/":
                # just get the first node out of the default iterator
                node = next(self.__node_iter__)
            elif self.__start_node__ != "/":
                # this is a starting node, so we fast forward and then use
                # the default iterator
                node = next(self.__node_iter__)
                while node and node.abs_path != self.__start_node__:
                    node = next(self.__node_iter__)
            else:
                # non-zero current_node, that means we'll do a custom iteration
                # of only the nodes that are underneath of the set current_node
                child_nodes = self.subnodes( self.__nodes__[self.__current_node__] )
                self.__node_iter__ = iter( child_nodes )
                node = next(self.__node_iter__)
        else:
            if self.depth_first:
                try:
                    node = next(self.__node_iter__)
                except StopIteration:
                    # reset for the next call
                    self.__current_node__ = 0
                    self.__new_iteration__ = True
                    raise StopIteration
            else:
                # TODO (may not be required)
                # breadthfirst, we should iterate through a given depth
                pass

        return node

class LopperTreePrinter( LopperTree ):
    """SubClass for enhanced printing a lopper tree

    This class implements:
       - routines to print the start of a tree, nodes, properties and end of a tree
         to DTS format.

    Enhanced printing is done by implementing callbacks that the base LopperTree
    class will call during a tree walk.

    Attributes:
       - output: output file name, if not passed stdout is used

    """
    def __init__( self, snapshot = False, output=sys.stdout, debug=0 ):
        # init the base walker.
        super().__init__( snapshot )

        self.output = output
        try:
            if output != sys.stdout:
                self.output = open( output, "w")
        except Exception as e:
            lopper.log._warning( f"cannot open {output} for writing, using stdout: {e}" )
            self.output = sys.stdout

        self.__dbg__ = debug

    def exec(self):
        """ Excute the priting of a tree

        This keeps compatbility with the original LopperTreePrinter
        implementation that used callback to print a tree. They were
        triggered when exec() was called on the tree.

        We no longer use those callbacks, but we implement exec()
        so that existing code need not change.

        Args:
            None

        Returns:
            Nothing
        """

        # save the current / start nodes, since they'll be
        # changed/reset by the reolve
        start_save = self.__start_node__
        current_save = self.__current_node__

        super().resolve()

        # restore them
        self.__start_node__ = start_save
        self.__current_node__ = current_save

        if self.__start_node__ != "/":
            self.__nodes__[self.__start_node__].print(self.output)
        elif self.__current_node__ != "/":
            self.__nodes__[self.__current_node__].print( self.output )
        else:
            self.print( self.output )

    def reset(self, output_file=sys.stdout ):
        """reset the output of a printer

        closes the existing output_file (if not stdout) and opens a new
        output_file (if not stdout)

        Args:
            output_file (string,optional): name of file to open for output, default is stdout

        Returns:
            Nothing
        """
        super().reset()

        if type(self.output) != str:
            output_name = self.output.name
        else:
            output_name = ""

        if self.output != sys.stdout and output_name != '<stdout>':
            self.output.close()

        if type(output_file) != str:
            output_name = output_file.name
        else:
            output_name = output_file

        if output_file != sys.stdout and output_name != '<stdout>':
            try:
                self.output = open( output_file, "w" )
            except Exception as e:
                lopper.log._warning( f"could not open {output_file} as output: {e}" )
        else:
            self.output = output_file
