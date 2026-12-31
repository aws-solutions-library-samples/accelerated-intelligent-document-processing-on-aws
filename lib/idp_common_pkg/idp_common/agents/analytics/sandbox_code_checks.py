# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Checks on the Python the analytics agent sends to the Code Interpreter.

The analytics agent writes Python to turn ``query_results.csv`` into a chart, a table
or a short text answer, using pandas, numpy, matplotlib, SciPy, seaborn and
standard-library computation. :func:`check_sandbox_code` accepts code that stays
inside that and refuses code whose text shows it doing anything else.

What is decided by a list of what is accepted:

- **Imports.** ``import`` and ``from ... import`` name only :data:`IMPORTABLE_MODULES`
  (a data, charting and computation set) and, below them, only the submodules in
  :data:`IMPORTABLE_SUBMODULES`. ``from ... import *`` and relative imports are
  refused.
- **Navigation through a module.** An attribute chain that starts at an imported
  module may pass through a lowercase name only where the dotted path is listed in
  :data:`MODULE_NAMESPACES` (``np.random``, ``pd.api.types``), :data:`CLASS_NAMESPACES`
  (``datetime.datetime``, ``pd.options.display``) or, for colormaps and SciPy's
  distributions, :data:`OBJECT_NAMESPACES` (``plt.cm.tab20.colors``,
  ``stats.norm.ppf``). So ``pd.io.common``,
  ``np.lib.format``, ``re.enum`` and ``np.ma.core`` are refused however the names are
  spelled. A module, imported or reached by a listed path, may only be used to reach
  an attribute of it: it cannot be assigned, passed or stored, and its attributes
  cannot be assigned. A name in :data:`SUBMODULE_NAMES` (an unlisted submodule, or a
  module a package imported under another name) reached through a module or bound by
  ``from ... import`` may only be called, so it cannot be aliased and navigated
  either.
- **Files.** ``read_*`` readers other than :data:`READERS`, and every function in
  :data:`PATH_OPENERS` and :data:`PATH_WRITERS`, must be called directly with a file
  name in the working directory whose suffix is in :data:`FILE_SUFFIXES`, written as
  a literal or as a name bound only to such literals (a reader may also read an
  ``io.StringIO(...)``/``BytesIO(...)``, and a writer may target an empty one or a
  ``pd.ExcelWriter`` on such a file name, assigned or opened with ``with``), so the
  code cannot write a file Python would import or unpickle, and cannot read any
  other. ``json.load`` and ``json.dump`` take a file object and are not path
  functions.
- **Functions pandas looks up by name.** ``agg``, ``aggregate``, ``apply``,
  ``transform`` and every ``aggfunc=`` take a callable, or a string from
  :data:`AGGREGATION_NAMES`, or a literal list or dict of those. "A callable" is
  decided by syntax: a lambda, an attribute such as ``np.mean``, a name bound by
  ``def`` or ``from ... import``, or a built-in in :data:`AGGREGATION_BUILTINS`.

What is decided by a list of what is refused, because the receiver is a value only
known at run time:

- attributes and imported names starting with ``_`` (``__class__``, ``random._os``)
  other than ``__name__``,
  in :data:`REFUSED_MODULE_NAMES` (every standard-library module outside the import
  list, ``io``, and third-party and package-internal module names) or in
  :data:`REFUSED_NAMES` (native code and foreign functions, dynamic lookup and import,
  deserialisation, processes, frames, templates, settings that load code by name),
  or matching :data:`REFUSED_NAME_PREFIXES` or :data:`REFUSED_NAME_PARTS`;
- the built-ins in :data:`DYNAMIC_NAMES`, and any other name starting with ``__``
  except ``__name__``;
- a string literal holding ``://``, a double-underscore name or a format field
  reaching a refused attribute; ``**`` keyword unpacking in any call; ``allow_pickle``
  other than ``False``, as a keyword or in its position
  (:data:`PICKLE_FLAG_POSITIONS`), and the keywords in :data:`REFUSED_KEYWORDS`;
- an annotation other than a type written as names, attribute chains, subscripts
  of those, ``X | Y``, ``None`` or ``...`` (a string or a computed value is
  refused), and the functions that evaluate annotations (``singledispatch``,
  ``get_type_hints``);
- ``DataFrame.query`` other than with a plain literal expression, a matplotlib
  setting key that is computed or in :data:`REFUSED_SETTINGS`, a pandas option other
  than a full ``display.``, ``mode.`` or ``future.`` key, and a backend or style
  chosen with anything but a plain literal name.

