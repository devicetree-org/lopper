#/*
# * Copyright (c) 2020 -2026 Xilinx Inc. All rights reserved.
# *
# * Author:
# *       Appana Durga Kedareswara rao <appana.durga.rao@xilinx.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

import sys
import os
import re
import lopper_lib
import common_utils as utils

from baremetalconfig_xlnx import scan_reg_size, get_cpu_node, get_label
from common_utils import to_cmakelist
from openamp_xlnx import (
    LIBMETAL_D_TO_D,
    RPMSG_D_TO_D,
    xlnx_openamp_get_ddr_elf_load,
    xlnx_openamp_get_tcm_elf_load_nodes,
)
from xlnx_rpu_linker import (
    LayoutError,
    default_section_regions,
    elfload_tcm_sections,
    find_linker_domain,
    r52_tcm_regions_snippet,
    resolve_placement,
    section_cmake_variables,
)
from lopper.log import _init, _warning, _info, _error, _debug, _level

sys.path.append(os.path.dirname(__file__))

_init(__name__)

def is_compat( node, compat_string_to_test ):
    if re.search( "module,baremetallinker_xlnx", compat_string_to_test):
        return xlnx_generate_bm_linker
    return ""


# tgt_node: is the baremetal config top level domain node number
# sdt: is the system device-tree
# options: baremetal application source path
def get_memranges(tgt_node, sdt, options):
    _level(utils.log_setup(options), __name__)
    root_node = sdt.tree[tgt_node]
    root_sub_nodes = root_node.subnodes()
    mem_nodes = []

    #Maintain a static memory IP list this is needed inorder to capture proper ip name in the linker script
    xlnx_memipname = {
        "axi_bram": 0, "ps7_ddr": 0, "psu_ddr": 0,
        "psv_ddr": 0, "mig": 0, "lmb_bram": 0,
        "axi_noc2": 0, "axi_noc": 0,"psu_ocm": 0,
        "psv_ocm": 0, "psx_ocm": 0, "ocm": 0, "ddr4": 0,
        "ddr5": 0, "mig_7series": 0, "ps7_ram": 0,
        "axi_emc": 0, "psu_qspi_linear": 0, "ps7_qspi_linear": 0, "pmc_ram": 0,
        "ddr3": 0, "lpddrmc" : 0, "lpddr": 0, "axi_xspi": 0, "psv_xram": 0
    }
    symbol_node = ""
    for node in root_sub_nodes:
        try:
            if node.name == "__symbols__":
                symbol_node = node
            device_type = node["device_type"].value
            if "memory" in device_type:
                mem_nodes.append(node)
        except:
           pass

    zynqmp_fsbl = None
    try:
        if options['args'][2] == "zynqmp_fsbl":
            zynqmp_fsbl = 1
    except:
        pass

    xparam = False
    try:
        if "xparam" in options['args']:
            xparam = True
    except:
        pass

    # Ensure that the region addresses are always in descending order of addresses
    # This order is necessary to employ the comparison while mapping the available regions.
    versal_noc_region_ranges =  {
        "0x70000000000": "DDR_CH_3", "0x60000000000": "DDR_CH_2", "0x50000000000": "DDR_CH_1",
        "0x20000000000": "DDR_PL_NOC", "0x10000000000": "DDR_LOW_3", "0xC000000000": "DDR_LOW_2",
        "0x47C0000000": "HBM15_PC1", "0x4780000000": "HBM15_PC0", "0x4740000000": "HBM14_PC1", "0x4700000000": "HBM14_PC0",
        "0x46C0000000": "HBM13_PC1", "0x4680000000": "HBM13_PC0", "0x4640000000": "HBM12_PC1", "0x4600000000": "HBM12_PC0",
        "0x45C0000000": "HBM11_PC1", "0x4580000000": "HBM11_PC0", "0x4540000000": "HBM10_PC1", "0x4500000000": "HBM10_PC0",
        "0x44C0000000": "HBM9_PC1", "0x4480000000": "HBM9_PC0", "0x4440000000": "HBM8_PC1", "0x4400000000": "HBM8_PC0",
        "0x43C0000000": "HBM7_PC1", "0x4380000000": "HBM7_PC0", "0x4340000000": "HBM6_PC1", "0x4300000000": "HBM6_PC0",
        "0x42C0000000": "HBM5_PC1", "0x4280000000": "HBM5_PC0", "0x4240000000": "HBM4_PC1", "0x4200000000": "HBM4_PC0",
        "0x41C0000000": "HBM3_PC1", "0x4180000000": "HBM3_PC0", "0x4140000000": "HBM2_PC1", "0x4100000000": "HBM2_PC0",
        "0x40C0000000": "HBM1_PC1", "0x4080000000": "HBM1_PC0", "0x4040000000": "HBM0_PC1", "0x4000000000": "HBM0_PC0",
        "0x800000000": "DDR_LOW_1",
        "0x0": "DDR_LOW_0"
    }

    # Ensure that the region addresses are always in descending order of addresses
    # This order is necessary to employ the comparison while mapping the available regions.
    versal_net_noc2_region_ranges = {
        "0x198000000000" : "DDR_CH_4",
        "0x190000000000" : "DDR_CH_3A",
        "0x188000000000" : "DDR_CH_3",
        "0x180000000000" : "DDR_CH_2A",
        "0x70000000000" : "DDR_CH_2",
        "0x60000000000" : "DDR_CH_1A",
        "0x50000000000" : "DDR_CH_1",
        "0x10000000000" : "DDR_LOW_3",
        "0xC000000000" : "DDR_LOW_2",
        "0x800000000" : "DDR_LOW_1",
        "0x0" : "DDR_LOW_0"
    }

    noc_regions = versal_noc_region_ranges

    # Yocto Machine to CPU compat mapping
    match_cpunode = get_cpu_node(sdt, options)
    if not match_cpunode:
        return
    address_map = match_cpunode.parent["address-map"].value
    all_phandles = {}
    ns = match_cpunode.parent["#ranges-size-cells"].value[0]
    na = match_cpunode.parent["#ranges-address-cells"].value[0]
    cells = na + ns
    tmp = na
    while tmp < len(address_map):
        all_phandles[tmp] = address_map[tmp]
        tmp = tmp + cells + na + 1

    mem_ranges = {}
    lable_names = {}
    # Remove Duplicate memory node referenecs
    mem_nodes = list(dict.fromkeys(mem_nodes))
    for node in mem_nodes:
        # Check whether the memory node is mapped to cpu cluster or not
        indx_list = [index for index,handle in all_phandles.items() if handle == node.phandle]
        addr_list = []
        size_list = []
        fsbl_update_size = False
        label_name = get_label(sdt, symbol_node, node)
        if zynqmp_fsbl and "psu_ddr_0_memory" in label_name:
            val = node['reg'].value
            nac = node.parent["#address-cells"].value[0]
            nsc = node.parent["#size-cells"].value[0]
            total_nodes = int(len(val)/(nac+nsc))
            size = 0
            for i in range(total_nodes):
                reg, sz = scan_reg_size(node, val, i)
                size += sz
            fsbl_update_size = size

        for inx in indx_list:
            start = [address_map[inx+i+1] for i in range(na)]
            size_list.append(address_map[inx+2*na])
            if na == 2 and start[0] != 0:
                reg = int(f"{hex(start[0])}{start[1]:08x}", base=16)
                addr_list.append(reg)
            elif na == 2:
                addr_list.append(start[1])
            else:
                addr_list.append(start[0])

        nac = node.parent["#address-cells"].value[0]
        nsc = node.parent["#size-cells"].value[0]
        val = node['reg'].value
        total_nodes = int(len(val)/(nac+nsc))
        name_list = [name.replace("_", "-") for name in list(xlnx_memipname.keys())]
        try:
            compat = node.propval('compatible')[0]
            match = [mem for mem in name_list if mem in compat]
            for i in range(total_nodes):
                reg, size = scan_reg_size(node, val, i)
                valid_range = [addr for addr in addr_list if reg == addr or addr in range(reg, size-reg)]
                if not valid_range:
                    valid_range = [reg for index, addr in enumerate(addr_list) if reg in range(addr, size_list[index]-addr)]
                if valid_range:
                    key = match[0].replace("-", "_")
                    is_valid_noc_ch = 0
                    if "axi_noc" in key:
                        if "axi_noc2" in key:
                            family = sdt.tree['/'].propval('family')[0]
                            if family != "Versal":
                                noc_regions = versal_net_noc2_region_ranges
                        for region_addr_range in noc_regions.keys():
                            if int(region_addr_range, base=16) <= int(hex(valid_range[0]), base=16):
                                is_valid_noc_ch = noc_regions[region_addr_range]
                                break

                    if is_valid_noc_ch:
                        linker_secname = key + str("_") + is_valid_noc_ch
                        label_name_new = label_name + str("_") + is_valid_noc_ch
                    else:
                        linker_secname = key + str("_") + str(xlnx_memipname[key])
                        label_name_new = label_name + str("_") + str(xlnx_memipname[key])
                        xlnx_memipname[key] += 1

                    if not xparam and (linker_secname in mem_ranges):
                        index_val = str("_") + str(xlnx_memipname[key])
                        linker_secname += index_val
                        label_name_new += index_val
                        xlnx_memipname[key] += 1

                    lable_names[linker_secname] = label_name_new
                    # Update the mem_ranges to account for multiple NoC memory segments within a given region.
                    if is_valid_noc_ch and xparam and (linker_secname in mem_ranges):
                        start_addr, old_size = mem_ranges[linker_secname]
                        new_size = valid_range[0] + size - start_addr
                        mem_ranges.update({linker_secname: [start_addr, new_size]})
                        continue
                    if fsbl_update_size:
                        mem_ranges.update({linker_secname: [valid_range[0], fsbl_update_size]})
                    else:
                        mem_ranges.update({linker_secname: [valid_range[0], size]})
        except KeyError:
            pass
    return mem_ranges, lable_names


