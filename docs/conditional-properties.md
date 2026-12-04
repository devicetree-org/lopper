# Conditional Properties and Overlay Trees

Lopper supports **conditional properties** and **conditional nodes** in YAML
system device tree files using a sigil syntax.  These allow a single YAML file
to describe multiple OS or configuration variants; each variant produces a
separate, fully-resolved device tree at processing time without modifying the
base tree.

---

## Sigil Syntax

Property keys and node names may carry one or more `!`-delimited sigils:

```
property-name!condition1!condition2!merge-scheme
node-name!condition
```

### Sigil segments

Each segment after the first `!` is classified independently:

| Segment | Meaning |
|---------|---------|
| Any name that is **not** a merge scheme keyword | Condition name (e.g. `linux`, `zephyr`, `secure`) |
| `replace` | Merge scheme: replace the base value (default) |
| `append` | Merge scheme: append overlay value to base value |
| `prepend` | Merge scheme: prepend overlay value before base value |
| `delete` | Merge scheme: remove the property from the overlay tree |

Multiple conditions and a merge scheme may appear together in any order.
`!` is not a legal character in DT property or node names, so it is
unambiguous as a delimiter.

**A merge scheme applies to a property only.** The schemes above describe how
to combine a property's *value* with the one already there, and a node has no
value to combine, so a node name takes conditions and nothing else:

```yaml
linux-only-node!linux:        # a conditional node -- supported
  status: "okay"

some-node!replace:            # NOT a subtree replacement; the scheme is ignored
  ...
```

There is no way to replace or delete a node from YAML. A node sigil that
carries a scheme segment has it discarded, so `partitions!replace:` adds to
whatever is already at `partitions` rather than replacing it.

### Examples

```yaml
cpus:
  cpu@0:
    compatible: base-cpu

chosen:
  # 'bootargs' is present in both overlay trees; scheme is append
  bootargs: "console=ttyPS0,115200"
  bootargs!linux!append: "root=/dev/mmcblk0p2 rw"
  bootargs!zephyr!append: "CONFIG_DEBUG=y"

  # 'stdout-path' is unconditional — same in all trees
  stdout-path: "serial0:115200n8"

  # A whole node present only in the linux overlay tree
  linux-only-node!linux:
    status: "okay"
```

After parsing, the base tree contains `bootargs: "console=ttyPS0,115200"` and
`stdout-path`.  The `linux` overlay tree additionally has
`bootargs: "console=ttyPS0,115200 root=/dev/mmcblk0p2 rw"` and
`linux-only-node`.  The `zephyr` overlay tree has
`bootargs: "console=ttyPS0,115200 CONFIG_DEBUG=y"`.

---

## Accessing Overlay Trees

The `overlay_tree(name)` method on `LopperTree` returns a fully merged,
self-contained copy of the base tree with the named condition applied:

```python
linux_tree  = sdt.tree.overlay_tree('linux')
zephyr_tree = sdt.tree.overlay_tree('zephyr')
```

The result is a normal `LopperTree` — no hidden state, no view contexts.
The base tree is never modified.  Results are lazy-built and cached on first
call.

If no overlay has been registered for the given name, `overlay_tree()` returns
`None`.

---

## Automatic Activation via `lopper,activate`

When using the `domain_access` assist, add a `lopper,activate` property to
the domain node to automatically select the correct overlay tree before any
domain processing begins:

```yaml
domains:
  linux-domain:
    compatible: openamp,domain-v1
    lopper,activate: linux
    cpus: ...
    memory: ...

  zephyr-domain:
    compatible: openamp,domain-v1
    lopper,activate: zephyr
    cpus: ...
    memory: ...
```

`core_domain_access()` reads `lopper,activate`, calls
`sdt.tree.overlay_tree(name)`, and uses the merged result for all subsequent
ref-counting, memory filtering, chosen node injection, and pruning.  If
`lopper,activate` is absent, `os,type` is used as a fallback so existing
domain YAML files work without modification.

---

## Per-Domain Driver Binding ("OpenAMP Pattern")