⚠️ **This is a check on the text and syntax tree of the code, not a boundary.** It
cannot see what a value will be at run time, so it refuses the forms above rather
than proving the code cannot reach anything: a construction it does not recognise
would still run. What the sandbox itself can reach is set by the Code Interpreter,
not by this module, and narrowed inside the session by the run-time guard in
:mod:`~idp_common.agents.analytics.sandbox_runtime_guard`, which refuses processes,
sockets, loading code from pickled data and reading files outside the directories
the session needs, whatever the code's text says. The navigation lists are checked by
``test_no_route_from_an_importable_module_is_accepted``, which walks the module
attributes and submodules reachable from each importable module in the libraries
the tests have installed, and fails on any module the check accepts as a value and
on any route it accepts to a process, native, import, lookup, deserialisation or
file function. The walk follows modules, not classes or instances, and runs
against the library versions the ``[test]`` extra installs. A library version in the
sandbox that
adds a route under a new name is not covered until that name is added, and the
standard-library half of :data:`REFUSED_MODULE_NAMES` follows the interpreter that
runs this check, which need not be the session's.
"""

from __future__ import annotations

import ast
import re
import string
import sys

#: Top-level modules the code may import. Everything else is refused.
IMPORTABLE_MODULES = frozenset(
    {
        # Data and charting.
        "pandas",
        "numpy",
        "matplotlib",
        "seaborn",
        "scipy",
        # Standard-library computation, formatting and data structures. operator and
        # string are left out: attrgetter, methodcaller and Formatter.get_field look
        # attributes up by a name held in a string.
        "json",
        "math",
        "cmath",
        "statistics",
        "decimal",
        "fractions",
        "numbers",
        "random",
        "datetime",
        "time",
        "calendar",
        "zoneinfo",
        "collections",
        "itertools",
        "functools",
        "heapq",
        "bisect",
        "copy",
        "re",
        "textwrap",
        "csv",
        "io",
        "base64",
        "typing",
        "dataclasses",
        "enum",
        "warnings",
    }
)

#: Submodules that may be imported, as full dotted paths. A dotted import must name
#: one of these (``import matplotlib.pyplot as plt``, ``from scipy import stats``).
IMPORTABLE_SUBMODULES = frozenset(
    {
        "matplotlib.pyplot",
        "matplotlib.dates",
        "matplotlib.ticker",
        "matplotlib.colors",
        "matplotlib.cm",
        "matplotlib.patches",
        "matplotlib.lines",
        "matplotlib.gridspec",
        "matplotlib.figure",
        "matplotlib.markers",
        "matplotlib.patheffects",
        "numpy.linalg",
        "numpy.random",
        "numpy.fft",
        "numpy.ma",
        "numpy.polynomial",
        "numpy.polynomial.polynomial",
        "pandas.api",
        "pandas.api.types",
        "pandas.plotting",
        "pandas.tseries",
        "pandas.tseries.offsets",
        "pandas.errors",
        "scipy.stats",
        "scipy.optimize",
        "scipy.interpolate",
        "scipy.signal",
        "scipy.special",
        "scipy.cluster",
        "scipy.cluster.hierarchy",
        "scipy.cluster.vq",
        "scipy.spatial",
        "scipy.spatial.distance",
        "scipy.linalg",
        "scipy.integrate",
        "scipy.ndimage",
        "scipy.fft",
        "collections.abc",
    }
)

#: Module paths an attribute chain may pass through, besides the importable ones:
#: modules other modules expose under a second name.
MODULE_NAMESPACES = IMPORTABLE_SUBMODULES | frozenset(
    {
        "matplotlib.pyplot.cm",
        "matplotlib.pyplot.style",
        "matplotlib.style",
        "numpy.char",
        "numpy.emath",
        "pandas.offsets",
    }
)

#: Module namespaces whose lowercase attributes are objects rather than modules
#: (the colormaps in ``plt.cm.tab20.colors``, the distributions in
#: ``stats.norm.ppf``): a chain may pass through them, except through a name in
#: :data:`SUBMODULE_NAMES`, and what follows is checked by name only.
OBJECT_NAMESPACES = frozenset({"matplotlib.cm", "matplotlib.pyplot.cm", "scipy.stats"})

#: Lowercase non-module objects an attribute chain may pass through. What follows
#: them is checked by name only.
CLASS_NAMESPACES = frozenset(
    {
        "datetime.datetime",
        "datetime.date",
        "datetime.time",
        "datetime.timedelta",
        "datetime.timezone",
        "itertools.chain",
        "pandas.options",
        "pandas.options.display",
        "pandas.options.mode",
        "pandas.options.future",
        "matplotlib.colormaps",
    }
)

#: Names under which the importable packages expose modules that are not listed
#: namespaces: their public submodules (``np.dtypes``, ``matplotlib.transforms``) and
#: the names they import other modules as (``mpl``, ``np``, ``mcolors``). Reached
#: through a module, one may only be called, never used as a value or navigated, so
#: it cannot be aliased outside the namespace lists. The submodules are checked
#: against the installed libraries by
#: ``test_every_submodule_of_an_importable_package_is_refused_as_a_value``, and the
#: import names by ``test_no_route_from_an_importable_module_is_accepted``.
SUBMODULE_NAMES = frozenset(
    """
    add_newdocs api arrays artist axes axis backend_managers backend_tools basic
    bezier biasedurn bit_generator blas bsplines category chebyshev ckdtree cobyla
    collections colorbar colorizer conftest constants container contingency contour
    cython_blas cython_lapack cython_optimize cython_special decoder decomp
    decomp_cholesky decomp_lu decomp_qr decomp_schur decomp_svd dfitpack differentiate
    distributions dop dtypes elementwise encoder exceptions extensions extras fftpack
    filter_design fir_filter_design fitpack fitpack2 font_manager frequencies ft2font
    hatch hermite hermite_e holiday image indexers inset interchange interpnd
    interpolate interpolative kde kdtree laguerre lapack lapack_lite layout_engine
    lbfgsb legend legend_handler legendre linesearch lsoda lti_conversion ltisys
    matfuncs mathtext matlib matrixlib minpack minpack2 mlab moduleTNC morestats
    mrecords mstats mstats_basic mstats_extras mtrand mvn ndgriddata ndimage nonlin
    odepack odr offsetbox optimize orthogonal path polyint polyutils projections pylab
    qhull qmc quadpack quiver rbf rcsetup rec sampling sankey scale scanner sf_error
    signaltools slsqp sparse specfun special_matrices spectral spfun_stats spines
    spline stackplot stats streamplot strings table testutils text textpath tnc tool
    transform transforms tri typing units version vode waveforms wavelets widgets
    windows zeros
    Image cbar colors dateutil distance filters fourier interpolation mcolors
    measurements mhatch mimage mlegend mlines morphology mpatches mpl mtransforms np
    pandas pu ticker xpx
    algorithms axisgrid categorical distributions external matrix miscplot objects
    palettes rcmod regression relational utils widgets cm
    """.split()
)

#: The ``read_*`` readers that may be called. Every other ``read_*`` is refused
#: (``read_pickle``, ``read_hdf``, ``read_clipboard``, ``read_html``, ...).
READERS = frozenset({"read_csv", "read_table", "read_json"})

#: Suffixes of the file names a reader, opener or writer may be given.
FILE_SUFFIXES = (
    ".csv",
    ".tsv",
    ".txt",
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".pdf",
    ".html",
    ".md",
    ".xlsx",
)

#: Names that import, evaluate or look up attributes by a computed name. Each one
#: would let the code reach something its text does not spell out.
DYNAMIC_NAMES = frozenset(
    {
        "__import__",
        "__builtins__",
        "__loader__",
        "__spec__",
        "eval",
        "exec",
        "compile",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "importlib",
        "help",
        "input",
        "get_ipython",
    }
)

#: Functions that open a file or a URL by the path given as their first argument,
#: besides the
#: readers. Their first argument must be a literal file name in the working
#: directory, and they may only be called, not passed around.
PATH_OPENERS = frozenset(
    {
        "open",
        "FileIO",
        "open_code",
        "urlopen",
        "loadtxt",
        "genfromtxt",
        "fromregex",
        "load",
        "fromfile",
        "memmap",
        "DataSource",
        "ExcelFile",
        "HDFStore",
        "imread",
    }
)

#: Functions and methods that write to the path given as their first argument. The
#: same rule applies, except that an empty in-memory buffer is also accepted.
PATH_WRITERS = frozenset(
    {
        "to_csv",
        "to_excel",
        "to_parquet",
        "to_json",
        "to_feather",
        "to_stata",
        "to_html",
        "to_latex",
        "to_markdown",
        "to_xml",
        "to_orc",
        "to_string",
        "save",
        "savez",
        "savez_compressed",
        "savetxt",
        "tofile",
        "savefig",
        "imsave",
        "ExcelWriter",
    }
)

#: Keyword names under which those functions take their path.
PATH_KEYWORDS = frozenset(
    {
        "file",
        "filepath_or_buffer",
        "path",
        "io",
        "path_or_buf",
        "buf",
        "fname",
        "fp",
        "filename",
    }
)

#: Calls whose argument at this position (counted from 0) is ``allow_pickle``
#: (``np.load(file, mmap_mode, allow_pickle)``, ``np.save(file, arr, allow_pickle)``).
#: A positional argument there must be the literal ``False``, as the keyword must.
PICKLE_FLAG_POSITIONS = {"load": 2, "save": 2}

#: In-memory buffers a writer may target.
IN_MEMORY_BUFFERS = frozenset({"BytesIO", "StringIO"})

#: Module names refused as attributes and imported names wherever they appear,
#: because an allowed module that imported one exposes it as an attribute
#: (``typing.sys``, ``re.enum.bltns``). Every standard-library module outside the
#: import list is added below, except ``array``, ``select``, ``trace`` and
#: ``readline``, which are also numpy functions and file methods. ``io`` is
#: importable and still refused as an attribute (``pd.io``), so it is listed here.
_NAMED_MODULES = frozenset(
    {
        # Processes, the operating system, native code and foreign functions.
        "os",
        "posix",
        "nt",
        "sys",
        "subprocess",
        "ctypes",
        "ctypeslib",
        "cffi",
        "pty",
        "signal",
        "multiprocessing",
        "threading",
        "platform",
        "resource",
        "mmap",
        "fcntl",
        "f2py",
        "distutils",
        "setuptools",
        "pip",
        "numexpr",
        "numba",
        # Dynamic import, lookup and introspection.
        "importlib",
        "builtins",
        "bltns",
        "inspect",
        "operator",
        "types",
        "gc",
        "pkgutil",
        "pkg_resources",
        "runpy",
        "code",
        "codeop",
        "pydoc",
        "pdb",
        "six",
        "moves",
        "IPython",
        # Deserialisation that runs code.
        "pickle",
        "cPickle",
        "pkl",
        "marshal",
        "shelve",
        "dill",
        "cloudpickle",
        "joblib",
        "yaml",
        # Files, archives, templates and the network.
        "io",
        "pathlib",
        "shutil",
        "tempfile",
        "glob",
        "linecache",
        "logging",
        "zipfile",
        "tarfile",
        "socket",
        "ssl",
        "urllib",
        "urllib3",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "boto3",
        "botocore",
        "s3fs",
        "fsspec",
        "ftplib",
        "smtplib",
        "webbrowser",
        "asyncio",
        "sqlite3",
        "sqlalchemy",
        "jinja2",
        "pyarrow",
        "tables",
        "h5py",
        "openpyxl",
        "lxml",
        # Package internals that hold file, URL, handle, pickle and native helpers:
        # pd.io, pd.core, pd.compat, pd.util, np.lib, np.core, np.testing,
        # matplotlib.cbook, matplotlib.backends, scipy.io, scipy.misc.
        "lib",
        "core",
        "compat",
        "util",
        "utils",
        "testing",
        "tests",
        "cbook",
        "backends",
        "backend_bases",
        "animation",
        "texmanager",
        "dviread",
        "sphinxext",
        "misc",
        "datasets",
        "stdlib_re",
    }
)

REFUSED_MODULE_NAMES = _NAMED_MODULES | (
    frozenset(getattr(sys, "stdlib_module_names", ()))
    - IMPORTABLE_MODULES
    - {"array", "select", "trace", "readline"}
)

#: Attribute and imported names refused wherever they appear, besides module names.
REFUSED_NAMES = frozenset(
    {
        # Native libraries and foreign functions.
        "load_library",
        "CDLL",
        "cdll",
        "PyDLL",
        "pydll",
        "LibraryLoader",
        "CFUNCTYPE",
        "PYFUNCTYPE",
        "as_ctypes",
        "as_ctypes_type",
        "ndpointer",
        "dlopen",
        "FFI",
        "LowLevelCallable",
        # Evaluation, dynamic lookup and import.
        "eval",
        "exec",
        "getattr",
        "setattr",
        "delattr",
        "vars",
        "globals",
        "locals",
        "breakpoint",
        "attrgetter",
        "methodcaller",
        "Formatter",
        "get_field",
        "getattr_static",
        "getmembers",
        "getmodule",
        "currentframe",
        "get_objects",
        "get_referrers",
        "get_referents",
        "import_module",
        "reload",
        "find_spec",
        "spec_from_file_location",
        "module_from_spec",
        "lookfor",
        "get_type_hints",
        "ForwardRef",
        # Functions that evaluate annotations, which may hold text built at run time:
        # functools.singledispatch's register() reads the annotation of the function
        # it is given through get_type_hints.
        "singledispatch",
        "singledispatchmethod",
        "evaluate_forward_ref",
        "get_annotations",
        "call_annotate_function",
        "call_evaluate_function",
        "CodeType",
        "FunctionType",
        "LambdaType",
        "MethodType",
        "ModuleType",
        "FrameType",
        "get_ipython",
        "run_line_magic",
        "run_cell",
        "run_cell_magic",
        "set_trace",
        # Frame internals, which hold a frame's globals and built-ins.
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_back",
        "f_code",
        "f_trace",
        # Deserialisers.
        "Unpickler",
        "Pickler",
        # Functions that read a file named by an argument that is not a path
        # parameter: the warnings functions print the line of the file they are
        # given, and seaborn's dataset loader downloads a dataset or reads it from a
        # directory it is given.
        "showwarning",
        "formatwarning",
        "warn_explicit",
        "load_dataset",
        "get_data_home",
        # Processes.
        "system",
        "popen",
        "Popen",
        "fork",
        "forkpty",
        "kill",
        "killpg",
        "check_output",
        "check_call",
        "getoutput",
        "getstatusoutput",
        "posix_spawn",
        "posix_spawnp",
        "startfile",
        "environ",
        # pathlib.Path, which matplotlib exposes, reads and writes any path.
        "Path",
        # Templates, which run what they hold when rendered.
        "env",
        "loader",
        "from_string",
        # Writers with no place in an analysis: a database and a store.
        "to_sql",
        "to_hdf",
        "to_gbq",
        # Settings that load or run code by name.
        "backend",
        "use_backend",
        "register_backend",
        "rc_file",
        "rc_file_defaults",
        "rc_params_from_file",
        "usetex",
    }
)

#: Prefixes of refused attribute names: generator, coroutine, traceback and code
#: object internals (``gi_frame``, ``tb_frame``, ``co_code``), process launchers
#: (``spawnv``, ``execv``) and canvas file writers (``print_png``).
REFUSED_NAME_PREFIXES = (
    "gi_",
    "cr_",
    "ag_",
    "tb_",
    "co_",
    "spawn",
    "exec",
    "print_",
)

#: Parts of refused attribute names.
REFUSED_NAME_PARTS = ("pickle", "ctypes", "clipboard", "from_file", "template")

#: Keywords refused in any call: a stylesheet is a program for the XML writer, a
#: storage option configures a remote file system, and the rest choose a module or
#: run a program by name.
REFUSED_KEYWORDS = frozenset(
    {"stylesheet", "storage_options", "backend", "usetex", "usedistiller"}
)

#: Settings that make pandas or matplotlib import a module, run a program or read a
#: file by name, each with a trailing dot: a string literal equal to one of them
#: without the dot (``'backend'``, the group ``'animation'``) or starting with one
#: is refused.
REFUSED_SETTINGS = (
    "backend.",
    "plotting.backend.",
    "animation.",
    "text.usetex.",
    "text.latex.",
    "pgf.",
    "ps.usedistiller.",
    "webagg.",
)

#: Mappings that hold matplotlib's settings. A key set on one must be a literal.
SETTINGS_MAPPINGS = frozenset({"rcParams", "rcParamsDefault", "rcParamsOrig"})

#: Calls that set pandas or matplotlib settings by a key given as an argument.
SETTINGS_CALLS = frozenset({"set_option", "option_context", "rc", "rc_context"})

#: Calls that choose a matplotlib backend or style by name.
NAMED_CHOICE_CALLS = frozenset({"use", "switch_backend"})

#: Methods that call a function given by name: ``df.agg('sum')`` calls ``df.sum``.
AGGREGATION_CALLS = frozenset({"agg", "aggregate", "apply", "transform"})

#: The function names those methods may be given as strings.
AGGREGATION_NAMES = frozenset(
    {
        "sum",
        "mean",
        "median",
        "min",
        "max",
        "count",
        "size",
        "std",
        "var",
        "sem",
        "prod",
        "first",
        "last",
        "nunique",
        "unique",
        "any",
        "all",
        "idxmin",
        "idxmax",
        "cumsum",
        "cumprod",
        "cummin",
        "cummax",
        "cumcount",
        "rank",
        "abs",
        "round",
        "skew",
        "kurt",
        "quantile",
        "describe",
        "value_counts",
        "nlargest",
        "nsmallest",
        "pct_change",
        "diff",
        "shift",
        "fillna",
        "ffill",
        "bfill",
        "mode",
        "head",
        "tail",
        "nth",
        "ohlc",
        "ngroup",
    }
)

#: Keyword parameters of ``agg``/``aggregate`` and of the reductions they forward
#: to that take a string which is not a function name (``axis='columns'``), each
#: with the values it takes. On ``SeriesGroupBy.agg`` the same keyword names an
#: aggregation instead (``agg(axis='mean')`` is a column named axis), so any other
#: string under one of them is checked as an aggregation name like any keyword.
AGGREGATION_PARAMETERS = {
    "axis": frozenset({"index", "columns", "rows"}),
    "engine": frozenset({"cython", "numba", "python"}),
    "interpolation": frozenset({"linear", "lower", "higher", "midpoint", "nearest"}),
    "method": frozenset({"average", "min", "max", "first", "dense"}),
}

#: Built-ins an aggregation method may be given.
AGGREGATION_BUILTINS = frozenset(
    {
        "len",
        "sum",
        "min",
        "max",
        "list",
        "set",
        "tuple",
        "str",
        "int",
        "float",
        "bool",
        "round",
        "abs",
        "sorted",
        "any",
        "all",
    }
)

_DUNDER = re.compile(r"__[A-Za-z]\w*__")
_PLAIN_CHOICE = re.compile(r"[A-Za-z0-9_\- ]+")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`")
_PANDAS_OPTION = re.compile(r"(display|mode|future)(\.[a-z_]+)+")
# Marks a name bound by ``from ... import``.
_IMPORTED = ast.Pass()


class SandboxCodeNotAllowedError(ValueError):
    """The code uses something outside what the analytics sandbox code may use."""


def _name_refusal(name: str) -> str | None:
    """Why an attribute or imported ``name`` is refused on any receiver, or None."""
    if name.startswith("_") and name != "__name__":
        return f"attribute {name!r}"
    if name in REFUSED_MODULE_NAMES or name in REFUSED_NAMES:
        return f"attribute {name!r}"
    if name.startswith(REFUSED_NAME_PREFIXES) or any(
        part in name for part in REFUSED_NAME_PARTS
    ):
        return f"attribute {name!r}"
    if name.startswith("read_") and name not in READERS:
        return f"reader {name!r}"
    return None


def _is_local_path_literal(node: ast.AST) -> bool:
    """A string literal naming a file in the working directory: a bare file name with
    one of :data:`FILE_SUFFIXES`, and no directory separator, scheme or home prefix."""
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    value = node.value
    stem, dot, suffix = value.rpartition(".")
    return (
        "/" not in value
        and "\\" not in value
        and not value.startswith("~")
        and bool(dot)
        and stem not in ("", ".")
        and f".{suffix.lower()}" in FILE_SUFFIXES
    )


def _is_in_memory_buffer(node: ast.AST) -> bool:
    """``io.BytesIO()`` / ``StringIO()`` called with no arguments."""
    return (
        isinstance(node, ast.Call)
        and _call_name(node.func) in IN_MEMORY_BUFFERS
        and not node.args
        and not node.keywords
    )


def _is_buffer_call(node: ast.AST) -> bool:
    """``io.StringIO(...)`` / ``BytesIO(...)`` with any arguments, which a reader
    may read."""
    return isinstance(node, ast.Call) and _call_name(node.func) in IN_MEMORY_BUFFERS


def _is_local_excel_writer(node: ast.AST) -> bool:
    """``pd.ExcelWriter('report.xlsx')``, which a writer may write a sheet to."""
    return (
        isinstance(node, ast.Call)
        and _call_name(node.func) == "ExcelWriter"
        and len(node.args) == 1
        and not node.keywords
        and _is_local_path_literal(node.args[0])
    )


def _call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _takes_a_path(name: str) -> bool:
    return name in PATH_OPENERS or name in PATH_WRITERS or name.startswith("read_")


def _string_refusal(text: str) -> str | None:
    """Why a string literal is refused, or None."""
    if "://" in text:
        return "a URL in a string literal"
    if any(m.group(0) != "__main__" for m in _DUNDER.finditer(text)):
        return "a double-underscore name in a string literal"
    return _format_field_refusal(text)


def _setting_key_ok(node: ast.AST) -> bool:
    """A literal matplotlib setting key or group that is not one of
    :data:`REFUSED_SETTINGS` (``'backend'``, the group ``'animation'``)."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and not f"{node.value}.".startswith(REFUSED_SETTINGS)
    )


