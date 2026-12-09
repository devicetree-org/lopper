#/*
# * Copyright (c) 2019,2020 Xilinx Inc. All rights reserved.
# *
# * Author:
# *       Bruce Ashfield <bruce.ashfield@xilinx.com>
# *
# * SPDX-License-Identifier: BSD-3-Clause
# */

import getopt
import os
import sys
import atexit
from pathlib import Path
import configparser
import re

from lopper import LopperSDT

from lopper.log import _warning, _info, _error, _debug
import logging
from lopper import lopper_directory
from lopper.datapath import add_data_root
from lopper import listing

global device_tree
device_tree = None

def at_exit_cleanup():
    if device_tree:
        device_tree.cleanup()
    else:
        pass

with open(Path(__file__).parent / 'VERSION', 'r') as f:
    LOPPER_VERSION = f.read().strip()


def parse_schema_argument(schema_arg):
    """Parse schema argument to determine action and output path.

    Returns: (action, target) tuple where:
        action is one of: "none", "learn", "learn_dump", "load"
        target is: None, output path, or schema path
    """
    if not schema_arg:
        return ("learn", None)

    if schema_arg == "none":
        return ("none", None)
    elif schema_arg == "learn":
        return ("learn", None)
    elif schema_arg.startswith("learn:"):
        output_path = schema_arg[6:]  # Remove "learn:"
        if not output_path:
            _error("schema output path cannot be empty after 'learn:'", also_exit=1)
        return ("learn_dump", output_path)
    elif schema_arg.startswith("type:"):
        if not schema_arg[5:]:
            _error("schema type statement cannot be empty after 'type:'", also_exit=1)
        return ("load", schema_arg)
    else:
        # Assume it's a path to an existing schema
        return ("load", schema_arg)


def resolve_schema_arguments(schema_args):
    """Resolve the --schema arguments into a single setting.

    --schema may be given more than once to supply several schemas, which are
    applied in the order given.

    Supplying a schema does not turn inference off. What is learned from the
    tree is merged in underneath it, contributing the types the supplied schema
    does not mention, so "learn" alongside a schema describes what already
    happens and is accepted as a no-op.

    none and learn:<file> do conflict with a supplied schema, so those stand
    alone.

    Returns: None, "learn", ("learn_dump", path), or a list of schema sources
    """
    if not schema_args:
        return "learn"

    actions = [ parse_schema_argument(arg) for arg in schema_args ]

    # Naming "learn" asks for the default, so it adds nothing to a run that
    # also supplies a schema. Dropping it here is what lets
    # "--schema learn --schema type:foo=string" work: that used to be refused
    # as a conflict, which told the user the two were alternatives when they
    # are not.
    narrowed = [ a for a in actions if a[0] != "learn" ]
    if not narrowed:
        return "learn"
    actions = narrowed

    modes = [ action for action, _ in actions if action != "load" ]

    if modes and len(actions) > 1:
        if modes[0] == "none":
            _error( f"--schema none turns typing off, so it cannot be combined with a "
                    f"schema or a type statement.", also_exit=1 )
        _error( f"--schema learn:<file> writes out the schema it infers, so it cannot "
                f"be combined with a supplied schema.", also_exit=1 )

    if modes:
        action, target = actions[0]
        if action == "none":
            return None
        if action == "learn":
            return "learn"

        # learn_dump: refuse to overwrite a schema that is already there
        if target != "-":
            if Path(target).exists():
                _error( f"schema output file {target} already exists. Please remove it or "
                        f"choose a different filename.", also_exit=1 )
        return ("learn_dump", target)

    sources = []
    for _, target in actions:
        if not target.startswith("type:"):
            if not Path(target).exists():
                _error( f"schema {target} does not exist", also_exit=1 )
        sources.append( target )

    return sources

