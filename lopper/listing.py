#/*
# * Copyright (c) 2026 AMD Inc. All rights reserved.
# *
# * Author:
# *       Bruce Ashfield <bruce.ashfield@amd.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

"""
Listing - what assists and lops lopper can find, and what each says it is.

Nothing here is a registry and nothing is required of an assist or a lop
to appear. An entry is built from what the file already declares:

  - an assist says which ids it answers in is_compat(), and may describe
    itself in a module docstring and a usage() routine
  - a lop says what it is in its content: the lop compatible that makes it
    a lop at all, the operations it holds, and a Description in its header
    comment if it has one

A file's name is shown, since that is how it is asked for on the command
line, but it is never what decides whether or how something is listed. An
entry with nothing to say for itself is still listed, with those fields
empty.
"""

import ast
import json
import os
import re
import subprocess
import sys

LOP_COMPATIBLE = "system-device-tree-v1,lop"

_LOP_EXTENSIONS = ( ".dts", ".dtsi", ".lop", ".yaml", ".json" )
_LOP_KIND_RE = re.compile( re.escape(LOP_COMPATIBLE) + r",([a-zA-Z0-9][a-zA-Z0-9_\-]*)" )
_MATCH_FUNCTIONS = ( "search", "match", "fullmatch" )


def _unique_dirs( directories ):
    """The directories that exist, in order, each once."""
    seen = []
    for d in directories:
        if not d:
            continue
        real = os.path.realpath( d )
        if os.path.isdir( real ) and real not in seen:
            seen.append( real )
    return seen


def _first_line( text ):
    for line in (text or "").strip().splitlines():
        if line.strip():
            return line.strip()
    return ""


def _is_compat_function( tree ):
    """The module's is_compat(), if it is the assist kind.

    An assist's is_compat() takes the node and the id being offered, and
    answers with the routine to run. A helper that merely shares the name
    and answers yes or no is not one.
    """
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "is_compat":
            if len(node.args.args) != 2:
                return None
            for sub in ast.walk( node ):
                if isinstance(sub, ast.Return) and isinstance(sub.value, (ast.Name, ast.Attribute)):
                    return node
            return None
    return None


def _declared_ids( function ):
    """The ids an is_compat() names as string literals, in source order.

    These are the patterns handed to re.search() and friends, and strings
    compared against directly. An id that is put together at run time
    cannot be seen this way, and is not guessed at.
    """
    ids = []

    def note( node ):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
            if node.value not in ids:
                ids.append( node.value )

    for sub in ast.walk( function ):
        if isinstance(sub, ast.Call):
            func = sub.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _MATCH_FUNCTIONS and sub.args:
                note( sub.args[0] )
        elif isinstance(sub, ast.Compare):
            note( sub.left )
            for comparator in sub.comparators:
                note( comparator )
    return ids


# Run in a separate interpreter by _usage_texts(). For each assist it is
# given: set the search path up the way lopper does before it runs one, load
# it the way lopper does, call usage() and keep what it printed.
_USAGE_LOADER = r"""
import contextlib, importlib.util, io, json, os, sys
from importlib.machinery import SourceFileLoader

# mirrors lopper.load_source(); kept here because this usage probe runs in a
# separate interpreter that must not import lopper before the assists do.
# Keep in sync with lopper/__init__.py.
def load_source( name, path ):
    loader = SourceFileLoader( name, path )
    if sys.version_info < ( 3, 15 ):
        return loader.load_module()
    spec = importlib.util.spec_from_loader( name, loader )
    module = importlib.util.module_from_spec( spec )
    sys.modules[name] = module
    try:
        loader.exec_module( module )
    except BaseException:
        del sys.modules[name]
        raise
    return module

lopper_directory = sys.argv[1]
paths = json.loads( sys.argv[2] )

# "import lopper" in an assist has to find this lopper
sys.path.insert( 0, os.path.dirname(lopper_directory) )

for path in paths:
    for p in ( lopper_directory, os.path.join(lopper_directory, "assists"),
               os.path.dirname(path) ):
        if p not in sys.path:
            sys.path.append( p )
    captured = io.StringIO()
    error = None
    try:
        with contextlib.redirect_stdout( captured ), contextlib.redirect_stderr( captured ):
            module = load_source( os.path.basename(path), path )
            module.usage()
    except KeyboardInterrupt:
        raise
    except BaseException as e:
        # BaseException: a usage() that ends in sys.exit() is common, and
        # its text is still wanted
        if not ( isinstance(e, SystemExit) and captured.getvalue().strip() ):
            error = type(e).__name__ + ": " + str(e)
    # one line per assist, written as it is done, so that an assist which
    # takes the interpreter down does not take the earlier results with it
    result = { path: [ None if error else captured.getvalue().strip(), error ] }
    sys.__stdout__.write( "\n" + sys.argv[3] + json.dumps(result) + "\n" )
    sys.__stdout__.flush()
"""