def get_unique_memip_list(mem_ranges):
    unique_mem_ip_list = []
    for memip in mem_ranges.keys():
        ip_name = memip.rsplit("_")[0]
        if ip_name not in unique_mem_ip_list:
            unique_mem_ip_list += [ip_name]
    return unique_mem_ip_list


def get_section_placement(sdt, tgt_node, match_cpunode, machine, mem_ranges,
                          lable_names, default_ddr, ddr_range):
    """
    Resolve the RPU section placement from the target's domain linker block
    Parameters:
        sdt(obj)              : SDT
        tgt_node(obj)         : Target node obj
        match_cpunode(obj)    : Target CPU node
        machine(str)          : Target CPU label
        mem_ranges(dict)      : Linker memory ranges
        lable_names(dict)     : Linker memory names
        default_ddr(str)      : Key of the default DDR in mem_ranges
        ddr_range(tuple)      : Start and size of the default DDR region
    Return:
        Placement, or None when no baremetal or FreeRTOS domain with a
        linker block selects the CPU and no OpenAMP or libmetal relation
        loads its firmware into TCM only. Exits on an invalid placement.
    """
    root_node = sdt.tree[tgt_node]
    symbol_node = ""
    for node in root_node.subnodes():
        if node.name == "__symbols__":
            symbol_node = node
            break

    def region_for_node(node):
        label = None
        if node.abs_path.startswith("/reserved-memory"):
            value = node.propval("label", list)
            if value and value != [""] and isinstance(value[0], str):
                label = value[0]
        if not label:
            label = get_label(sdt, symbol_node, node)
        if not label:
            label = node.name.split("@", 1)[0]
        keys = [key for key, name in lable_names.items()
                if name.startswith(f"{label}_")]
        if len(keys) != 1:
            try:
                start, size = scan_reg_size(node, node["reg"].value, 0)
            except Exception:
                return None
            return label, start, size
        start, size = mem_ranges[keys[0]]
        return lable_names[keys[0]], start, size

    try:
        sections = None
        domain = find_linker_domain(sdt.tree, match_cpunode)
        if domain is None:
            # A relation that loads the firmware into TCM only implies
            # the TCM layout over the listed banks.
            tcm_nodes = xlnx_openamp_get_tcm_elf_load_nodes(machine, sdt)
            if not tcm_nodes:
                return None
            domain = find_linker_domain(sdt.tree, match_cpunode,
                                        linker_block=False)
            if domain is None:
                return None
            sections = elfload_tcm_sections(tcm_nodes, match_cpunode)
        placement = resolve_placement(
            sdt.tree, domain, match_cpunode, machine,
            (lable_names[default_ddr], ddr_range[0], ddr_range[1]),
            region_for_node, sections=sections)
    except LayoutError as exc:
        _error(f"baremetallinker_xlnx: {exc}", also_exit=1)
    source = "TCM ELF load of" if sections is not None else "linker block of"
    _info(f"baremetallinker_xlnx: section placement from {source} "
          f"{domain.abs_path} (split mode): " +
          ", ".join(f"{name}={region}"
                    for name, region in placement.sections.items()))
    return placement


