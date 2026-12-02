#/*
# * Copyright (c) 2026 AMD Inc. All rights reserved.
# *
# * Author:
# *       Bruce Ashfield <bruce.ashfield@amd.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

"""
Data search path - where lopper looks for data it does not carry itself.

Bindings, schemas and upstream device tree sources can live outside the
lopper repository: in a separate checkout, an installed data package, or a
directory a flow provides. A data root is a directory holding one or more
of those collections as subdirectories, and the roots are searched in a
fixed order.

Roots, lowest to highest priority:

1. User data directory ($XDG_CONFIG_HOME/lopper, default ~/.config/lopper)
2. LOPPER_DATA_PATH environment variable (colon separated, later wins)
3. Roots registered by the caller (--data-dir, in the order given)

What lopper bundles is not a root. The bundled collections do not share a
parent directory, so each consumer passes its own bundled directory and it
is placed below every root. An external copy therefore overrides the
bundled one, and nothing external is ever required.
"""

import os
from typing import List, Optional

import lopper.log

DATA_PATH_ENV = 'LOPPER_DATA_PATH'

# Roots registered at run time (--data-dir). Kept in the order registered.
_registered_roots: List[str] = []


def add_data_root(path: str) -> None:
    """Register a data root at the highest priority.

    A root that is not a directory is reported and not registered: it was
    named explicitly, so its absence is worth saying out loud, but data
    roots are never required and it is not an error.
    """
    if not os.path.isdir(path):
        lopper.log._warning(f"data directory {path} not found, ignoring")
        return
    real = os.path.realpath(path)
    if real in _registered_roots:
        _registered_roots.remove(real)
    _registered_roots.append(real)


def clear_data_roots() -> None:
    """Forget every root registered with add_data_root()."""
    del _registered_roots[:]


def data_roots() -> List[str]:
    """Return the data roots that exist, lowest priority first.

    A root named more than once keeps its highest-priority position.
    """
    candidates = []

    xdg_config = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    user_root = os.path.join(xdg_config, 'lopper')
    if os.path.isdir(user_root):
        candidates.append(user_root)

    for p in (os.environ.get(DATA_PATH_ENV) or '').split(':'):
        p = p.strip()
        if not p:
            continue
        if os.path.isdir(p):
            candidates.append(p)
        else:
            lopper.log._warning(f"{DATA_PATH_ENV}: {p} not found, ignoring")

    candidates.extend(_registered_roots)

    roots: List[str] = []
    for c in candidates:
        real = os.path.realpath(c)
        if real in roots:
            roots.remove(real)
        roots.append(real)
    return roots


def data_dirs(subdir: str, bundled: Optional[str] = None) -> List[str]:
    """Return every directory holding the collection ``subdir``.

    The result is ordered lowest priority first: the bundled directory, if
    one is given and exists, then ``<root>/<subdir>`` for each data root
    that has it. A consumer that loads the directories in order and lets a
    later entry replace an earlier one gets the override behaviour.
    """
    dirs: List[str] = []
    if bundled and os.path.isdir(bundled):
        dirs.append(os.path.realpath(bundled))
    for root in data_roots():
        candidate = os.path.join(root, subdir)
        if os.path.isdir(candidate):
            real = os.path.realpath(candidate)
            if real in dirs:
                dirs.remove(real)
            dirs.append(real)
    return dirs


def data_find(relpath: str, subdir: str, bundled: Optional[str] = None) -> Optional[str]:
    """Return the highest-priority copy of ``relpath`` in ``subdir``.

    ``relpath`` is relative to the collection directory and may name a file
    or a directory. None is returned when no copy exists anywhere.
    """
    for d in reversed(data_dirs(subdir, bundled)):
        candidate = os.path.join(d, relpath)
        if os.path.exists(candidate):
            return candidate
    return None