def usage():
    prog = "lopper"
    print(f'Usage: {prog} [OPTION] <system device tree> [<output file>]...')
    print('  -v, --verbose       enable verbose/debug processing (specify more than once for more verbosity)')
    print('  -t, --target        indicate the starting domain for processing (i.e. chosen node or domain label)' )
    print('    , --dryrun        run all processing, but don\'t write any output files' )
    print('  -d, --dump          dump a dtb as dts source' )
    print('  -i, --input         process supplied input device tree description')
    print('  -I, --input-dirs    colon separated list of directories to search for input files (any type)')
    print('                      input directories can also be set by environment variable LOPPER_INPUT_DIRS')
    print('    , --data-dir      directory holding data lopper does not carry itself (bindings, schemas,')
    print('                      upstream sources). May be repeated; a later one overrides an earlier one,')
    print('                      and all of them override what lopper bundles')
    print('                      can also be set by environment variable LOPPER_DATA_PATH (colon separated);')
    print('                      --data-dir on the command line takes priority over it')
    print('  -a, --assist        load specified python assist (for node or output processing)' )
    print('  -A, --assist-paths  colon separated lists of paths to search for assist loading' )
    print('    , --enhanced      when writing output files, do enhanced processing (this includes phandle replacement, comments, etc' )
    print('    . --auto          automatically run any eligible assists (via -a) or lops (embedded)' )
    print('    , --permissive    do not enforce fully validated properties (phandles, etc)' )
    print('    , -W              enable a warning: '  )
    print('                          invalid_phandle (warn on invalid phandle references)' )
    print('                            append =exclude:<pat>[:<pat>...] to skip matching' )
    print('                            node paths, e.g. -W invalid_phandle=exclude:/domains' )
    print('                          duplicate_phandle (warn on duplicate phandle values)' )
    print('                          phandle_change (warn when phandle value changes)' )
    print('                          memory_cells (validate #address-cells, #size-cells)' )
    print('                          memory_reg (validate reg property format)' )
    print('                          memory_overlap (detect reserved-memory overlaps)' )
    print('                          reserved_bounds (reserved-memory in domain bounds)' )
    print('                          domain_overlap (overlaps within a domain)' )
    print('                          cross_domain_overlap (overlaps between domains)' )
    print('                          memory_all (enable all memory checks)' )
    print('                          schema_forbidden_props (check forbidden properties)' )
    print('                          schema_required_props (check required properties)' )
    print('                          schema_prop_values (check property values)' )
    print('                          schema_mutex_props (check mutually exclusive props)' )
    print('                          schema_reserved_memory (reserved-memory checks)' )
    print('                          schema_all (enable all schema checks)' )
    print('                          all (enable all warnings)' )
    print('    , --memmap        output file for memory map visualization (use - for stdout)' )
    print('    , --drc           load DRC rules from a .yaml file or directory (repeatable).' )
    print('                      Rules still only run when enabled with -W drc (or drc:<id>)' )
    print('    , --cpumap        output file for CPU access map visualization (use - for stdout)' )
    print('    , --cpumap-expand expand bus nodes to show child devices in cpumap' )
    print('    , --symbols       generate (and maintain) the __symbols__ node during processing' )
    print('    , --collect-aliases  resolve an overlay aliases entry that names a base-tree label to that node\'s path' )
    print('  -o, --output        output file')
    print('    , --overlay       Allow input files (dts or yaml) to overlay system device tree nodes' )
    print('  -x. --xlate         run automatic translations on nodes for indicated input types (yaml,dts)' )
    print('    , --no-libfdt     don\'t use dtc/libfdt for parsing/compiling device trees' )
    print('  -f, --force         force overwrite output file(s)')
    print('    , --werror        treat warnings as errors' )
    print('    , --emit-overlay-sidecar  write a <out>.overlays.yaml sigil YAML alongside the output DTS' )
    print('    , --emit-overlay-dtso     write per-condition <out>.<cond>.dtso overlay files alongside the output DTS' )
    print('    , --emit-embedded-overlays  re-embed /__lopper-overlays__ even when loaded from a prior DTS embed (use for >2-pass workflows)' )
    print('  -S, --save-temps    don\'t remove temporary files' )
    print('    , --cfgfile       specify a lopper configuration file to use (configparser format) ' )
    print('    , --cfgval        specify a configuration value to use (in configparser section format). Can be specified multiple times.' )
    print('                      values are readable by code lops via "config", allowing a lop to be parameterized per invocation' )
    print('    , --schema        one of: a schema file, a directory of them, an inline')
    print('                          "type:<property>=<type>" statement, "learn",')
    print('                          "learn:<file>" or "none". May be repeated to supply')
    print('                          several schemas, applied in the order given, e.g.')
    print('                          --schema type:\'xlnx,ddr-freq=uint32\'')
    print('                          a supplied schema does not turn inference off: what is')
    print('                          learned from the tree is merged in underneath it')
    print('                          can also be set by environment variable LOPPER_SCHEMA')
    print('                          (whitespace separated); --schema on the command line is')
    print('                          applied after it, and "none"/"learn" there ignore it')
    print('    , --list-assists  list the assists lopper can find, with the ids each answers and')
    print('                      what it says about itself, then exit. No system device tree is needed')
    print('    , --list-lops     list the lop files lopper can find, with the operations each holds')
    print('                      and its description, then exit. May be given with --list-assists')
    print('                      both look in the directories given by -A and -I, and in lopper\'s own')
    print('    , --list-format   "text" (default) or "json", for --list-assists and --list-lops')
    print('  -h, --help          display this help and exit')
    print('  -O, --outdir        directory to use for output files')
    print('    , --server        after processing, start a server for ReST API calls')
    print('    , --version       output the version and exit')
    print('')