# tgt_node: is the baremetal config top level domain node number
# sdt: is the system device-tree
# options: baremetal application source path
def xlnx_generate_bm_linker(tgt_node, sdt, options):
    _level(utils.log_setup(options), __name__)
    mem_ranges,lable_names = get_memranges(tgt_node, sdt, options)
    openamp_config = None
    memtest_config = None
    machine = options['args'][0]
    cpu_ip_name = None
    default_ddr = None
    memip_list = []
    match_cpunode = get_cpu_node(sdt, options)
    if match_cpunode.propval('xlnx,ip-name') != ['']:
        cpu_ip_name = match_cpunode.propval('xlnx,ip-name', list)[0]
    try:
        extra_config = options['args'][2]
        if extra_config == "memtest":
            memtest_config = True
        if extra_config == "openamp":
            openamp_config = True

    except IndexError:
        pass

    src_dir = options['args'][1]
    app_path = utils.get_dir_path(src_dir.rstrip(os.sep))
    appname = utils.get_base_name(app_path)
    yaml_file = os.path.join(app_path, "data", f"{appname}.yaml")

    cmake_file = os.path.join(sdt.outdir, f"{appname.capitalize()}Example.cmake")
    cfd = open(cmake_file, 'a')
    traverse  = False if memtest_config else True
    default_ddr,memtest_config, mb_reset_addr = get_ddr_address(sdt,tgt_node,mem_ranges,match_cpunode,cpu_ip_name,memtest_config,traverse)

    openamp_elfload_start = False
    openamp_elfload_sz = False
    openamp_entry_name = False
    if openamp_config:
        elfload_tuple = xlnx_openamp_get_ddr_elf_load(machine, sdt)
        if elfload_tuple is False:
            _error(f"baremetallinker_xlnx: no OpenAMP ELF-load region for "
                   f"'{machine}'; see the errors above", also_exit=1)
        if elfload_tuple != None:
            openamp_elfload_start = elfload_tuple[0]
            openamp_elfload_sz = elfload_tuple[1]
            openamp_entry_name = elfload_tuple[2]

    if openamp_elfload_sz:
        ddr_range = (openamp_elfload_start, openamp_elfload_sz)
    else:
        ddr_range = tuple(mem_ranges[default_ddr])
    placement = get_section_placement(
        sdt, tgt_node, match_cpunode, machine, mem_ranges, lable_names,
        default_ddr, ddr_range)

    memip_list = []
    for key, value in sorted(mem_ranges.items(), key=lambda e: e[1][1], reverse=traverse):
        # Here skip adding DDR system mem to config if OpenAMP module is set
        if "psu_qspi_linear" in key or "ps7_qspi_linear" in key or "axi_emc" in key or openamp_elfload_sz:
            continue
        start,size = value[0], value[1]
        """
        LMB BRAM initial 80 bytes being used by the linker vectors section in case of Microblaze
        Adjust the size and start address accordingly.
        """
        if "lmb_bram" in key and not "microblaze_riscv" in machine and not "cortex" in machine:
            start += 80
            size -= start
        memip_list.append(key)
        cfd.write("set(%s %s)\n" % (lable_names[key], to_cmakelist([hex(start), hex(size)])))

    if memtest_config:
        default_ddr, memip_list = generate_mem_config(mem_ranges,memtest_config,memip_list,default_ddr,cpu_ip_name)
    if mb_reset_addr:
        cfd.write("set(BASE_VECTOR %s)\n" % mb_reset_addr)
    cfd.write("set(DDR %s)\n" % lable_names[default_ddr])
    if placement is not None:
        sections = placement.cmake_variables()
    else:
        defaults = default_section_regions(
            machine, lable_names[default_ddr], lable_names[default_ddr])
        sections = ([] if defaults is None
                    else section_cmake_variables(defaults))
    section_values = dict(sections)
    cfd.write("set(CODE %s)\n" % section_values.get(
        "CODE", lable_names[default_ddr]))
    cfd.write("set(DATA %s)\n" % section_values.get(
        "DATA", lable_names[default_ddr]))
    for name, value in sections:
        if name not in ("CODE", "DATA"):
            cfd.write("set(%s %s)\n" % (name, value))
    if placement is not None:
        # Tells templates with a fixed legacy layout, such as the
        # openamp-system-reference legacy apps, to follow the sections.
        cfd.write("set(RPU_SECTION_PLACEMENT ON)\n")
    if placement is not None and placement.tcm_regions:
        for bank, value in sorted(placement.tcm_regions.items()):
            cfd.write("set(R52_TCM_%s_REGION %s)\n" % (bank, hex(value)))
        snippet = r52_tcm_regions_snippet(placement.tcm_regions)
        cfd.write('set(R52_TCM_REGIONS "%s")\n' % snippet)
    memip_list = [lable_names[i] for i in memip_list]
    cfd.write("set(TOTAL_MEM_CONTROLLERS %s)\n" % to_cmakelist(memip_list))

    generate_linker_script(mem_ranges,yaml_file,appname,cfd,cpu_ip_name,machine,openamp_config,openamp_elfload_sz,openamp_elfload_start,openamp_entry_name,traverse,lable_names,mb_reset_addr,
                           placement.memory if placement is not None else None,
                           domain_linker_sizes(sdt, match_cpunode),
                           domain_has_ipc_relation(sdt, match_cpunode))

    return True