def _format_field_refusal(text: str) -> str | None:
    """A ``str.format`` field such as ``{0.attr}`` looks the attribute up; refuse the
    ones the attribute rules refuse."""
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError:
        return None
    fields = [field for _, field, _, _ in parsed if field]
    specs = [spec for _, _, spec, _ in parsed if spec]
    for field in fields:
        for name in re.findall(r"\.([^.\[]+)", field):
            refusal = _name_refusal(name)
            if refusal:
                return f"{refusal} in a format field"
    for spec in specs:
        refusal = _format_field_refusal(spec)
        if refusal:
            return refusal
    return None


class _Context:
    """What the whole tree says about each name: which are modules, which are bound
    only to an in-memory buffer, and how each is bound."""

    def __init__(self, tree: ast.AST) -> None:
        self.parents: dict[int, ast.AST] = {}
        for n in ast.walk(tree):
            for child in ast.iter_child_nodes(n):
                self.parents[id(child)] = n
        self.called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        # Names bound by an import, to the dotted path they stand for.
        self.module_aliases: dict[str, str] = {}
        self.class_aliases: dict[str, str] = {}
        # Names imported from json, and bound by nothing else.
        json_imports: set[str] = set()
        # Names a from-import bound to a name in SUBMODULE_NAMES: may only be called
        # (from matplotlib.pyplot import legend), as through an attribute.
        self.submodule_imports: dict[str, str] = {}
        # Every binding of every name: the value assigned, or None for any binding
        # that is not a plain single-target assignment.
        self.bindings: dict[str, list[ast.AST | None]] = {}
        single_assign_targets: dict[int, ast.AST] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                single_assign_targets[id(n.targets[0])] = n.value
            elif isinstance(n, ast.withitem) and n.optional_vars is not None:
                single_assign_targets[id(n.optional_vars)] = n.context_expr
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for alias in n.names:
                    if alias.asname:
                        self.module_aliases[alias.asname] = alias.name
                    else:
                        top = alias.name.split(".")[0]
                        self.module_aliases[top] = top
            elif isinstance(n, ast.ImportFrom) and n.module:
                for alias in n.names:
                    path = f"{n.module}.{alias.name}"
                    bound = alias.asname or alias.name
                    if n.module == "json" and not n.level:
                        json_imports.add(bound)
                    if path in MODULE_NAMESPACES:
                        self.module_aliases[bound] = path
                    elif path in CLASS_NAMESPACES:
                        self.class_aliases[bound] = path
                    elif alias.name in SUBMODULE_NAMES:
                        self.submodule_imports[bound] = path
                    self.bindings.setdefault(bound, []).append(_IMPORTED)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                self.bindings.setdefault(n.id, []).append(
                    single_assign_targets.get(id(n))
                )
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.bindings.setdefault(n.name, []).append(n)
            elif isinstance(n, ast.ClassDef):
                self.bindings.setdefault(n.name, []).append(None)
            elif isinstance(n, ast.arg):
                self.bindings.setdefault(n.arg, []).append(None)
        self.json_names = {
            name for name in json_imports if self.bindings.get(name) == [_IMPORTED]
        }
        self.buffers = self._names_bound_only_to(_is_in_memory_buffer)
        self.local_paths = self._names_bound_only_to(_is_local_path_literal)
        self.read_buffers = self._names_bound_only_to(_is_buffer_call)
        self.excel_writers = self._names_bound_only_to(_is_local_excel_writer)

    def _names_bound_only_to(self, predicate) -> set[str]:
        return {
            name
            for name, values in self.bindings.items()
            if values and all(v is not None and predicate(v) for v in values)
        }

    def parent(self, node: ast.AST) -> ast.AST | None:
        return self.parents.get(id(node))

    def is_receiver(self, node: ast.AST) -> bool:
        parent = self.parent(node)
        return isinstance(parent, ast.Attribute) and parent.value is node

    def module_path(self, node: ast.AST) -> str | None:
        """The dotted path of a module ``node`` stands for, if it is an imported
        module or a listed module namespace reached from one."""
        if isinstance(node, ast.Name):
            return self.module_aliases.get(node.id)
        if isinstance(node, ast.Attribute):
            parent = self.module_path(node.value)
            if parent is not None and f"{parent}.{node.attr}" in MODULE_NAMESPACES:
                return f"{parent}.{node.attr}"
        return None

    def class_path(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.class_aliases.get(node.id)
        if isinstance(node, ast.Attribute):
            parent = self.module_path(node.value) or self.class_path(node.value)
            if parent is not None and f"{parent}.{node.attr}" in CLASS_NAMESPACES:
                return f"{parent}.{node.attr}"
        return None


def _import_refusals(node: ast.Import | ast.ImportFrom) -> list[str]:
    found: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if not _module_importable(alias.name):
                found.append(f"import of {alias.name!r}")
        return found
    module = node.module or ""
    if node.level or not _module_importable(module):
        return [f"import from {module or '.'!r}"]
    for alias in node.names:
        path = f"{module}.{alias.name}"
        if alias.name == "*":
            found.append(f"import of every name from {module!r}")
        elif path in MODULE_NAMESPACES or path in CLASS_NAMESPACES:
            continue
        elif (
            (_takes_a_path(alias.name) and module != "json")
            or _name_refusal(alias.name)
            or (
                alias.name in IMPORTABLE_MODULES
                and alias.name != module.rsplit(".", 1)[-1]
            )
        ):
            found.append(f"import of {alias.name!r}")
    return found


def _module_importable(dotted: str) -> bool:
    parts = dotted.split(".")
    if parts[0] not in IMPORTABLE_MODULES:
        return False
    return all(
        ".".join(parts[: i + 1]) in IMPORTABLE_SUBMODULES for i in range(1, len(parts))
    )


def _attribute_refusals(node: ast.Attribute, ctx: _Context) -> list[str]:
    name = node.attr
    parent_module = ctx.module_path(node.value)
    if parent_module is not None:
        path = f"{parent_module}.{name}"
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            return [f"assignment to the module attribute {path!r}"]
        if name in SETTINGS_MAPPINGS:
            return _settings_mapping_refusals(node, ctx)
        if path in MODULE_NAMESPACES:
            if not ctx.is_receiver(node):
                return [f"the module {path!r} used as a value"]
            return []
        if path in CLASS_NAMESPACES:
            return []
        names_a_module = name in SUBMODULE_NAMES or (
            name in IMPORTABLE_MODULES and name != parent_module.rsplit(".", 1)[-1]
        )
        if names_a_module and id(node) not in ctx.called:
            return [f"the module {path!r} used as a value"]
        # Colormaps and distributions may be navigated; submodules may not.
        if (
            parent_module not in OBJECT_NAMESPACES
            and ctx.is_receiver(node)
            and name[:1].islower()
        ):
            return [f"a chain through {path!r}, which is not a listed module namespace"]
    elif ctx.class_path(node) is not None:
        return []
    refusal = _name_refusal(name)
    if refusal:
        return [refusal]
    if _takes_a_path(name) and id(node) not in ctx.called:
        return [f"{name!r} used other than by calling it"]
    if name == "query" and id(node) not in ctx.called:
        return [f"{name!r} used other than by calling it"]
    if name in NAMED_CHOICE_CALLS | SETTINGS_CALLS and id(node) not in ctx.called:
        return [f"{name!r} used other than by calling it"]
    if name in SETTINGS_MAPPINGS:
        return _settings_mapping_refusals(node, ctx)
    return []


def _settings_mapping_refusals(node: ast.AST, ctx: _Context) -> list[str]:
    """``rcParams`` may be read, subscripted with a literal key, or updated with a
    literal dict whose keys are literals. Anything else could set a key the code
    computed."""
    parent = ctx.parent(node)
    if isinstance(parent, ast.Subscript) and parent.value is node:
        if _setting_key_ok(parent.slice):
            return []
        return [_SETTING_REFUSAL]
    if isinstance(parent, ast.Attribute) and parent.value is node:
        call = ctx.parent(parent)
        if isinstance(call, ast.Call) and call.func is parent:
            if call.keywords or not all(_literal_keyed(a) for a in call.args):
                return [_SETTING_REFUSAL]
            return []
        return [f"attribute {parent.attr!r} of the matplotlib settings"]
    return ["the matplotlib settings used as a value"]


_SETTING_REFUSAL = (
    "a matplotlib setting with a computed key, or one that loads a module or runs a "
    "program by name"
)


def _literal_keyed(node: ast.AST) -> bool:
    """A setting key, or a dict of settings, written out as literals."""
    if isinstance(node, ast.Dict):
        return all(k is not None and _setting_key_ok(k) for k in node.keys)
    return _setting_key_ok(node)


def _name_refusals(node: ast.Name, ctx: _Context) -> list[str]:
    if node.id in DYNAMIC_NAMES or (node.id.startswith("__") and node.id != "__name__"):
        return [f"use of {node.id!r}"]
    if isinstance(node.ctx, ast.Load):
        if node.id in ctx.module_aliases and not ctx.is_receiver(node):
            return [f"the module {ctx.module_aliases[node.id]!r} used as a value"]
        if node.id in ctx.submodule_imports and id(node) not in ctx.called:
            return [f"the module {ctx.submodule_imports[node.id]!r} used as a value"]
        if node.id in PATH_OPENERS and id(node) not in ctx.called:
            return [f"{node.id!r} used other than by calling it"]
        if node.id in SETTINGS_MAPPINGS:
            return _settings_mapping_refusals(node, ctx)
    return []


def _path_call_refusals(node: ast.Call, name: str, ctx: _Context) -> list[str]:
    if any(kw.arg is None for kw in node.keywords) or any(
        isinstance(a, ast.Starred) for a in node.args
    ):
        return [f"{name}() with unpacked arguments"]
    first = node.args[0] if node.args else None
    if first is None:
        first = next(
            (kw.value for kw in node.keywords if kw.arg in PATH_KEYWORDS), None
        )
    if first is None:
        return []
    if (
        _is_local_path_literal(first)
        or (isinstance(first, ast.Name) and first.id in ctx.local_paths)
        or (
            name.startswith("read_")
            and (
                _is_buffer_call(first)
                or (isinstance(first, ast.Name) and first.id in ctx.read_buffers)
            )
        )
    ) or (
        name in PATH_WRITERS
        and (
            _is_in_memory_buffer(first)
            or (
                isinstance(first, ast.Name)
                and (first.id in ctx.buffers or first.id in ctx.excel_writers)
            )
        )
    ):
        return []
    return [
        f"{name}() of a path other than a literal file name in the working directory "
        "with a data or image suffix"
    ]


def _query_refusals(node: ast.Call) -> list[str]:
    """``df.query`` evaluates its expression. Accept a literal expression that names
    columns and compares them with literals, and nothing that reaches a local name
    (``@``), calls something or follows an attribute."""
    if (
        len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and all(kw.arg == "inplace" for kw in node.keywords)
    ):
        bare = _QUOTED.sub("", node.args[0].value)
        if not re.search(r"[@(\\]|\.\s*[A-Za-z_]", bare):
            return []
    return ["query() other than with a literal expression of columns and values"]


def _settings_call_refusals(node: ast.Call, name: str) -> list[str]:
    """``set_option``/``option_context`` take key, value pairs; ``rc`` a literal
    group; ``rc_context`` a literal dict."""
    if any(isinstance(a, ast.Starred) for a in node.args):
        return [f"{name}() with unpacked arguments"]
    if name in ("set_option", "option_context"):
        # pandas matches an option key as a regular expression against every key,
        # so a fragment can name an option it does not spell out. Accept full keys
        # in the display, mode and future groups only.
        if (
            all(
                isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and _PANDAS_OPTION.fullmatch(k.value)
                for k in node.args[::2]
            )
            and not node.keywords
        ):
            return []
        return [
            f"{name}() with a key other than a full display., mode. or future. "
            "option name"
        ]
    if name == "rc":
        if node.args and _setting_key_ok(node.args[0]):
            return []
        return [_SETTING_REFUSAL]
    values = list(node.args[:1]) + [kw.value for kw in node.keywords if kw.arg == "rc"]
    if (
        len(node.args) <= 1
        and all(kw.arg == "rc" for kw in node.keywords)
        and all(isinstance(v, ast.Dict) and _literal_keyed(v) for v in values)
    ):
        return []
    return [_SETTING_REFUSAL]


def _named_choice_refusals(node: ast.Call, name: str) -> list[str]:
    """``matplotlib.use`` and ``style.use`` take a backend or style name, and load a
    module or a file for anything else. Accept a plain literal name only."""
    if (
        len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and _PLAIN_CHOICE.fullmatch(node.args[0].value)
    ):
        return []
    return [f"{name}() other than with a plain literal name"]


def _aggregation_spec_ok(node: ast.AST, ctx: _Context, depth: int = 0) -> bool:
    """A function given to ``agg``/``apply``/``transform``/``aggfunc``: a callable
    the code names, or a string from :data:`AGGREGATION_NAMES`, or a literal list,
    tuple or dict of those."""
    if depth > 3:
        return False
    if isinstance(node, ast.Constant):
        return not isinstance(node.value, str) or node.value in AGGREGATION_NAMES
    if isinstance(node, (ast.Lambda, ast.Attribute)):
        return True
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_aggregation_spec_ok(e, ctx, depth + 1) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            v is not None and _aggregation_spec_ok(v, ctx, depth + 1)
            for v in node.values
        )
    if isinstance(node, ast.Name):
        values = ctx.bindings.get(node.id)
        if values is None:
            return node.id in AGGREGATION_BUILTINS
        # A module imported by name is refused as a value by the name rule.
        if all(
            v is _IMPORTED or isinstance(v, (ast.FunctionDef, ast.AsyncFunctionDef))
            for v in values
        ):
            return True
        return all(
            v is not None
            and v is not _IMPORTED
            and not isinstance(v, (ast.FunctionDef, ast.AsyncFunctionDef))
            and _aggregation_spec_ok(v, ctx, depth + 1)
            for v in values
        )
    return False