_USAGE_MARK = "lopper-listing-usage:"


def _usage_texts( paths ):
    """Return what usage() prints for each assist in ``paths``.

    Returns a dict of path to (text, error).

    usage() prints, so the only way to have its text is to load the module
    and call it. That is done in a separate interpreter. Loading an assist
    runs it: it changes the module search path, and many assists register
    a logger as they are imported, which redirects log messages for the
    rest of the process. None of that may happen to a process that only
    asked for a listing, and it cannot be reliably undone afterwards.

    The assists are loaded one after another in that one interpreter,
    which is how lopper loads several in a run. An assist that cannot be
    loaded -- a dependency that is not installed, say -- is reported and
    the rest carry on.
    """
    if not paths:
        return {}

    lopper_directory = os.path.dirname( os.path.realpath(__file__) )
    try:
        child = subprocess.run( [ sys.executable, "-c", _USAGE_LOADER, lopper_directory,
                                  json.dumps(paths), _USAGE_MARK ],
                                capture_output = True, text = True )
    except OSError as e:
        return { p: (None, f"{type(e).__name__}: {e}") for p in paths }

    results = {}
    for line in child.stdout.splitlines():
        if line.startswith( _USAGE_MARK ):
            results.update( json.loads( line[len(_USAGE_MARK):] ) )

    # An assist that took the interpreter down with it leaves no result for
    # itself or for any that were to follow.
    texts = {}
    for p in paths:
        if p in results:
            texts[p] = tuple( results[p] )
        else:
            texts[p] = ( None, f"the loader exited ({child.returncode}) before reaching it" )
    return texts


def list_assists( directories, load = True ):
    """Return an entry for each assist found in ``directories``.

    Args:
       directories (list of strings): directories to look in, in the order
                                      lopper searches them. Not recursive.
       load (bool, optional): load each assist that has a usage() routine
                              to capture its text. That is done in a
                              separate interpreter, so nothing is loaded
                              into this one either way. When False nothing
                              is run at all and "usage" is left as None.

    Returns:
       list of dict, sorted by name. Each has:
          name         the file's stem, which is what "-- <name>" asks for
          path         where it was found
          ids          the ids its is_compat() names, as written
          description  first line of the module docstring, or ""
          has_usage    whether it defines usage()
          usage        what usage() prints, or None
          error        why it could not be read or loaded, or None
    """
    entries = []
    found = set()
    for d in _unique_dirs( directories ):
        for filename in sorted( os.listdir(d) ):
            if not filename.endswith( ".py" ):
                continue
            path = os.path.join( d, filename )
            name = filename[:-3]
            if not os.path.isfile( path ):
                continue

            try:
                with open( path, encoding="utf-8" ) as f:
                    source = f.read()
            except (OSError, UnicodeDecodeError) as e:
                continue
            if "def is_compat" not in source:
                continue

            # the first one found is the one lopper would run
            if name in found:
                continue

            entry = { "name": name, "path": path, "ids": [], "description": "",
                      "has_usage": False, "usage": None, "error": None }
            try:
                tree = ast.parse( source )
            except SyntaxError as e:
                entry["error"] = f"could not be read: {e.msg} (line {e.lineno})"
                found.add( name )
                entries.append( entry )
                continue

            function = _is_compat_function( tree )
            if function is None:
                continue

            found.add( name )
            entry["ids"] = _declared_ids( function )
            entry["description"] = _first_line( ast.get_docstring(tree) )
            entry["has_usage"] = any( isinstance(n, ast.FunctionDef) and n.name == "usage"
                                      for n in tree.body )
            entries.append( entry )

    if load:
        texts = _usage_texts( [ e["path"] for e in entries if e["has_usage"] ] )
        for entry in entries:
            if entry["path"] in texts:
                entry["usage"], error = texts[entry["path"]]
                if error:
                    entry["error"] = "could not be loaded: " + error

    return sorted( entries, key = lambda e: e["name"] )