def domain_has_ipc_relation(sdt, match_cpunode):
    """
    Tell whether the target's domain has an OpenAMP or libmetal relation
    Parameters:
        sdt(obj)              : SDT
        match_cpunode(obj)    : Target CPU node
    Return:
        True when the baremetal or FreeRTOS domain that selects the CPU
        has an RPMsg (openamp,rpmsg-v1) or libmetal (libmetal,ipc-v1)
        relation, otherwise False. Exits when more than one such domain
        selects the CPU.
    """
    try:
        domain = find_linker_domain(sdt.tree, match_cpunode,
                                    linker_block=False)
    except LayoutError as exc:
        _error(f"baremetallinker_xlnx: {exc}", also_exit=1)
    if domain is None:
        return False
    return any(node.propval("compatible", list)[0] in
               (RPMSG_D_TO_D, LIBMETAL_D_TO_D)
               for node in domain.subnodes())


def domain_linker_sizes(sdt, match_cpunode):
    """
    Return the stack and heap sizes the target's domain sets
    Parameters:
        sdt(obj)              : SDT
        match_cpunode(obj)    : Target CPU node
    Return:
        dict with the "stack" and "heap" sizes the baremetal or FreeRTOS
        domain that selects the CPU sets in its linker block
        (linker: { stack_size, heap_size }); missing keys are not set.
        Exits when more than one such domain selects the CPU.
    """
    try:
        domain = find_linker_domain(sdt.tree, match_cpunode,
                                    linker_block=False)
    except LayoutError as exc:
        _error(f"baremetallinker_xlnx: {exc}", also_exit=1)
    sizes = {}
    if domain is None:
        return sizes
    for name in ("stack", "heap"):
        value = domain.propval(f"linker-{name}-size", list)
        if value and value != [""]:
            sizes[name] = value[0]
    return sizes