def _aggregation_refusals(node: ast.Call, name: str, ctx: _Context) -> list[str]:
    if any(kw.arg is None for kw in node.keywords) or any(
        isinstance(a, ast.Starred) for a in node.args
    ):
        return [f"{name}() with unpacked arguments"]
    specs = list(node.args[:1]) + [kw.value for kw in node.keywords if kw.arg == "func"]
    if name in ("agg", "aggregate"):
        for kw in node.keywords:
            if kw.arg == "func":
                continue
            value = kw.value
            if isinstance(value, ast.Tuple) and len(value.elts) == 2:
                specs.append(value.elts[1])
            elif isinstance(value, ast.Call) and _call_name(value.func) == "NamedAgg":
                continue
            elif not isinstance(value, ast.Constant) or (
                isinstance(value.value, str)
                and value.value not in AGGREGATION_PARAMETERS.get(kw.arg or "", ())
            ):
                # SeriesGroupBy.agg(total='sum') names an aggregation as a string.
                specs.append(value)
    if all(_aggregation_spec_ok(s, ctx) for s in specs):
        return []
    return [
        f"{name}() with an argument that is neither a function named in the code nor "
        "a literal aggregation name. pandas' agg, apply and transform take a function "
        "or one of " + ", ".join(sorted(AGGREGATION_NAMES))
    ]