Sigils may appear on any node in the tree, not just nodes under `/domains/`.
This is the common case when a device needs different kernel bindings depending
on which OS owns it:

```yaml
# system-device-tree.yaml

axi:
  timer@f1e90000:
    compatible: "cdns,ttc"          # base — RPU baremetal and default domains
    compatible!linux: "uio"         # linux overlay replaces with UIO binding

domains:
  APU_Linux:
    compatible: openamp,domain-v1
    lopper,activate: linux          # selects overlay_tree('linux')
    cpus: ...
    memory: ...

  RPU1_BM:
    compatible: openamp,domain-v1
    # no lopper,activate — base tree used; compatible stays "cdns,ttc"
    cpus: ...
    memory: ...
```

When `domain_access` processes `APU_Linux` it calls `overlay_tree('linux')`;
the resulting tree has `compatible = "uio"` at `/axi/timer@f1e90000`.
When it processes `RPU1_BM` the base tree is used and `compatible` is still
`"cdns,ttc"`.

The base tree is never modified.  Each domain gets a clean, independent view
of the same source YAML.

---

## Multi-Pass Workflows

In many build pipelines the YAML-to-DTS translation and the domain processing
are separate lopper invocations.  By default, lopper automatically preserves
sigil overlay data across exactly two passes:

**Pass 1 — YAML translation:**
```bash
lopper -f --permissive --enhanced \
    -i base.yaml -i overrides.yaml \
    system-top.dts intermediate.dts
```

Lopper embeds the condition registry as a `/__lopper-overlays__` node inside
`intermediate.dts`.  No extra files or flags are needed.

**Pass 2 — domain processing:**
```bash
lopper -f --permissive \
    intermediate.dts APU_Linux.dts \
    -- domain_access -t /domains/APU_Linux
```

Lopper deserialises `/__lopper-overlays__` on load, making
`overlay_tree('linux')` available to `domain_access`.  The node is removed
before `APU_Linux.dts` is written so the final output is clean.

### Preserving overlays across more than two passes

For pipelines with additional intermediate steps, pass `--emit-embedded-overlays`
to any non-final invocation to re-embed the overlay registry into that pass's
output:

```bash
lopper -f --permissive --emit-embedded-overlays \
    intermediate.dts intermediate2.dts \
    -- some_transform

lopper -f --permissive \
    intermediate2.dts APU_Linux.dts \
    -- domain_access -t /domains/APU_Linux
```

### Alternative: YAML sidecar

`--emit-overlay-sidecar` writes `<out>.overlays.yaml` alongside the output DTS.
Feed it with `-i` on subsequent passes.  Unlike the embedded node, the sidecar
preserves merge schemes (`append`/`prepend`/`delete`) with full fidelity since
it round-trips through the sigil parser:

```bash
# Pass 1: emit intermediate.dts + intermediate.overlays.yaml
lopper -f --permissive --enhanced --emit-overlay-sidecar \
    -i base.yaml -i overrides.yaml \
    system-top.dts intermediate.dts

# Pass 2: feed the sidecar explicitly
lopper -f --permissive \
    -i intermediate.overlays.yaml \
    intermediate.dts APU_Linux.dts \
    -- domain_access -t /domains/APU_Linux
```

### Alternative: per-condition DTS overlay files

`--emit-overlay-dtso` writes one `<out>.<condition>.dtso` file per condition.
These are standard DTS overlay files and can be inspected or fed with `-i`.

The file carries whatever the condition contributes: properties of any width,
child nodes below the fragment target, the labels on them, and references
written as `<&label>` so that they still resolve on the way back in. The one
thing that cannot survive is the merge scheme — `append`, `prepend` and
`delete` have no equivalent in a DTS overlay, so every property override is
emitted as a replace. Use the sidecar instead where that matters.

A node with no label is skipped with a warning rather than emitted, since
there is no way to name it as a fragment target.

### Summary of overlay emit options