def _lop_description( text ):
    """The Description a lop gives itself in its header comment, or "".

    Reads the block that starts at a "Description:" line and runs to the
    next blank line, the next "Heading:" line or the end of the comment,
    with comment markers and list dashes removed. Only comment lines are
    read: a description is something said about the lop, not part of it.
    """
    lines = []
    collecting = False
    for raw in text.splitlines()[:80]:
        if not re.match( r"^\s*(/\*|\*|//|#)", raw ):
            if collecting:
                break
            continue
        line = re.sub( r"^\s*(/\*+|\*+/|\*|//|#)\s?", "", raw ).rstrip()
        line = re.sub( r"\s*\*+/\s*$", "", line )
        if not collecting:
            m = re.match( r"\s*Description:\s*(.*)$", line )
            if m:
                collecting = True
                if m.group(1).strip():
                    lines.append( m.group(1).strip() )
            continue
        if not line.strip() or re.match( r"\s*[A-Z][A-Za-z ]*:\s*$", line ):
            break
        lines.append( re.sub( r"^\s*-\s+", "", line ).strip() )
    return " ".join( lines )


def list_lops( directories ):
    """Return an entry for each lop file found in ``directories``.

    A file is a lop because its content carries the lop compatible, which
    is how lopper itself decides. Its extension only limits which files
    are opened.

    Args:
       directories (list of strings): directories to look in. Not recursive.

    Returns:
       list of dict, sorted by name. Each has:
          name         the file name
          path         where it was found
          operations   the lop operations it holds, e.g. "modify", "assist-v1"
          description  the Description from its header comment, or ""
    """
    entries = []
    found = set()
    for d in _unique_dirs( directories ):
        for filename in sorted( os.listdir(d) ):
            if not filename.endswith( _LOP_EXTENSIONS ) or filename in found:
                continue
            path = os.path.join( d, filename )
            if not os.path.isfile( path ):
                continue
            try:
                with open( path, encoding="utf-8", errors="replace" ) as f:
                    text = f.read()
            except OSError:
                continue
            if LOP_COMPATIBLE not in text:
                continue

            found.add( filename )
            operations = []
            for kind in _LOP_KIND_RE.findall( text ):
                if kind not in operations:
                    operations.append( kind )
            entries.append( { "name": filename, "path": path,
                              "operations": sorted(operations),
                              "description": _lop_description(text) } )

    return sorted( entries, key = lambda e: e["name"] )


def _wrap( text, indent, width = 78 ):
    words, lines, current = text.split(), [], ""
    for word in words:
        if current and len(current) + 1 + len(word) > width - indent:
            lines.append( current )
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append( current )
    return ("\n" + " " * indent).join( lines )


def format_text( assists = None, lops = None ):
    """Render listings for a person to read."""
    out = []
    if assists is not None:
        out.append( f"assists ({len(assists)}):" )
        for e in assists:
            out.append( "" )
            out.append( f"  {e['name']}" )
            ids = ", ".join( e["ids"] ) if e["ids"] else "(none declared as literals)"
            out.append( f"      answers: {_wrap(ids, 15)}" )
            if e["description"]:
                out.append( f"      {_wrap(e['description'], 6)}" )
            if e["error"]:
                out.append( f"      {_wrap(e['error'], 6)}" )
            elif e["has_usage"]:
                out.append( f"      usage: {_first_line(e['usage']) or 'yes'}" )
    if lops is not None:
        if out:
            out.append( "" )
        out.append( f"lops ({len(lops)}):" )
        for e in lops:
            out.append( "" )
            out.append( f"  {e['name']}" )
            if e["operations"]:
                out.append( f"      operations: {_wrap(', '.join(e['operations']), 18)}" )
            if e["description"]:
                out.append( f"      {_wrap(e['description'], 6)}" )
    return "\n".join( out ) + "\n"


def format_json( assists = None, lops = None ):
    """Render listings for a tool to read."""
    data = {}
    if assists is not None:
        data["assists"] = assists
    if lops is not None:
        data["lops"] = lops
    return json.dumps( data, indent = 2 ) + "\n"