def _is_json_call(func: ast.AST, ctx: _Context) -> bool:
    """``json.load(f)`` reads a file object the code opened; it is not numpy's
    ``load``."""
    if isinstance(func, ast.Name):
        return func.id in ctx.json_names
    return isinstance(func, ast.Attribute) and ctx.module_path(func.value) == "json"


def _call_refusals(node: ast.Call, ctx: _Context) -> list[str]:
    found: list[str] = []
    name = _call_name(node.func)
    for kw in node.keywords:
        if kw.arg is None:
            found.append("a call with ** keyword unpacking")
        elif kw.arg in REFUSED_KEYWORDS:
            found.append(f"the keyword {kw.arg!r}")
        elif kw.arg == "allow_pickle" and not (
            isinstance(kw.value, ast.Constant) and kw.value.value is False
        ):
            found.append("allow_pickle other than False")
        elif kw.arg == "aggfunc" and not _aggregation_spec_ok(kw.value, ctx):
            found.append("aggfunc that is neither a callable nor an aggregation name")
    position = PICKLE_FLAG_POSITIONS.get(name)
    if (
        position is not None
        and len(node.args) > position
        and not _is_json_call(node.func, ctx)
        and not (
            isinstance(node.args[position], ast.Constant)
            and node.args[position].value is False
        )
    ):
        found.append(
            f"a third positional argument to {name}(), where numpy takes allow_pickle "
            "(pass allow_pickle=False by keyword)"
        )
    if _takes_a_path(name) and not _is_json_call(node.func, ctx):
        found += _path_call_refusals(node, name, ctx)
    if name == "query" and isinstance(node.func, ast.Attribute):
        found += _query_refusals(node)
    if name in SETTINGS_CALLS:
        found += _settings_call_refusals(node, name)
    if name in NAMED_CHOICE_CALLS:
        found += _named_choice_refusals(node, name)
    if name in AGGREGATION_CALLS and isinstance(node.func, ast.Attribute):
        found += _aggregation_refusals(node, name, ctx)
    if name == "NamedAgg":
        specs = node.args[1:2] + [
            kw.value for kw in node.keywords if kw.arg == "aggfunc"
        ]
        if not all(_aggregation_spec_ok(s, ctx) for s in specs):
            found.append("NamedAgg with a function that is not an aggregation name")
    return found