def main():
    debug = False
    sdt = None
    verbose = 0
    output = ""
    inputfiles = []
    force = False
    dump_dtb = False
    dryrun = False
    target_domain = ""
    cmdline_assists = []
    werror = False
    save_temps = False
    enhanced_print = False
    outdir="./"
    load_paths = []
    input_dirs = []
    server = False
    auto_run = False
    permissive = False
    libfdt = True
    xlate = []
    overlay = False
    config_file = None
    config_vals = {}
    symbols = False
    collect_aliases = False
    warnings = []
    phandle_excludes = []
    usage_flag = False
    schema = []
    memmap_file = None
    drc_paths = []
    cpumap_file = None
    cpumap_expand = False
    overlay_emit = set()
    list_what = []
    list_format = "text"

    try:
        opts, args = getopt.getopt(sys.argv[1:], "I:W:A:t:dfvdhi:o:a:SO:D:x:",
                                   [ "debug=", "assist-paths=", "outdir=", "enhanced",
                                     "schema=", "save-temps", "version", "werror","target=", "dump",
                                     "force","verbose","help","input=","output=","dryrun",
                                     "assist=","server", "auto", "permissive", 'symbols', "collect-aliases", "xlate=",
                                     "no-libfdt", "overlay", "cfgfile=", "cfgval=", "input-dirs=",
                                     "memmap=", "cpumap=", "cpumap-expand", "drc=", "data-dir=",
                                     "emit-overlay-sidecar", "emit-overlay-dtso",
                                     "emit-embedded-overlays",
                                     "list-assists", "list-lops", "list-format="] )
    except getopt.GetoptError as err:
        _error(f"{err}")
        usage()
        sys.exit(2)

    if opts == [] and args == []:
        usage()
        sys.exit(1)

    for o, a in opts:
        if o in ('-v', "--verbose"):
            verbose = verbose + 1
        elif o in ('-d', "--dump"):
            dump_dtb = True
        elif o in ('-f', "--force"):
            force = True
        elif o in ('-h', '--help'):
            # usage()
            usage_flag = True
        elif o in ('-i', '--input'):
            inputfiles.append(a)
        elif o in ('-a', '--assist'):
            cmdline_assists.append(a)
        elif o in ('-A', '--assist-paths'):
            load_paths += a.split(":")
        elif o in ('-I', '--input-dirs'):
            input_dirs += a.split(":")
        elif o in ('--data-dir',):
            add_data_root(a)
        elif o in ('-O', '--outdir'):
            outdir = a
        elif o in ('-D', '--debug'):
            debug = a
        elif o in ('-t', '--target'):
            target_domain = a
        elif o in ('-o', '--output'):
            output = a
        elif o in ('--dryrun'):
            dryrun=True
        elif o in ('--werror'):
            werror=True
        elif o in ('--server'):
            server=True
        elif o in ('--schema'):
            # repeatable: several schemas can be supplied, applied in order
            schema.append(a)
        elif o in ('-S', '--save-temps' ):
            save_temps=True
        elif o in ('--no-libfdt' ):
            libfdt=False
        elif o in ('--enhanced' ):
            enhanced_print = True
        elif o in ('--auto' ):
            auto_run = True
        elif o in ('--permissive' ):
            permissive = True
        elif o in ('--symbols' ):
            symbols = True
        elif o in ('--collect-aliases' ):
            collect_aliases = True
        elif o in ('--overlay' ):
            overlay = True
        elif o in ('--cfgfile' ):
            config_file = a
        elif o in ('--cfgval' ):
            config_vals[a] = a
        elif o in ('-x', '--xlate'):
            xlate.append(a)
        elif o in ('-W'):
            # warning processing. A value may carry an exclusion spec:
            #   -W invalid_phandle=exclude:/domains:/bar
            # which enables the named warning and excludes nodes whose path
            # matches any of the ':'-separated regex patterns from it.
            if '=' in a:
                wname, spec = a.split('=', 1)
                warnings.append(wname)
                parts = spec.split(':')
                if parts and parts[0] == 'exclude':
                    phandle_excludes.extend( p for p in parts[1:] if p )
            else:
                warnings.append(a)
        elif o in ('--memmap'):
            memmap_file = a
        elif o in ('--drc'):
            drc_paths.append(a)
        elif o in ('--cpumap'):
            cpumap_file = a
        elif o in ('--cpumap-expand'):
            cpumap_expand = True
        elif o in ('--emit-overlay-sidecar'):
            overlay_emit.add('sidecar')
        elif o in ('--emit-overlay-dtso'):
            overlay_emit.add('dtso')
        elif o in ('--emit-embedded-overlays'):
            overlay_emit.add('embedded')
        elif o in ('--version'):
            print( f"{LOPPER_VERSION}" )
            sys.exit(0)
        elif o in ('--list-assists',):
            list_what.append( "assists" )
        elif o in ('--list-lops',):
            list_what.append( "lops" )
        elif o in ('--list-format',):
            if a not in ( "text", "json" ):
                _error( f"--list-format is \"text\" or \"json\", not \"{a}\"", also_exit=1 )
            list_format = a
        else:
            assert False, "unhandled option"

    # Listing what lopper can find needs no system device tree, so it is
    # answered here, before one is asked for. The directories are the ones
    # an assist or a lop would be looked for in during a run: what was given
    # with -A and -I and in the environment first, then lopper's own.
    if list_what:
        user_dirs = load_paths + input_dirs + \
                    (os.environ.get('LOPPER_INPUT_DIRS') or "").split(":")
        assists = lops = None
        if "assists" in list_what:
            assists = listing.list_assists(
                user_dirs + [ lopper_directory, os.path.join(lopper_directory, "assists") ] )
        if "lops" in list_what:
            lops = listing.list_lops(
                user_dirs + [ lopper_directory, os.path.join(lopper_directory, "lops") ] )
        render = listing.format_json if list_format == "json" else listing.format_text
        sys.stdout.write( render( assists, lops ) )
        sys.exit(0)


    # We split the options into two groups:
    #    1) options after -- on the command line
    #    2) options before the -- on the command line
    #
    # We can't just reply on getopt processing, since it will stop
    # handling arguments above when the firt unrecognized non dashed
    # option is found or when "--" is found as a delimeter.
    #
    # That's all fine, but it also doesn't tell us WHY it stopped
    # handling the options (-- or a non-dashed opttion), which means
    # we can't easily tell if a subcommand was being run, or it is a
    # system device tree that was being passed.
    #
    # So we double check against argv and split into the two parts
    # anything remaining before the dash could be a SDT, everything
    # after is for modules/commands
    #
    option_args = []
    non_option_args = []
    if '--' in sys.argv:
        double_dash_index = sys.argv.index('--', 1)
        # All arguments after '--' are not options
        option_args_possible = sys.argv[1:double_dash_index]
        non_option_args = sys.argv[double_dash_index + 1:]

        # Separate only unprocessed arguments
        option_args = [
            arg for arg in option_args_possible
            if arg not in [opt for opt, val in opts] and arg not in [val for opt, val in opts]
        ]

        # print( f"getopt remaining args: {args} option_args: {option_args} non_option_args: {non_option_args}" )
    else:
        option_args = args

    # any args should be <system device tree> <output file>
    module_name = ""
    module_args = {}
    module_args_found = False
    for idx, item in enumerate(option_args):
        # validate that the system device tree file exists
        if idx == 0:
            sdt = item
            sdt_file = Path(sdt)
            try:
                my_abs_path = sdt_file.resolve(strict=True)
            except FileNotFoundError:
                _error(f"system device tree {sdt} does not exist", also_exit=1)

        if idx == 1:
            if output:
                _error("output was already provided via -o")
                usage()
                sys.exit(1)
            else:
                output = item
                output_file = Path(output)
                if output_file.exists():
                    if not force:
                        _error(f"output file {output} exists, and -f was not passed", also_exit=1)

    # these are options that followed -- on the original command line
    for idx, item in enumerate(non_option_args):
        # check for chained modules "--"
        if not item == "--":
            if not module_name:
                module_name = item
                cmdline_assists.append( item )
                module_args[module_name] = []
            else:
                module_args[module_name].append( item )
        else:
            if module_name:
                # another module, clear the name to trigger a re-start of the
                # processing
                module_name = ""

    if module_name:
        _debug(f"modules found: {list(module_args.keys())}")
        _debug(f"         args: {module_args}")

    # was --help passed ?
    if usage_flag:
        if not module_name:
            usage()
        else:
            # a module name was found, let's pass this onto it
            pass

    if not usage_flag and not sdt:
        # if a module was found, pass along everything to it
        if not module_name:
            _error("no system device tree was supplied")
            usage()
            sys.exit(1)

    if not libfdt:
        import lopper.dt
        lopper.lopper_type(lopper.dt.LopperDT)
    else:
        import lopper.fdt
        lopper.lopper_type(lopper.fdt.LopperFDT)

    if outdir != "./":
        op = Path( outdir )
        try:
            op.resolve(True)
        except Exception:
            _error(f"output directory \"{outdir}\" does not exist", also_exit=1)

    # Not indicated in the help message, but we combine all the search
    # directories + environment variables. Assists, lops and dts files
    # can be found in any input directory type, but for the purpose of
    # documentation, they are considered separate for now.
    env_paths = (os.environ.get('LOPPER_INPUT_DIRS') or "").split(":")
    all_search_paths_as_passed = load_paths + input_dirs + env_paths
    all_search_paths = []
    for p in all_search_paths_as_passed:
        p_path = Path(p)
        abs_p_path = p_path.resolve()
        if not abs_p_path.exists():
            lopper.log._debug( f"input search directory {p_path} not found" )
        else:
            all_search_paths.append( abs_p_path.as_posix() )

    # check that the input files (passed via -i) exist
    for i in inputfiles:
        # .dtso is the Linux overlay-source convention.  Accepted here so an
        # overlay can be passed alongside a base tree; it is held as an
        # overlay subtree rather than merged (see is_overlay_file() and
        # _compile_overlay_subtrees()).
        valid_ifile_types = [ ".json", ".dtsi", ".dtb", ".dts", ".dtso", ".yaml" ]
        itype = lopper.Lopper.input_file_type(i)
        if not itype in valid_ifile_types:
            _error("unrecognized input file type passed", also_exit=1)

    # config file handling
    config = configparser.ConfigParser()
    if not config_file:
        config_file = f"{lopper_directory}/lopper.ini"

    inf = Path(config_file)
    if not inf.exists():
        _error(f"config file {config_file} does not exist", also_exit=1)

    config.read( inf.absolute() )

    if config_vals:
        # was there a ".", if so that's the section split marker
        for i,k in config_vals.items():
            # separate the value before looking for section markers. only the
            # section.option portion is dot delimited, a value is free form and
            # routinely contains dots itself (".repo.yaml", "1.2.3", a path).
            # splitting the whole string would consume those as section markers.
            config_key, config_has_val, config_option_val = k.partition( '=' )
            config_sections = config_key.split( '.' )
            if len(config_sections) > 1:
                # we have sections
                config_option_name = config_sections[-1]
                if not config_has_val:
                    config_option_val = True

                for item in config_sections[:-1]:
                    try:
                        section = config[item]
                    except:
                        config[item] = {}

                    config[item][config_option_name] = str(config_option_val)

            else:
                # global section, not currently implemented
                pass

    # LOPPER_SCHEMA supplies the same values --schema takes, for flows where
    # several tools invoke lopper and editing every command line is not
    # practical. Whitespace separated, as LOPPER_DTC_FLAGS is -- ':' cannot be
    # the separator here the way it is for LOPPER_INPUT_DIRS, since a type
    # statement contains one ("type:reg-names=string").
    #
    # The environment goes first so anything on the command line is applied
    # after it and wins, which is the existing last-one-wins rule for schema
    # sources. A mode named on the command line -- none, learn, learn:<file>
    # -- is a statement about this invocation specifically, so it turns the
    # environment off rather than colliding with it: otherwise "--schema none"
    # could not switch off a schema the environment had set.
    env_schema = (os.environ.get('LOPPER_SCHEMA') or "").split()
    if env_schema:
        cmdline_mode = any( s == "none" or s == "learn" or s.startswith("learn:")
                            for s in schema )
        if cmdline_mode:
            lopper.log._debug( f"LOPPER_SCHEMA ignored: --schema {schema[0]} was given "
                               f"on the command line" )
        else:
            schema = env_schema + schema

    schema = resolve_schema_arguments( schema )

    # Track if -x/--xlate was used for legacy fallback
    xlate_fallback = False
    if xlate:
        # -x/--xlate is deprecated in favor of --auto with BitBake-style lop matching
        # Enable autorun mode so that input files are matched against lops like %.yaml.lop
        auto_run = True
        xlate_fallback = True

    if dump_dtb:
        lopper.Lopper.dtb_dts_export( sdt, verbose )
        sys.exit(0)

    device_tree = LopperSDT( sdt )

    atexit.register(at_exit_cleanup)

    lopper.log._init( __name__ )
    lopper.log._init( "___main.py__" )

    lopper.log.init( verbose )

    # set some flags before we process the tree.
    device_tree.dryrun = dryrun
    device_tree.verbose = verbose
    device_tree.werror = werror
    device_tree.output_file = output
    device_tree.cleanup_flag = True
    device_tree.save_temps = save_temps
    device_tree.enhanced = enhanced_print
    device_tree.outdir = outdir
    device_tree.target_domain = target_domain
    device_tree.load_paths = all_search_paths
    device_tree.permissive = permissive
    device_tree.merge = overlay
    device_tree.autorun = auto_run
    device_tree.config = config
    device_tree.symbols = symbols
    device_tree.collect_aliases = collect_aliases
    device_tree.warnings = warnings
    device_tree.phandle_excludes = phandle_excludes
    device_tree.schema = schema
    device_tree.memmap_file = memmap_file
    device_tree.cpumap_file = cpumap_file
    device_tree.overlay_emit = overlay_emit

    # Backwards compatibility: if lop-xlate-yaml.dts is explicitly passed,
    # remove it from the input list and enable auto-matching so %.yaml.lop
    # handles the actual YAML processing. This avoids incompatibility errors
    # since %.yaml.lop declares incompatibility with lop-xlate-yaml.dts.
    legacy_xlate_files = [f for f in inputfiles if os.path.basename(f) == "lop-xlate-yaml.dts"]
    for f in legacy_xlate_files:
        inputfiles.remove(f)
    if legacy_xlate_files and not auto_run:
        auto_run = True
        xlate_fallback = True
        device_tree.autorun = True

    if auto_run:
        # look for lops that match the pattern of the input
        # files, if so, queue them to run

        # note: this may cause duplicates, since all input files are searched
        #       and they may already be on the list. duplicates will be dealt
        #       with later.
        auto_assists = device_tree.find_any_matching_assists( inputfiles + [sdt],
                                                               xlate_fallback=xlate_fallback )
        inputfiles.extend( auto_assists )

    device_tree.setup( sdt, inputfiles, "", force, libfdt, config )
    device_tree.assists_setup( cmdline_assists )

    if auto_run:
        for a in cmdline_assists:
            try:
                assist_args = module_args[a]
            except:
                assist_args = []

            device_tree.assist_autorun_setup( a, assist_args )
    else:
        # "modules" are assists passed after -- on the command line call to
        # lopper.
        if module_args:
            # This sets the trigger node of "/", and makes it autorun
            for module_name in reversed(list(module_args.keys())):
                m_args = module_args[module_name]
                device_tree.assist_autorun_setup( module_name, m_args )

    if debug:
        if debug == "profile":
            import cProfile
            cProfile.runctx( 'device_tree.perform_lops()', globals(), locals() )

        elif re.search( r'\.py$', debug ):
            from importlib.machinery import SourceFileLoader

            for p in load_paths:
                if p not in sys.path:
                    sys.path.append( p )

            try:
                imported_test = SourceFileLoader( "debug", debug ).load_module()
                func_name_to_call = Path( debug ).stem
                func_to_call = getattr( imported_test, func_name_to_call )
                func_to_call( device_tree )
            except Exception as e:
                _error(f"{e}")
        else:
            try:
                # is it a python string ? try compiling and runnig it
                block = compile( debug, '<string>', 'exec' )
                eval( block )
            except Exception as e:
                _error(f"{e}")

        sys.exit(1)
    else:
        device_tree.perform_lops()

    # Collect DRC rules from the sources beyond the shipped catalog: files or
    # directories named with --drc, and any rules carried in the tree itself
    # under /__assertions__. Both are additive to the shipped catalog, and
    # neither runs unless a -W drc flag also enables it.
    if warnings:
        from lopper.audit.assertions import get_drc_registry
        _drc_registry = get_drc_registry()
        for _p in drc_paths:
            try:
                if os.path.isdir(_p):
                    _n = _drc_registry.load_dir(_p)
                else:
                    _n = _drc_registry.load_yaml_file(_p)
                _info(f"loaded {_n} DRC rule(s) from {_p}")
            except Exception as _e:
                _error(f"could not load DRC rules from {_p}: {_e}", also_exit=1)
        try:
            _n = _drc_registry.collect_from_tree(device_tree.tree)
            if _n:
                _info(f"loaded {_n} DRC rule(s) from the tree (/__assertions__)")
        except Exception as _e:
            _warning(f"could not collect in-tree DRC rules: {_e}")
    elif drc_paths:
        _warning("--drc given, but no DRC checks are enabled; add -W drc")

    # Run audit validation phases if any warnings are enabled
    if warnings:
        from lopper.audit.base import run_audit_phase, ValidationPhase
        # Run EARLY and POST_YAML phases (POST_PROCESSING runs after domain processing)
        # named trees a DRC rule can target with `tree:`; sync first so
        # extracted trees and overlays are reachable by name
        try:
            device_tree.subtrees_sync()
        except Exception as _e:
            _debug(f"subtrees_sync: {_e}")
        _audit_kw = {"subtrees": getattr(device_tree, "subtrees", {})}

        error_count = run_audit_phase(ValidationPhase.EARLY, device_tree.tree, warnings, werror, **_audit_kw)
        error_count += run_audit_phase(ValidationPhase.POST_YAML, device_tree.tree, warnings, werror, **_audit_kw)
        # Run POST_PROCESSING phase (final consistency checks)
        error_count += run_audit_phase(ValidationPhase.POST_PROCESSING, device_tree.tree, warnings, werror, **_audit_kw)
        if error_count > 0 and werror:
            _error(f"audit validation failed with {error_count} error(s)", also_exit=1)

    # Generate memory map visualization if requested
    if memmap_file:
        from lopper.audit.memviz import render_memory_map
        title = target_domain if target_domain else "System"
        memmap_output = render_memory_map(device_tree.tree, title=title)
        if memmap_file == "-":
            print(memmap_output)
        else:
            with open(memmap_file, 'w') as f:
                f.write(memmap_output)
            _info(f"memory map written to {memmap_file}")

    # Generate CPU access map visualization if requested
    if cpumap_file:
        from lopper.assists.lopper_lib import render_all_cpu_access_maps
        cpumap_output = render_all_cpu_access_maps(device_tree.tree, expand=cpumap_expand)
        if cpumap_file == "-":
            print(cpumap_output)
        else:
            with open(cpumap_file, 'w') as f:
                f.write(cpumap_output)
            _info(f"CPU access map written to {cpumap_file}")

    if not dryrun:
        # write any changes to the FDT, before we do our write
        if device_tree.dts:
            lopper.Lopper.sync( device_tree.FDT, device_tree.tree.export() )
            device_tree.write( enhanced = device_tree.enhanced )
    else:
        _info(f"--dryrun was passed, output file {output} not written")

    if server:
        _info("starting WSGI server")

        try:
            import lopper.rest
            rest_support = True
        except Exception as e:
            _error(f"rest support is not loaded, check dependencies: {e}")
            rest_support = False

        if rest_support:
            lopper.rest.sdt = device_tree
            lopper.rest.app.run()  # run our Flask app

        sys.exit(1)

    device_tree.cleanup()


if __name__ == "__main__":
    main()