def rpu_tcm_memory_lines(mem_sec, tcm_memory):
    """
    Apply the TCM regions of a domain linker block to the MEMORY lines
    Parameters:
        mem_sec(str)        : MEMORY lines written so far
        tcm_memory(dict)    : Region name to core-local (origin, length)
    Return:
        mem_sec with each listed region's line replaced, or added when the
        target had no line for it
    """
    for name, (origin, length) in tcm_memory.items():
        line = f'\n\t{name} : ORIGIN = {hex(origin)}, LENGTH = {hex(length)}'
        pattern = re.compile(r'\n\t' + re.escape(name) + r' : [^\n]*')
        if pattern.search(mem_sec):
            mem_sec = pattern.sub(lambda m: line, mem_sec)
        else:
            mem_sec += line
    return mem_sec


def generate_linker_script(mem_ranges,yaml_file,appname,cfd,cpu_ip_name,machine,openamp_config,openamp_elfload_sz,openamp_elfload_start,openamp_entry_name,traverse,lable_names,mb_reset_addr,tcm_memory=None,domain_sizes=None,ipc_remote=False):
    """
    To get generate the linker script
    Parameters:
        mem_ranges(list)           : List of mem ranges
        yaml_file(path)            : Yaml file path
        appname(str)               : Name of the App
        cfd(file obj)              : Cmake file object
        cpu_ip_name(str)           : Cpu ip name
        machine(str)               : Machine name
        openamp_config(bool)       : True or False
        openamp_elfload_sz(int)    : Openamp elf load size
        openamp_elfload_start(int) : Openamp elf start
        openamp_entry_name(str)    : OpenAMP elf entry name
        traverse(bool)             : True or False
        lable_names(list)          : Lable names
        mb_reset_addr(int)         : MicroBlaze reset vector address
        tcm_memory(dict)           : RPU TCM regions of a domain linker
                                     block, or None
        domain_sizes(dict)         : Stack and heap sizes set by the
                                     domain, which take precedence over
                                     every default and the app's
                                     linker_constraints, or None
        ipc_remote(bool)           : The domain has an OpenAMP or libmetal
                                     relation
    Return:
        None
    """
    stack_size = None
    heap_size = None
    user_heap_size = None
    if cpu_ip_name is not None:
        if "microblaze" in cpu_ip_name:
            stack_size = 0x400
            heap_size = 0x800
        else:
            stack_size = 0x2000
            heap_size = 0x2000
    # OpenAMP and libmetal firmware allocates its RPMsg or libmetal buffers
    # and libc formatting from the heap. An RPU gets a 0x4000 heap in
    # OpenAMP mode; a MicroBlaze V does not use that mode, so give it the
    # same default when its domain has such a relation.
    if cpu_ip_name == "microblaze_riscv" and ipc_remote:
        heap_size = 0x4000
    if not utils.is_file(yaml_file):
        _warning(f"{appname} doesn't have yaml file")
    else:
        schema = utils.load_yaml(yaml_file)
        if schema.get("linker_constraints"):
            linker_constraint_opts = list(schema["linker_constraints"].keys())
            if "stack" in linker_constraint_opts:
                stack_size = schema["linker_constraints"]["stack"]
            if "heap" in linker_constraint_opts:
                heap_size = schema["linker_constraints"]["heap"]
                user_heap_size = True


    mem_sec = ""
    """
    For cortexr5 processor in ZynqMP and Versal SOC TCM memory map is fixed
    update the memory section for the same.
    """
    if "psu_cortexr5" in machine:
        mem_sec += '\n\tpsu_r5_0_atcm_MEM_0 : ORIGIN = 0x0, LENGTH = 0x10000'
        mem_sec += '\n\tpsu_r5_0_btcm_MEM_0 : ORIGIN = 0x20000, LENGTH = 0x10000'
        mem_sec += '\n\tpsu_r5_tcm_ram_0_MEM_0 : ORIGIN = 0x0, LENGTH = 0x40000'
    if "psv_cortexr5" in machine:
        mem_sec += '\n\tpsv_r5_0_atcm_MEM_0 : ORIGIN = 0x0, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_atcm_lockstep_MEM_0 : ORIGIN = 0xFFE10000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_btcm_MEM_0 : ORIGIN = 0x20000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_btcm_lockstep_MEM_0 : ORIGIN = 0xFFE30000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_pmc_ram_psv_pmc_ram : ORIGIN = 0xF2000000, LENGTH = 0x20000'
        mem_sec += '\n\tpsv_r5_0_data_cache_MEM_0 : ORIGIN = 0xFFE50000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_instruction_cache_MEM_0 : ORIGIN = 0xFFE40000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_1_data_cache_MEM_0 : ORIGIN = 0xFFED0000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_1_instruction_cache_MEM_0 : ORIGIN = 0xFFEC0000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_atcm_global_MEM_0 : ORIGIN = 0xFFE00000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_1_atcm_global_MEM_0 : ORIGIN = 0xFFE90000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_0_btcm_global_MEM_0 : ORIGIN = 0xFFE20000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_1_btcm_global_MEM_0 : ORIGIN = 0xFFEB0000, LENGTH = 0x10000'
    if "psv_cortexa72" in machine:
        mem_sec += '\n\tpsv_pmc_ram_psv_pmc_ram : ORIGIN = 0xF2000000, LENGTH = 0x20000'
        mem_sec += '\n\tpsv_r5_0_atcm_global_MEM_0 : ORIGIN = 0xFFE00000, LENGTH = 0x40000'
        mem_sec += '\n\tpsv_r5_1_atcm_global_MEM_0 : ORIGIN = 0xFFE90000, LENGTH = 0x10000'
        mem_sec += '\n\tpsv_r5_1_btcm_global_MEM_0 : ORIGIN = 0xFFEB0000, LENGTH = 0x10000'
    if "psx_cortexa78" in machine:
        mem_sec += '\n\tpsx_pmc_ram : ORIGIN = 0xF2000000, LENGTH = 0x20000'
        mem_sec += '\n\tpsx_r52_0a_atcm_global : ORIGIN = 0xEBA00000, LENGTH = 0x10000'
        mem_sec += '\n\tpsx_r52_0a_btcm_global : ORIGIN = 0xEBA10000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_0a_ctcm_global : ORIGIN = 0xEBA20000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_1a_atcm_global : ORIGIN = 0xEBA40000, LENGTH = 0x10000'
        mem_sec += '\n\tpsx_r52_1a_btcm_global : ORIGIN = 0xEBA50000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_1a_ctcm_global : ORIGIN = 0xEBA60000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_0b_atcm_global : ORIGIN = 0xEBA80000, LENGTH = 0x10000'
        mem_sec += '\n\tpsx_r52_0b_btcm_global : ORIGIN = 0xEBA90000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_0b_ctcm_global : ORIGIN = 0xEBAA0000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_1b_atcm_global : ORIGIN = 0xEBAC0000, LENGTH = 0x10000'
        mem_sec += '\n\tpsx_r52_1b_btcm_global : ORIGIN = 0xEBAD0000, LENGTH = 0x8000'
        mem_sec += '\n\tpsx_r52_1b_ctcm_global : ORIGIN = 0xEBAE0000, LENGTH = 0x8000'
    if "cortexr52" in machine:
        if "psx_cortexr52" in machine:
            mem_sec += '\n\tpsx_pmc_ram : ORIGIN = 0xF2000000, LENGTH = 0x20000'
            mem_sec += '\n\tpsx_r52_tcm_alias : ORIGIN = 0x0, LENGTH = 0x20000'
        else:
            mem_sec += '\n\tpmc_ram : ORIGIN = 0xF2000000, LENGTH = 0x20000'
            mem_sec += '\n\tr52_tcm_alias : ORIGIN = 0x0, LENGTH = 0x20000'
    if tcm_memory:
        mem_sec = rpu_tcm_memory_lines(mem_sec, tcm_memory)
    if openamp_config:
        heap_size = 0x4000
    for key, value in sorted(mem_ranges.items(), key=lambda e: e[1][1], reverse=traverse):
        start,size = value[0], value[1]
        """
        Initial 80 bytes is being used by the linker vectors section in case of Microblaze.
        Adjust the size and start address accordingly.
        """
        if cpu_ip_name == "microblaze" and start < 80:
            start = 80
            size -= start
            if size <= 0x2000 and not user_heap_size:
                heap_size = 0x400
        elif cpu_ip_name == "microblaze" and "lmb_bram" in key :
            start += 80
            size -= 80
        # Handle case where memory starts at vector base address
        elif cpu_ip_name == "microblaze" and mb_reset_addr and start == mb_reset_addr:
            start += 80  # Reserve space for vectors
            size -= 80

        """
        For R5 PSU DDR initial 1MB is reserved for tcm
        Adjust the size and start address accordingly.
        """
        if "psu_ddr" in key and machine == "cortexr5-zynqmp" and start == 0:
            start = 1048576
            size -= start
        if "axi_noc" in key and machine == "cortexr5-versal" and start == 0:
            start = 1048576
            size -= start
        # Use OpenAMP DDR carveout in lieu of system DDR space if DDR OpenAMP carveout is present
        if openamp_elfload_sz and ("psu_ddr" in key or "axi_noc" in key):
                start = openamp_elfload_start
                size = openamp_elfload_sz
                cfd.write("set(%s %s)\n" % (openamp_entry_name, hex(openamp_elfload_start)))

        mem_sec += f'\n\t{lable_names[key]} : ORIGIN = {hex(start)}, LENGTH = {hex(size)}'

    # The domain describes the system the firmware runs in, so its sizes
    # win over the processor defaults and the app's linker_constraints.
    if domain_sizes:
        stack_size = domain_sizes.get("stack", stack_size)
        heap_size = domain_sizes.get("heap", heap_size)

    cfd.write(f'set(MEMORY_SECTION "MEMORY\n{{{mem_sec}\n}}")\n')
    if stack_size is not None:
        cfd.write(f'set(STACK_SIZE {hex(stack_size)})\n')
    if heap_size is not None:
        cfd.write(f'set(HEAP_SIZE {hex(heap_size)})\n')