def _annotation_ok(node: ast.AST | None, depth: int = 0) -> bool:
    """An annotation written as a type: names, attribute chains, subscripts of those,
    ``X | Y``, ``None`` and ``...``. A string, a call or any other value is refused,
    because a function that evaluates annotations would evaluate it."""
    if node is None:
        return True
    if depth > 20:
        return False
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Attribute):
        return _annotation_ok(node.value, depth + 1)
    if isinstance(node, ast.Constant):
        return node.value is None or node.value is Ellipsis
    if isinstance(node, ast.Subscript):
        return _annotation_ok(node.value, depth + 1) and _annotation_ok(
            node.slice, depth + 1
        )
    if isinstance(node, (ast.Tuple, ast.List)):
        return all(_annotation_ok(e, depth + 1) for e in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_ok(node.left, depth + 1) and _annotation_ok(
            node.right, depth + 1
        )
    return False


def _annotations(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.arg):
        return [node.annotation] if node.annotation is not None else []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [node.returns] if node.returns is not None else []
    if isinstance(node, ast.AnnAssign):
        return [node.annotation]
    return []


def _refusals(tree: ast.AST) -> list[str]:
    ctx = _Context(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if any(not _annotation_ok(a) for a in _annotations(node)):
            found.append("an annotation that is not a type name")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found += _import_refusals(node)
        elif isinstance(node, ast.Name):
            found += _name_refusals(node, ctx)
        elif isinstance(node, ast.Attribute):
            found += _attribute_refusals(node, ctx)
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = (
                node.value
                if isinstance(node.value, str)
                else node.value.decode("latin-1")
            )
            refusal = _string_refusal(text)
            if refusal:
                found.append(refusal)
        elif isinstance(node, ast.Call):
            found += _call_refusals(node, ctx)
        elif isinstance(node, ast.MatchClass):
            # case C(attr=x) reads x.attr, the same lookup an attribute does.
            for attr in node.kwd_attrs:
                refusal = _name_refusal(attr)
                if refusal:
                    found.append(refusal)
        elif isinstance(node, ast.AugAssign):
            target = node.target
            if _call_name(target) in SETTINGS_MAPPINGS:
                found.append(
                    "an in-place update of the matplotlib settings; use "
                    "rcParams.update() with a literal dict"
                )
    return found


def check_sandbox_code(code: str) -> None:
    """Raise :class:`SandboxCodeNotAllowedError` if ``code`` uses anything this
    module refuses. The message is written for the agent, so it can rewrite the code.
    """
    if not isinstance(code, str) or not code.strip():
        raise SandboxCodeNotAllowedError("The code is empty.")
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise SandboxCodeNotAllowedError(
            f"The code is not valid Python ({e.msg}, line {e.lineno}). Shell and "
            "notebook commands are not available."
        ) from None
    refusals = _refusals(tree)
    if refusals:
        unique = sorted(set(refusals))
        hint = (
            " Read a column as df['name'] rather than df.name."
            if any(re.fullmatch(r"attribute '[A-Za-z]\w*'", r) for r in unique)
            else ""
        )
        raise SandboxCodeNotAllowedError(
            "The code was not run because it uses: "
            + "; ".join(unique)
            + ". Analytics code reads only 'query_results.csv', may import only: "
            + ", ".join(sorted(IMPORTABLE_MODULES))
            + ", and the submodules "
            + ", ".join(sorted(IMPORTABLE_SUBMODULES))
            + "."
            + hint
        )