| Flag | Output | Merge schemes preserved | Notes |
|------|--------|------------------------|-------|
| *(default)* | `/__lopper-overlays__` in output DTS | Yes | Automatic two-pass; removed in final output |
| `--emit-embedded-overlays` | `/__lopper-overlays__` in output DTS | Yes | Re-embeds on every pass; use for >2-pass pipelines |
| `--emit-overlay-sidecar` | `<out>.overlays.yaml` | Yes | Full sigil fidelity; feed with `-i` |
| `--emit-overlay-dtso` | `<out>.<cond>.dtso` per condition | No (replace only) | Human-readable; standard DTS overlay format; feed with `-i` |

All emit options only affect DTS (`.dts`/`.dtsi`) output; YAML and JSON output
formats are unaffected.

---

## DTS Overlay Files

DTS overlay files (containing `&label { ... }` syntax) are handled by the same
mechanism.  Lopper compiles each overlay file as a standalone plugin, registers
its nodes under `overlay_subtrees[stem]` (where `stem` is the filename without
extension), and makes them accessible via `sdt.tree.overlay_tree(stem)`.

```bash
lopper system-top.dts output.dts -i my-overlay.dtso
```

```python
# Inside an assist:
pl_tree = sdt.tree.overlay_tree('my-overlay')
```

---

## Complete YAML Example

```yaml
# system-device-tree.yaml

cpus:
  cpu@0:
    compatible: "arm,cortex-a53"
    device_type: "cpu"

chosen:
  # Base bootargs — in every tree
  bootargs: "earlycon clk_ignore_unused"

  # Linux appends its specific args
  bootargs!linux!append: "root=/dev/mmcblk0p2 rootwait rw"

  # Zephyr uses a completely different value (replace is default)
  bootargs!zephyr: "zephyr.hello"

  # stdout-path is unconditional
  stdout-path: "serial0:115200n8"

domains:
  linux-domain:
    compatible: "openamp,domain-v1"
    lopper,activate: linux
    cpus:
      - cluster: cpu0
        cpumask: 0xf
        mode:
          secure: false
          el: 0x1
    memory:
      - start: 0x40000000
        size: 0x40000000

  zephyr-domain:
    compatible: "openamp,domain-v1"
    lopper,activate: zephyr
    cpus:
      - cluster: cpu0
        cpumask: 0x1
        mode:
          secure: false
          el: 0x1
    memory:
      - start: 0x10000000
        size: 0x10000000
```

Running lopper with `gen_domain_dts` for the `linux-domain` will produce a
tree with `bootargs: "earlycon clk_ignore_unused root=/dev/mmcblk0p2 rootwait rw"`.
The `zephyr-domain` run will produce `bootargs: "zephyr.hello"`.  Neither
run modifies the original system device tree.

---

## Declaring a node label: `<<label`

dtc writes a label on the declaration line, where it has nothing to collide
with:

```dts
cma_pool: cma@20000000 { ... };
```

YAML has no equivalent position -- the mapping key is the only thing that
declares a node -- so the label is given as a directive inside the node:

```yaml
reserved-memory:
  cma@20000000:
    <<label: cma_pool
    compatible: shared-dma-pool

consumer@a0000000:
  memory-region:
    - "&cma_pool"
```

which emits:

```dts
cma_pool: cma@20000000 { ... };
...
memory-region = <&cma_pool>;
```

`<<` is lopper's directive namespace, shared with the `<<+` and `<<*` merge
tokens. It cannot be confused with device tree data because `<` is not a legal
character in a DT name. Bare `<<` is YAML's own merge key, so the namespace
always carries a suffix.

Rules:

- **Nodes only.** A property cannot have a label.
- **Declaring it is the whole trigger.** The label is applied to the node and
  emitted in the DTS whether or not anything references it.
- **The name must be a usable DT label**, matching `[a-zA-Z_][a-zA-Z0-9_]*`.
  A value that cannot be one is an error naming the node, rather than DTS that
  dtc rejects later.
- **No sigils.** A label belongs to the node, so it is neither conditional nor
  merged. A conditional *node* may of course carry one:
  ```yaml
  cma@20000000!linux:
    <<label: cma_pool
  ```

### A property named `label` is not a label

`label` is a standard binding property -- `fixed-partitions`, `leds`, `iio` and
others define it as a human readable name -- so it is emitted as the string
property it is:

```yaml
partition@0:
  label: "Image Selector"     # stays a property
```

```dts
partition@0 {
    label = "Image Selector";
};
```

Earlier versions promoted it to a node label, which produced
`Image Selector: partition@0 {` and would not compile. Values that happened to
be valid identifiers compiled but still acquired a label nobody asked for.

### `lopper-label-*`

Reserved for lopper's own use. `_label_translate()` writes one when reading a
`.dts`, because libfdt has no concept of a label and it has to travel as a
property; assists inject one when they rename a node and need the original
name preserved. These are promoted, being unambiguously labels. Do not write
them by hand -- use `<<label`.

---

## Device tree content in a YAML input: `<<dts`

A YAML input is joined to the tree **after** the system device tree has been
compiled. That order has a consequence: a label that only a YAML input defines
does not exist while dtc is resolving the tree's own references. A reference
written in the system device tree's dts to such a label cannot be resolved,
whichever way round the inputs are given:

```dts
/* in the system device tree */
zyxclmm_drm {
    memory-region = <&cma_reserved>;   /* cma_reserved is not in the tree */
};
```

```yaml
# in a yaml input, joined after the tree is compiled: too late for dtc
reserved-memory:
  cma_reserved@800000000:
    <<label: cma_reserved
```

YAML is not a second device tree source language, and lopper does not go back
and repair the reference. What an input can do is say that part of it **is**
device tree content. A top-level `<<dts` node wraps it:

```yaml
<<dts:
  reserved-memory:
    "#address-cells": 2
    "#size-cells": 2
    ranges: true
    cma_reserved@800000000:
      <<label: cma_reserved
      compatible: shared-dma-pool
      start: 0x800000000
      size: 2GB

domains:
  APU_Linux:
    compatible: openamp,domain-v1
    reserved-memory:
      - cma_reserved@800000000
```

Everything under `<<dts` is lifted out, written as dts and compiled together
with the system device tree, as if it had been included from it. dtc sees the
label in the same compile as the reference, and resolves it. The rest of the
input -- `domains` above -- is joined as YAML in the usual way, and can refer
to the nodes that were under `<<dts`.

An input that holds `<<dts` is read as part of the tree whether or not it also
describes a domain.

### What is expanded

The content is still written in YAML, so it gets the mechanical expansions
YAML shorthand is for. Nothing that depends on what a node means is done at
this point.

| Written | Becomes |
|---------|---------|
| `start` and `size` | `reg`, split into the cells the parent's `#address-cells` and `#size-cells` state |
| `size: 2GB` | a number (powers of 1024) |
| `"&label"` | a reference, `<&label>`, that dtc resolves. It may name a node in the content or in the system device tree, and may sit beside numbers: `["&clk", 5]` |
| `<<label: name` | the node's label, as everywhere else |

### What is refused

Content that cannot be written faithfully as dts stops the run, naming the
node. Nothing is defaulted, guessed or truncated.

- **`start` without `size`**, or the other way round, or either together with
  `reg`.
- **`start` and `size` under a parent that does not state its cells** inside
  the content. The system device tree has not been read at this point, so the
  counts cannot be taken from there. State them, or give `reg`.
- **A number that does not fit a 32-bit cell.** dtc would truncate it. Write it
  as the cells it occupies: `[0x8, 0x0]`.
- **Conditions** (`node!linux`, `status!linux`) and `lopper-overlays`. They
  describe a tree that may or may not come to be, which dts cannot say. Keep
  them outside `<<dts`.
- **`<<dts` anywhere but the top level**, or holding properties directly.
- **`<<dts` in a lop file, or with a YAML system device tree.** There is no dts
  being compiled for the content to go with.

### How it merges

A node under `<<dts` that the system device tree also defines is merged by dtc,
the way dts merges any node that appears twice: the content comes last, so a
property it gives replaces the tree's. That is dts behaviour and differs from
how joined YAML is merged, which is one more reason to keep the wrapper to
content that really is device tree source.

A bare name in a phandle property (`interrupt-parent: gic`) is left as it is
written. Inside `<<dts`, write the reference explicitly: `"&gic"`.