def get_ddr_address(sdt,tgt_node,mem_ranges,match_cpunode,cpu_ip_name,memtest_config,traverse):
    """
    To get the ddr address
    Parameters:
        sdt(obj)                : SDT
        tgt_node(obj)           : Target node obj
        mem_ranges(list)        : List of mem ranges
        match_cpunode(obj)      : Matching Cpu nodes
        cpu_ip_name(str)        : Cpu ip name
        memtest_config(bool)    : True or False
        traverse(bool)          : True or False
    Return:
        default_ddr(str)
        memtest_config(bool)
        mb_reset_addr(str)
    """

    root_node = sdt.tree[tgt_node]
    root_sub_nodes = root_node.subnodes()
    mem_nodes = []
    symbol_node = ""
    default_ddr = None

    for node in root_sub_nodes:
        try:
            if node.name == "__symbols__":
                symbol_node = node
            device_type = node["device_type"].value
            if "memory" in device_type:
                mem_nodes.append(node)
        except:
           pass

    unique_mem_ip_list = get_unique_memip_list(mem_ranges)
    valid_mem_ips = []
    if (cpu_ip_name == "microblaze" or cpu_ip_name == "microblaze_riscv") and match_cpunode.propval('xlnx,memory-ip-list') != ['']:
        # Get the memory node list
        for node in mem_nodes:
            label_name = get_label(sdt, symbol_node, node)
            if label_name in match_cpunode.propval('xlnx,memory-ip-list'):
                if node.propval('xlnx,ip-name') != ['']:
                    valid_mem_ips.append(node.propval('xlnx,ip-name')[0])
    for key, value in sorted(mem_ranges.items(), key=lambda e: e[1][1], reverse=traverse):
        if default_ddr is None:
            if "axi_emc" in key and len(unique_mem_ip_list) != 1:
                pass
            else:
                if (cpu_ip_name == "microblaze" or cpu_ip_name == "microblaze_riscv") and valid_mem_ips:
                    valid_mem = [mem_ip for mem_ip in valid_mem_ips if key.rsplit('_', 1)[0] in mem_ip]
                    if valid_mem:
                        default_ddr = key
                else:
                    default_ddr = key
    ## To inline with existing tools point default ddr for linker to lower DDR
    lower_ddrs = ["axi_noc", "psu_ddr_0", "ps7_ddr_0"]
    has_ddr = {key:value for key,value in mem_ranges.items() for ddr in lower_ddrs if re.search(ddr, key) and value}
    if has_ddr and not memtest_config and not "microblaze" in cpu_ip_name:
        default_ddr = min(has_ddr, key=lambda k: has_ddr[k])

    mb_reset_addr = None
    if "microblaze" in cpu_ip_name:
        if match_cpunode.propval('xlnx,base-vectors') != ['']:
            if len(match_cpunode.propval('xlnx,base-vectors')) > 1:
                mb_reset_addr = match_cpunode.propval('xlnx,base-vectors')[0] << 32 | match_cpunode.propval('xlnx,base-vectors')[1]
            else:
                mb_reset_addr = match_cpunode.propval('xlnx,base-vectors')[0]
    return default_ddr,memtest_config,mb_reset_addr

