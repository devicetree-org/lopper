#/*
# * Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

"""Optional OpenAMP resource-table extension for Zephyr linker policy."""

SECTION_NAMES = {"resource_table"}
FIXED_OFFSET_SECTIONS = SECTION_NAMES
RESOURCE_METADATA_SIZE = 0x18


def render_resource_table(section):
    """Render the live resource table and Xilinx remoteproc attach record."""
    address = f"ORIGIN({section.memory})"
    if section.offset is not None:
        address += f" + 0x{section.offset:x}"
    return (
        f"    .resource_table_metadata ORIGIN({section.memory}) :",
        "    {",
        "        LONG(1)",
        "        LONG(0x78616d70)",
        "        LONG(0x879e928f)",
        "        LONG(__resource_table_end - __resource_table_start)",
        "        QUAD(__resource_table_start)",
        f"    }} > {section.memory}",
        f"    .resource_table {address} : SUBALIGN(4)",
        "    {",
        "        __resource_table_start = .;",
        "        KEEP(*(.resource_table))",
        "        __resource_table_end = .;",
        f"    }} > {section.memory}",
        '    ASSERT(SIZEOF(.resource_table_metadata) == 0x18,',
        '           "OpenAMP metadata must be 24 bytes")',
        '    ASSERT(SIZEOF(.resource_table) >= 16,',
        '           "OpenAMP resource table is missing or truncated")',
        '    ASSERT(__resource_table_start >=',
        '           ADDR(.resource_table_metadata) + SIZEOF(.resource_table_metadata),',
        '           "OpenAMP resource table overlaps metadata")',
        f'    ASSERT(__resource_table_end <= ORIGIN({section.memory}) + LENGTH({section.memory}),',
        '           "OpenAMP resource table exceeds its memory region")',
    )