def generate_mem_config(mem_ranges,memtest_config,memip_list,default_ddr,cpu_ip_name):
    """
    To generate the memory config
    Parameters:
        mem_ranges(list)        : List of mem ranges
        memtest_config(bool)    : True or False
        memip_list(list)        : Memory list
        default_ddr(int)        : DDR value
        cpu_ip_name(str)        : Cpu IP name
    Return:
        default_ddr(int)
        memip_list(list)

    """
    ## For memory tests configuration default memory should be ocm if available
    if memtest_config:
        has_ocm = [x for x in mem_ranges.keys() if "ocm" in x]
        has_ram = [x for x in mem_ranges.keys() if "_ram" in x]
        has_bram = [x for x in mem_ranges.keys() if "_bram" in x]
        if has_ocm and ("microblaze" not in cpu_ip_name):
            default_ddr = has_ocm[0]
        elif has_ram:
            default_ddr = has_ram[0]
        elif has_bram:
            if len(has_bram) > 1:
                for index, (key, value) in enumerate(mem_ranges.items()):
                    if "lmb_bram" in key:
                        default_ddr = key
                        break
                    if index == 0:
                        size = value[1]
                    if "_bram" in key:
                        if size >= value[1]:
                            size = value[1]
                            default_ddr = key
            else:
                default_ddr = has_bram[0]

        memip_list.insert(0, memip_list.pop(memip_list.index(default_ddr)))

    return default_ddr,memip_list
