# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Analytics sandbox code reads only the query result and imports only data,
charting and computation modules.

The accepted side is derived from the authority the agent writes from: every Python
example its own prompt carries (``load_python_plot_generation_examples``) must pass.
"""

import importlib
import inspect
import json
import pkgutil
import re
import sys
import types
from typing import Any
from unittest.mock import MagicMock

import pytest

from idp_common.agents.analytics import sandbox_code_checks
from idp_common.agents.analytics.config import load_python_plot_generation_examples
from idp_common.agents.analytics.sandbox_code_checks import (
    SandboxCodeNotAllowedError,
    check_sandbox_code,
)
from idp_common.agents.analytics.sandbox_runtime_guard import GUARD_SOURCE, guarded_code


@pytest.fixture(autouse=True)
def _keep_the_recursion_limit():
    """The module walk imports every submodule of the analytics libraries, and one
    of those imports (jedi, pulled in by seaborn) raises the interpreter's recursion
    limit for the whole process. Restore it, so a test that later runs in the same
    worker sees the limit it was written against."""
    limit = sys.getrecursionlimit()
    yield
    sys.setrecursionlimit(limit)


def _prompt_examples():
    blocks = re.findall(
        r"```python\n(.*?)```", load_python_plot_generation_examples(), re.S
    )
    return blocks


HEAD = (
    "import pandas as pd\nimport numpy as np\ndf = pd.read_csv('query_results.csv')\n"
)

ACCEPTED = [
    pytest.param(
        "import pandas as pd\nfrom typing import Optional\n"
        "def total(df: pd.DataFrame, col: str | None = None, "
        "n: Optional[list[int]] = None) -> dict[str, float]:\n"
        "    return {}\n"
        "rows: list[tuple[int, ...]] = []",
        id="annotations-written-as-types",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\nprint(df.shape)",
        id="read-the-result-file",
    ),
    pytest.param(
        "import numpy as np\nimport json\nprint(json.dumps({'m': float(np.mean([1, 2]))}))",
        id="numpy-and-json",
    ),
    pytest.param(
        "from collections import Counter\nprint(Counter('abc'))", id="from-stdlib"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.figure()", id="matplotlib-submodule"
    ),
    pytest.param("print('ok')", id="plain"),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "df['d'] = pd.to_datetime(df['date'])\n"
        "df['n'] = pd.to_numeric(df['c'], errors='coerce')\n"
        "df['t'] = pd.to_timedelta(df['s'], unit='s')",
        id="pandas-converters",
    ),
    pytest.param(
        "import io\nimport matplotlib.pyplot as plt\nplt.savefig(io.BytesIO())",
        id="savefig-to-memory",
    ),
    pytest.param(
        "import io\nimport matplotlib.pyplot as plt\nb = io.BytesIO()\n"
        "plt.savefig(b, format='png')",
        id="savefig-to-a-named-buffer",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "df.to_csv('out.csv', index=False)",
        id="writer-to-a-local-name",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "read_count = int(df['read_count'].sum())\nprint(read_count)",
        id="variable-named-like-a-reader",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "m = df.groupby('k')['v'].sum().reset_index()\n"
        "p = df.pivot_table(index='a', columns='b', values='v', aggfunc='sum')\n"
        "df['d'] = pd.to_datetime(df['d']).dt.strftime('%Y-%m-%d')\n"
        "print(f'{m.v.sum():,.2f}', '{:.1%}'.format(0.5))",
        id="groupby-pivot-dates-formatting",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "print(df.to_json(orient='records'))\nrows = df.to_dict('records')",
        id="to-methods-without-a-path",
    ),
    # Charting with matplotlib on the caller's rows.
    pytest.param(
        "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
        + HEAD
        + "fig, ax = plt.subplots(figsize=(8, 4))\n"
        "ax.bar(df['document_type'], df['count'], color=plt.cm.viridis(0.5))\n"
        "ax.set_title('Documents by type')\nplt.xticks(rotation=45)\n"
        "plt.tight_layout()\nplt.savefig('chart.png', dpi=100)\nplt.close(fig)",
        id="matplotlib-bar-chart-to-a-file",
    ),
    pytest.param(
        "import io, base64\nimport matplotlib.pyplot as plt\n"
        + HEAD
        + "buf = io.BytesIO()\n"
        "df.plot(kind='line', x='d', y='v')\nplt.savefig(buf, format='png')\n"
        "print(base64.b64encode(buf.getvalue()).decode())",
        id="chart-to-base64",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.style.use('ggplot')\n"
        "plt.rcParams['font.size'] = 10\nplt.rcParams.update({'figure.dpi': 100})\n"
        "plt.rc('axes', titlesize=12)\nwith plt.rc_context({'lines.linewidth': 2}):\n"
        "    plt.plot([1, 2], [3, 4])\nprint(plt.rcParams['font.size'])",
        id="matplotlib-settings-with-literal-keys",
    ),
    pytest.param(
        "import matplotlib.dates as mdates\nimport matplotlib.ticker as mticker\n"
        "from matplotlib.ticker import FuncFormatter\nimport matplotlib.pyplot as plt\n"
        "fig, ax = plt.subplots()\n"
        "ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'))\n"
        "ax.yaxis.set_major_locator(mticker.MaxNLocator(5))\n"
        "ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:,.0f}'))",
        id="matplotlib-axis-formatters",
    ),
    pytest.param(
        "from matplotlib import pyplot as plt\nfrom matplotlib import colors\n"
        "c = colors.to_hex('red')\nplt.pie([1, 2], colors=[c, 'blue'])",
        id="matplotlib-from-imports",
    ),
    # numpy on the caller's rows.
    pytest.param(
        HEAD + "rng = np.random.default_rng(0)\nnoise = rng.normal(size=len(df))\n"
        "df['z'] = np.where(df['v'] > 0, np.log1p(df['v']), np.nan)\n"
        "nums = df.select_dtypes(include=[np.number]).astype(np.float64)\n"
        "m = np.array([[1, 2], [3, 4]])\nprint(np.trace(m), np.linalg.norm(m))\n"
        "print(np.stack([m, m]).shape, np.select([m > 1], [m]), np.copy(m))\n"
        "np.random.seed(1)\nprint(np.percentile(df['v'], 90), np.inf, np.pi)",
        id="numpy-computation",
    ),
    # pandas aggregation, reshaping and dates.
    pytest.param(
        HEAD + "from statistics import mean\n"
        "a = df.groupby('k').agg({'v': 'sum', 'w': ['min', 'max']})\n"
        "b = df.groupby('k').agg(total=('v', 'sum'), n=('v', 'count'))\n"
        "c = df.groupby('k').agg(avg=pd.NamedAgg(column='v', aggfunc='mean'))\n"
        "d = df.pivot_table(index='a', columns='b', values='v', aggfunc='sum')\n"
        "e = df['v'].agg(['sum', 'mean'])\nf = df.groupby('k')['v'].transform('sum')\n"
        "g = df[['v']].agg(np.mean)\nh = df['v'].agg(mean)\n"
        "i = df.groupby('k')['v'].agg(lambda s: s.max() - s.min())\n"
        "j = df.groupby('k').agg('sum', numeric_only=True)",
        id="pandas-aggregations",
    ),
    pytest.param(
        HEAD + "def label(row):\n    return f\"{row['k']}: {row['v']}\"\n"
        "df['label'] = df.apply(label, axis=1)\n"
        "df['u'] = df['name'].apply(str.upper)\n"
        "df['n'] = df[['a', 'b']].apply(pd.to_numeric, errors='coerce').sum(axis=1)\n"
        "how = 'mean'\nprint(df['v'].agg(how), df['v'].apply(len))",
        id="pandas-apply-with-callables",
    ),
    pytest.param(
        HEAD + "late = df.query(\"status == 'FAILED' and pages > 2\")\n"
        "w2 = df.query(\"`document type` == 'W2' or v >= 1.5\")\n"
        "df.query('v > 0', inplace=True)",
        id="pandas-query-on-columns",
    ),
    pytest.param(
        HEAD + "pd.set_option('display.max_columns', None)\n"
        "with pd.option_context('display.max_rows', 10, 'display.width', 200):\n"
        "    print(df)\npd.options.display.max_rows = 50\n"
        "print(pd.api.types.is_numeric_dtype(df['v']))",
        id="pandas-display-options",
    ),
    pytest.param(
        HEAD + "from pandas.api.types import is_numeric_dtype\n"
        "df['d'] = pd.to_datetime(df['d'])\n"
        "monthly = df.resample('ME', on='d')['v'].sum()\n"
        "df['m'] = df['d'].dt.to_period('M').astype(str)\n"
        "end = pd.Timestamp.now() + pd.offsets.MonthEnd(0)\n"
        "long = df.melt(id_vars=['k']).stack()\n"
        "both = df.merge(df, on='k', how='left')\nprint(is_numeric_dtype(df['v']))",
        id="pandas-dates-and-reshaping",
    ),
    # Standard-library computation.
    pytest.param(
        "import datetime\nfrom datetime import datetime as dt, timedelta\n"
        "now = datetime.datetime.now(datetime.timezone.utc)\n"
        "week = dt.now() - timedelta(days=7)\nday = datetime.date.today()\n"
        "print(isinstance(now, datetime.datetime), week, day)",
        id="datetime",
    ),
    pytest.param(
        "import itertools, collections.abc, copy\nfrom copy import deepcopy\n"
        "from collections import Counter, defaultdict\n"
        "flat = list(itertools.chain.from_iterable([[1], [2]]))\n"
        "print(isinstance(flat, collections.abc.Sequence), copy.deepcopy(flat))",
        id="itertools-collections-copy",
    ),
    pytest.param(
        "from scipy import stats\nimport scipy.stats as st\n"
        "print(stats.linregress([1, 2, 3], [2, 4, 6]), st.f_oneway([1, 2], [3, 4]))",
        id="scipy-stats",
    ),
    pytest.param(
        "import json\nresult = {'responseType': 'text', 'text': '{:,.2f}'.format(1.5)}\n"
        "with open('result.json', 'w') as f:\n    json.dump(result, f)\n"
        "if __name__ == '__main__':\n    print(json.dumps(result))",
        id="json-to-a-local-file",
    ),
    pytest.param(
        "x = {'a': 1}\nmatch x:\n    case {'a': n}:\n        print(n)\n"
        "    case str(real=r):\n        print(r)",
        id="match-statement",
    ),
    pytest.param("print('{ is not a format field')", id="unbalanced-brace"),
    pytest.param(
        "import matplotlib.pyplot as plt\nprint(plt.rcParams.get('font.size'))",
        id="matplotlib-setting-read",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\ncolors = plt.cm.tab20.colors\n"
        "c = plt.cm.viridis.reversed()\noutput_file = 'chart.png'\n"
        "plt.savefig(output_file)",
        id="colormap-attributes-and-a-named-file",
    ),
    pytest.param(
        "import io, base64\nimport matplotlib.pyplot as plt\n"
        "with io.BytesIO() as buf:\n    plt.savefig(buf, format='png')\n"
        "    data = base64.b64encode(buf.getvalue()).decode()",
        id="savefig-to-a-with-buffer",
    ),
    pytest.param(
        "import json\nfrom json import load\nwith open('result.json') as f:\n"
        "    first = f.readline()\n    f.seek(0)\n    data = json.load(f)",
        id="json-load-from-a-file-object",
    ),
    pytest.param(
        HEAD + "backend = df[df['team'] == 'backend']\n"
        "print('backend latency by day', 'animation frames')",
        id="strings-that-start-like-a-setting",
    ),
    pytest.param(
        "import matplotlib\nfrom scipy.stats import gaussian_kde\n"
        "from scipy.ndimage import gaussian_filter1d\n"
        "cmap = matplotlib.colormaps.get_cmap('viridis')\n"
        "kde = gaussian_kde([1, 2, 3])\nprint(kde.evaluate([1.5]))",
        id="colormap-registry-kde-and-ndimage",
    ),
    pytest.param(
        "from scipy import stats\nimport scipy.stats as st\n"
        "z = stats.norm.ppf(0.975)\nlo, hi = stats.t.interval(0.95, 9)\n"
        "mu, sigma = st.norm.fit([1, 2, 3])\nprint(st.norm.pdf(0), z, lo, hi)",
        id="scipy-distributions",
    ),
    pytest.param(
        "import io\nimport json\nfrom json import load\nimport pandas as pd\n"
        "with open('result.json') as f:\n    data = load(f)\n"
        "df = pd.read_csv(io.StringIO('a,b\\n1,2'))\n"
        "js = pd.read_json(io.StringIO(json.dumps([{'a': 1}])))\n"
        "def f():\n    pass\nprint(f.__name__, type(df).__name__)",
        id="json-load-name-buffers-and-dunder-name",
    ),
    pytest.param(
        HEAD + "t = df.groupby('k')['v'].agg(total='sum', n='count')",
        id="named-agg-strings",
    ),
    pytest.param(
        HEAD + "a = df.agg('sum', axis='columns')\n"
        "b = df.aggregate(['sum', 'mean'], axis='index', numeric_only=True)",
        id="agg-with-string-parameters",
    ),
    pytest.param(
        HEAD + "q = df.groupby('k')['v'].agg('quantile', 0.9, interpolation='linear')\n"
        "r = df.groupby('k')['v'].agg('rank', method='dense')\n"
        "s = df.groupby('k')['v'].agg(total='sum', engine='cython')\n"
        "from matplotlib.pyplot import legend, table\nlegend()",
        id="agg-parameter-values-and-pyplot-functions",
    ),
    pytest.param(
        "import io\nimport pandas as pd\nsrc = io.StringIO('a\\n1')\n"
        "df = pd.read_csv(src)\nbuf = io.StringIO()\ndf.to_csv(buf)\nbuf.seek(0)\n"
        "again = pd.read_csv(buf)",
        id="reader-of-a-named-buffer",
    ),
    pytest.param(
        HEAD + "with pd.ExcelWriter('report.xlsx') as writer:\n"
        "    df.to_excel(writer, sheet_name='data')\n"
        "    df.describe().to_excel(writer, sheet_name='summary')",
        id="excel-writer-with-sheets",
    ),
    pytest.param(
        "import numpy as np\na = np.load('a.txt', None, False)\n"
        "np.save('b.txt', a, False)\n"
        "rows = np.fromregex('query_results.csv', r'(\\w+),', dtype=[('k', 'U9')])",
        id="numpy-load-save-with-the-pickle-flag-off-and-a-regex-reader",
    ),
]

REFUSED = [
    pytest.param("import socket", id="socket"),
    pytest.param("import urllib.request", id="urllib"),
    pytest.param("from http import client", id="http-client"),
    pytest.param("import http.client", id="http-client-dotted"),
    pytest.param("import requests", id="requests"),
    pytest.param("import httpx", id="httpx"),
    pytest.param("import aiohttp", id="aiohttp"),
    pytest.param("import boto3", id="boto3"),
    pytest.param("from botocore.session import Session", id="botocore"),
    pytest.param("import subprocess\nsubprocess.run(['curl', 'x'])", id="subprocess"),
    pytest.param("import os\nos.system('wget x')", id="os"),
    pytest.param("import sys", id="sys"),
    pytest.param("import ssl", id="ssl"),
    pytest.param("import pandas, socket", id="second-name-in-one-import"),
    pytest.param("from . import x", id="relative-import"),
    pytest.param("s = __import__('socket')", id="dunder-import"),
    pytest.param("import importlib", id="importlib-import"),
    pytest.param("exec('import socket')", id="exec"),
    pytest.param("eval('1')", id="eval"),
    pytest.param("import pandas as pd\nf = getattr(pd, 'read_html')", id="getattr"),
    pytest.param("x = ().__class__.__base__.__subclasses__()", id="dunder-attribute"),
    pytest.param("u = 'https://remote.example/x'", id="https-literal"),
    pytest.param("u = b'http://remote.example/x'", id="http-bytes-literal"),
    pytest.param("u = f'https://{host}/x'", id="url-in-f-string"),
    pytest.param(
        "import pandas as pd\npd.read_csv('s3://bucket/key.csv')", id="s3-literal"
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "other = pd.read_csv(df['link'][0])",
        id="reader-with-a-computed-path",
    ),
    pytest.param(
        "import pandas as pd\npd.read_html(filepath_or_buffer=x)", id="reader-keyword"
    ),
    pytest.param("data = open(path).read()", id="open-computed-path"),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "df.to_csv(df['link'][0])",
        id="writer-with-a-computed-path",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.savefig(target)", id="savefig-computed"
    ),
    pytest.param("import numpy as np\nnp.loadtxt(p)", id="numpy-loader"),
    pytest.param("import random\nrandom._os.system('id')", id="private-attribute"),
    pytest.param(
        "import typing\ntyping.sys.modules['os'].system('id')", id="module-attribute"
    ),
    pytest.param(
        "import pandas as pd\npd.io.common.os.listdir('.')", id="nested-module-attr"
    ),
    pytest.param(
        "import pandas as pd\npd.read_csv(**{'filepath_or_buffer': u})",
        id="unpacked-keywords",
    ),
    pytest.param("import pandas as pd\npd.read_csv(*args)", id="unpacked-positional"),
    pytest.param("import pandas as pd\npd.ExcelFile(u)", id="excel-file"),
    pytest.param("import pandas as pd\npd.io.common.urlopen(u)", id="urlopen"),
    pytest.param("open('/proc/self/environ')", id="absolute-literal-path"),
    pytest.param("open('../x')", id="parent-literal-path"),
    pytest.param("import io\nio.FileIO(p)", id="fileio"),
    pytest.param("import numpy as np\nnp.memmap(p)", id="memmap"),
    pytest.param("import io\nf = io.open\nf(p)", id="opener-alias"),
    pytest.param("from io import open", id="opener-import"),
    pytest.param(
        "import io\nimport matplotlib.pyplot as plt\nb = io.BytesIO()\nb = target\n"
        "plt.savefig(b)",
        id="buffer-name-rebound",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "df.to_csv('/tmp/x.csv')",
        id="writer-absolute-path",
    ),
    pytest.param(
        "import operator, random\noperator.attrgetter('_os')(random).system('id')",
        id="attrgetter",
    ),
    pytest.param(
        "import string, random\n"
        "string.Formatter().get_field('0._os', [random], {})[0].system('id')",
        id="formatter-get-field",
    ),
    pytest.param("import pandas as pd\npd.io.common.get_handle(p, 'r')", id="pd-io"),
    pytest.param("import io\nio.open_code(p)", id="open-code"),
    pytest.param("import numpy as np\nnp.lib.format.open_memmap(p)", id="np-lib"),
    pytest.param("import scipy.io\nscipy.io.loadmat(p)", id="scipy-io-import"),
    pytest.param("from scipy.io import wavfile\nwavfile.read(p)", id="scipy-io-from"),
    pytest.param(
        "import matplotlib.cbook as cb\ncb.to_filehandle(p)", id="matplotlib-cbook"
    ),
    pytest.param("f = open\nf(p)", id="bare-opener-alias"),
    pytest.param("import pandas as pd\npd.HDFStore(p)", id="hdfstore"),
    pytest.param("open('proc/self/environ')", id="relative-path-with-directory"),
    pytest.param(
        "import io\nimport pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "b = io.BytesIO()\nfor b in [target]:\n    df.to_csv(b)",
        id="buffer-rebound-by-for",
    ),
    pytest.param(
        "import io\nimport pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "b = io.BytesIO()\nif (b := target):\n    df.to_csv(b)",
        id="buffer-rebound-by-walrus",
    ),
    pytest.param(
        "import io\nimport pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "b = io.BytesIO()\nwith thing() as b:\n    df.to_csv(b)",
        id="buffer-rebound-by-with",
    ),
    pytest.param(
        "import pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "def write(b):\n    df.to_csv(b)",
        id="writer-target-is-a-parameter",
    ),
    pytest.param(
        "import io\nimport pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "b = io.BytesIO()\ndef b():\n    pass\ndf.to_csv(b)",
        id="buffer-name-also-a-function",
    ),
    pytest.param(
        "import io\nimport pandas as pd\ndf = pd.read_csv('query_results.csv')\n"
        "b = io.BytesIO()\nclass b:\n    pass\ndf.to_csv(b)",
        id="buffer-name-also-a-class",
    ),
    pytest.param("from .pandas import x", id="relative-import-of-allowed-name"),
    pytest.param("from random import _os", id="import-private-name"),
    pytest.param("v = vars()", id="vars"),
    pytest.param("b = __builtins__", id="builtins-name"),
    pytest.param("import pandas as pd\nx = pd.io.common.os", id="os-attribute"),
    pytest.param("import json\nx = json.os", id="os-attribute-direct"),
    pytest.param("import random\nx = random.platform", id="platform-attribute"),
    pytest.param("!curl remote.example", id="shell-line"),
    pytest.param("%pip install requests", id="notebook-magic"),
    pytest.param("", id="empty"),
    # Native code and foreign functions, under any spelling.
    pytest.param(
        "import numpy as np\nnp.ctypeslib.load_library('libc', '.')", id="np-ctypeslib"
    ),
    pytest.param("import numpy.ctypeslib", id="np-ctypeslib-import"),
    pytest.param("from numpy import ctypeslib", id="np-ctypeslib-from"),
    pytest.param("from numpy.ctypeslib import load_library", id="np-ctypeslib-name"),
    pytest.param("import numpy as np\nc = np.ctypeslib", id="np-ctypeslib-alias"),
    pytest.param("import numpy as np\nnp.zeros(1).ctypes.data", id="ndarray-ctypes"),
    pytest.param("import numpy as np\nt = np.ctypeslib.ndpointer", id="ndpointer"),
    pytest.param("x.as_ctypes(a)", id="as-ctypes"),
    pytest.param("x.CDLL(None)", id="cdll-on-any-receiver"),
    pytest.param("import cffi", id="cffi"),
    pytest.param("import _ctypes", id="underscore-ctypes"),
    pytest.param("x = m.cffi.FFI()", id="cffi-attribute"),
    pytest.param("import scipy\nscipy.LowLevelCallable(p)", id="low-level-callable"),
    # Dynamic import, evaluation and the built-ins.
    pytest.param("import re\nre.enum.bltns.exec('x')", id="builtins-through-re"),
    pytest.param("import enum\nb = enum.bltns", id="builtins-through-enum"),
    pytest.param("import typing\ntyping.types.FunctionType(c, {})", id="typing-types"),
    pytest.param("from typing import types", id="typing-types-from"),
    pytest.param("from typing import re", id="module-through-another"),
    pytest.param("import typing\nr = typing.re", id="module-value-through-another"),
    pytest.param("import typing\ntyping.get_type_hints(f)", id="get-type-hints"),
    pytest.param(
        "import functools\n@functools.singledispatch\ndef f(a):\n    return a\n",
        id="singledispatch",
    ),
    pytest.param("from functools import singledispatch", id="singledispatch-from"),
    pytest.param(
        "from functools import singledispatchmethod", id="singledispatchmethod-from"
    ),
    pytest.param(
        HEAD + "def g(a: df.iloc[0, 0]):\n    return a", id="annotation-from-data"
    ),
    pytest.param("def g(a: 'int'):\n    return a", id="annotation-string"),
    pytest.param("def g(a) -> f(1):\n    return a", id="return-annotation-call"),
    pytest.param("x: g() = 1", id="variable-annotation-call"),
    pytest.param("def g(a: list['x']):\n    return a", id="annotation-string-inside"),
    pytest.param("x.import_module('os')", id="import-module"),
    pytest.param("import json\njson.importlib", id="importlib-attribute"),
    pytest.param("help('os')", id="help"),
    pytest.param("get_ipython().system('id')", id="get-ipython"),
    pytest.param("ip.run_line_magic('sx', 'id')", id="ipython-magic"),
    pytest.param("x.numexpr.evaluate(s)", id="numexpr"),
    pytest.param(
        "import matplotlib\nmatplotlib.use('module:' + '//x')", id="backend-computed"
    ),
    pytest.param("import matplotlib\nmatplotlib.use('module:x')", id="backend-module"),
    pytest.param("from matplotlib import use\nuse(name)", id="backend-bare-call"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.style.use(name)", id="style-name"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.style.use('x.mplstyle')", id="style-file"
    ),
    pytest.param("import matplotlib.pyplot as plt\nu = plt.style.use", id="use-alias"),
    pytest.param(
        "import pandas as pd\npd.set_option('plotting.backend', 'x')",
        id="pandas-plotting-backend",
    ),
    pytest.param(
        "import pandas as pd\npd.set_option('ting.back', 'x')", id="pandas-option-regex"
    ),
    pytest.param("import pandas as pd\npd.set_option(k, 'x')", id="pandas-option-key"),
    pytest.param(
        "import pandas as pd\npd.set_option('display.width', 1, k=2)",
        id="pandas-option-keyword",
    ),
    pytest.param(
        "import pandas as pd\npd.options.plotting.backend = 'x'",
        id="pandas-options-attr",
    ),
    pytest.param("df.plot(backend='x')", id="plot-backend-keyword"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams['backend'] = 'x'",
        id="rc-backend",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams[k] = 'x'", id="rc-computed-key"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams.update(d)", id="rc-update-name"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams.update({k: 1})",
        id="rc-update-computed-key",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams.update({}, x=1)",
        id="rc-update-keyword",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams.setdefault", id="rc-method-value"
    ),
    pytest.param(
        "from matplotlib import rcParams\nrcParams |= {k: v}", id="rc-augassign"
    ),
    pytest.param(
        "from matplotlib import rcParams\nrcParams[k] = v", id="rc-imported-computed"
    ),
    pytest.param("import matplotlib.pyplot as plt\nr = plt.rcParams", id="rc-as-value"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rc('animation', ffmpeg_path='x')",
        id="rc-animation-group",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rc(group)", id="rc-computed-group"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rc('text', usetex=True)", id="rc-usetex"
    ),
    pytest.param("ax.text(0, 0, 's', usetex=True)", id="text-usetex"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rc_context(fname='x.txt')",
        id="rc-context-file",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rc_context(d)", id="rc-context-computed"
    ),
    pytest.param("import matplotlib.pyplot as plt\nplt.rc(*a)", id="rc-unpacked"),
    pytest.param("import matplotlib\nmatplotlib.rc_file('x.txt')", id="rc-file"),
    # Deserialisation that runs code.
    pytest.param("import pandas as pd\npd.read_pickle('x.csv')", id="read-pickle"),
    pytest.param("df.to_pickle('x.csv')", id="to-pickle"),
    pytest.param("import pandas as pd\nf = pd.read_pickle", id="read-pickle-alias"),
    pytest.param("import pandas as pd\nf = pd.read_csv", id="reader-alias"),
    pytest.param(
        "import functools\nimport pandas as pd\nfunctools.partial(pd.read_csv, 'x.csv')",
        id="reader-in-partial",
    ),
    pytest.param(
        "import pandas as pd\nlist(map(pd.read_csv, paths))", id="reader-in-map"
    ),
    pytest.param(
        "import numpy as np\nnp.load('x.csv', allow_pickle=True)", id="np-load-pickle"
    ),
    pytest.param(
        "import numpy as np\nnp.load('x.csv', allow_pickle=flag)",
        id="np-load-pickle-computed",
    ),
    pytest.param(
        "import numpy as np\nnp.load('x.txt', None, True)",
        id="np-load-pickle-positional",
    ),
    pytest.param(
        "import numpy as np\nnp.load('x.txt', None, flag)",
        id="np-load-pickle-positional-computed",
    ),
    pytest.param(
        "import numpy as np\nnp.save('x.txt', a, True)",
        id="np-save-pickle-positional",
    ),
    pytest.param(
        "import numpy as np\nnp.fromregex('/etc/hosts', r'(.+)', dtype=d)",
        id="numpy-regex-reader-of-an-absolute-path",
    ),
    pytest.param(
        "import numpy as np\nnp.memmap(filename=p, mode='r')",
        id="memmap-by-filename-keyword",
    ),
    pytest.param(
        "import warnings\nwarnings.formatwarning('m', UserWarning, p, 1)",
        id="warnings-reads-a-named-file",
    ),
    pytest.param(
        "import seaborn as sns\nsns.load_dataset('tips', data_home=p)",
        id="seaborn-dataset-loader",
    ),
    pytest.param(
        "import pandas as pd\npd.compat.pickle_compat.load(f)", id="pickle-compat"
    ),
    pytest.param("import pickle", id="pickle"),
    pytest.param("x.pickle.loads(b)", id="pickle-attribute"),
    pytest.param("x.joblib.load('m.csv')", id="joblib"),
    pytest.param("import pandas as pd\npd.read_hdf('x.csv')", id="read-hdf"),
    pytest.param("import pandas as pd\npd.read_parquet('x.csv')", id="read-parquet"),
    pytest.param("open('x.pkl', 'wb')", id="write-a-pickle-file"),
    pytest.param("open('evil.py', 'w')", id="write-a-python-file"),
    pytest.param("open('noextension')", id="file-without-a-suffix"),
    pytest.param("open('.csv')", id="file-with-only-a-suffix"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.savefig('x.py')", id="savefig-python-file"
    ),
    pytest.param(
        "import numpy as np\nnp.lib.format.read_array(f, allow_pickle=True)",
        id="np-read-array",
    ),
    # Processes.
    pytest.param("import pandas as pd\npd.io.common.os.system('id')", id="os-system"),
    pytest.param("x.system('id')", id="system-on-any-receiver"),
    pytest.param("x.popen('id')", id="popen"),
    pytest.param("x.Popen(['id'])", id="popen-class"),
    pytest.param("x.spawnv(0, p, a)", id="spawn"),
    pytest.param("x.execv(p, a)", id="exec-family"),
    pytest.param("x.check_output(['id'])", id="check-output"),
    pytest.param("x.getoutput('id')", id="getoutput"),
    pytest.param("df.to_clipboard()", id="to-clipboard"),
    pytest.param("import pandas as pd\npd.read_clipboard()", id="read-clipboard"),
    pytest.param("import platform", id="platform"),
    pytest.param("x.environ['HOME']", id="environ"),
    pytest.param("import matplotlib\nmatplotlib.Path('/etc').read_text()", id="path"),
    # Frames, dunder names and lookups by a name in a string.
    pytest.param(
        "g = (x for x in [])\nb = g.gi_frame.f_globals['__builtins__']",
        id="generator-frame",
    ),
    pytest.param("f.f_back.f_locals", id="frame-back"),
    pytest.param("t.tb_frame", id="traceback-frame"),
    pytest.param("c.co_code", id="code-object"),
    pytest.param("'{0.__class__}'.format(1)", id="format-dunder"),
    pytest.param("import random\n'{0._os}'.format(random)", id="format-private"),
    pytest.param("'{0.f_globals}'.format(f)", id="format-frame"),
    pytest.param("'{0:{1.f_globals}}'.format(1, f)", id="format-nested-spec"),
    pytest.param("d['__builtins__']", id="dunder-string-key"),
    pytest.param(
        "match x:\n    case object(__class__=c):\n        pass", id="match-dunder"
    ),
    pytest.param(
        "match x:\n    case str(f_globals=g):\n        pass", id="match-frame"
    ),
    pytest.param("c = __build_class__", id="dunder-name"),
    pytest.param("p = __file__", id="dunder-file"),
    pytest.param(
        "import pandas as pd\ngetattr(pd, 'read_' + 'pickle')", id="getattr-computed"
    ),
    pytest.param("g = getattr", id="getattr-alias"),
    pytest.param("import pandas as pd\np = pd\np.read_pickle", id="module-alias-value"),
    pytest.param("import pandas as pd\nmods = [pd]", id="module-in-a-list"),
    pytest.param(
        "import numpy as np\nf = lambda m: m.ctypeslib\nf(np)", id="module-as-argument"
    ),
    pytest.param("import numpy as np\nr = np.random", id="namespace-as-value"),
    pytest.param("import numpy as np\nnp.x = 1", id="module-attribute-assignment"),
    pytest.param(
        "import pandas as pd\npd.read_csv = pd.read_csv",
        id="module-function-assignment",
    ),
    pytest.param("import numpy as np\ndel np.x", id="module-attribute-delete"),
    # Functions pandas looks up by a name held in a string.
    pytest.param("df.agg('to_clipboard')", id="agg-method-name"),
    pytest.param("df.apply('eval', expr='x')", id="apply-method-name"),
    pytest.param("name = 'to_' + 'pickle'\ndf.agg(name)", id="agg-computed-name"),
    pytest.param("df.agg(names[0])", id="agg-subscript"),
    pytest.param("df.agg(f'{x}')", id="agg-f-string"),
    pytest.param("df.transform(make())", id="transform-call-result"),
    pytest.param("df.agg(['sum', 'to_clipboard'])", id="agg-list"),
    pytest.param("df.agg({'v': 'to_clipboard'})", id="agg-dict"),
    pytest.param("df.agg(func='to_clipboard')", id="agg-func-keyword"),
    pytest.param("df.groupby('a').agg(t=('v', 'to_clipboard'))", id="named-agg-tuple"),
    pytest.param("df.groupby('a').agg(t=spec)", id="named-agg-name"),
    pytest.param("df.agg(*specs)", id="agg-unpacked"),
    pytest.param(
        "import pandas as pd\npd.NamedAgg(column='v', aggfunc='to_clipboard')",
        id="named-agg-class",
    ),
    pytest.param("df.pivot_table(aggfunc=fn_name)", id="pivot-aggfunc"),
    pytest.param("for f in ['sum']:\n    df.agg(f)", id="agg-loop-variable"),
    pytest.param("def f():\n    pass\nf = 'x'\ndf.agg(f)", id="agg-rebound-function"),
    pytest.param("import pandas as pd\ndf.agg(pd)", id="agg-module"),
    pytest.param("df.agg([[[['sum']]]])", id="agg-nested-too-deep"),
    pytest.param("len = 'to_clipboard'\ndf.agg(len)", id="agg-rebound-builtin"),
    pytest.param("df.agg({'v': x for x in y})", id="agg-comprehension"),
    # Expressions pandas evaluates.
    pytest.param("df.query('@pd.io.common.os.system(1)')", id="query-local-name"),
    pytest.param("df.query(expr)", id="query-computed"),
    pytest.param("df.query('a.to_clipboard()')", id="query-call"),
    pytest.param("df.query('a.b > 1')", id="query-attribute"),
    pytest.param("df.query('a > 1', engine='python')", id="query-engine"),
    pytest.param("q = df.query", id="query-alias"),
    pytest.param("df.eval('a + b')", id="dataframe-eval"),
    pytest.param("import pandas as pd\npd.eval('1 + 1')", id="pandas-eval"),
    # Templates and stylesheets, which run what they hold.
    pytest.param("df.style.env.from_string('{{x}}')", id="styler-env"),
    pytest.param(
        "df.style.from_custom_template('.', 'x.html')", id="styler-custom-template"
    ),
    pytest.param("df.to_xml('x.txt', stylesheet='x.txt')", id="xml-stylesheet"),
    pytest.param("df.to_csv('x.csv', storage_options={})", id="storage-options"),
    # The import list: submodules and names.
    pytest.param("import matplotlib.animation", id="matplotlib-animation"),
    pytest.param("from matplotlib import animation", id="matplotlib-animation-from"),
    pytest.param("from numpy import core", id="numpy-core"),
    pytest.param("import pandas.io", id="pandas-io-import"),
    pytest.param("from pandas import *", id="star-import"),
    pytest.param("import scipy.misc", id="scipy-misc"),
    pytest.param("import numpy as np\nnp.ma.core.inspect", id="chain-through-ma-core"),
    pytest.param("import re\nre.enum.EnumMeta", id="chain-through-re-enum"),
    pytest.param("f(**kw)", id="keyword-unpacking"),
    pytest.param("cfg.rcParams[k] = 1", id="rc-on-any-receiver"),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.rcParams", id="rc-bare-expression"
    ),
    pytest.param("import numpy as np\nd = np.dtypes", id="unlisted-submodule-value"),
    pytest.param(
        "import matplotlib\nt = matplotlib.transforms", id="unlisted-submodule-alias"
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nc = plt.cm.colors",
        id="module-beside-colormaps",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nplt.cm.mpl.rcsetup",
        id="chain-beside-colormaps",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nout = 'chart.png'\nout = target\n"
        "plt.savefig(out)",
        id="file-name-rebound",
    ),
    pytest.param(
        "import matplotlib.pyplot as plt\nfrom matplotlib import rcParams\n"
        "rcParams |= {'font.size': 9}",
        id="rc-augassign-literal",
    ),
    pytest.param(
        "import seaborn as sns\nv = sns.palettes", id="seaborn-submodule-value"
    ),
    pytest.param("import seaborn as sns\nv = sns.cm", id="seaborn-cm-value"),
    pytest.param(
        "import pandas as pd\nwith pd.ExcelWriter('/tmp/x.xlsx') as w:\n"
        "    df.to_excel(w)",
        id="excel-writer-elsewhere",
    ),
    pytest.param(
        "import pandas as pd\nw = pd.ExcelWriter(name)\ndf.to_excel(w)",
        id="excel-writer-computed",
    ),
    pytest.param("df.agg('sum', how='to_clipboard')", id="agg-string-keyword"),
    pytest.param(
        "df.groupby('k')['v'].agg(method='to_clipboard')", id="agg-parameter-as-name"
    ),
    pytest.param("df.agg('sum', axis='to_clipboard')", id="agg-axis-other-value"),
    pytest.param("from numpy import dtypes\nv = dtypes", id="from-import-submodule"),
    pytest.param("from seaborn import cm\nf(cm)", id="from-import-seaborn-cm"),
    pytest.param(
        "from matplotlib import transforms\ntransforms.Affine2D()",
        id="from-import-submodule-navigated",
    ),
    pytest.param(
        "from scipy import stats\nstats.mstats.gmean(x)", id="stats-submodule"
    ),
    pytest.param(
        "from scipy import stats\nd = stats.distributions", id="stats-submodule-value"
    ),
    pytest.param(
        "from json import load\nload = other\nload(p)", id="json-name-rebound"
    ),
    pytest.param(
        "df.groupby('k')['v'].agg(total='to_clipboard')", id="named-agg-string"
    ),
    pytest.param("import pandas as pd\npd.read_csv(target)", id="reader-name"),
    pytest.param("df.to_csv(io.StringIO(t))", id="writer-to-a-filled-buffer"),
]


@pytest.mark.unit
def test_the_prompt_examples_are_found():
    """Non-vacuity: an empty list collects as no cases and the parametrized tests
    would be vacuous, so the derived examples and both hand-written corpora are held
    to a floor."""
    assert len(_prompt_examples()) >= 2
    assert len(ACCEPTED) >= 5
    assert len(REFUSED) >= 20


@pytest.mark.unit
@pytest.mark.parametrize("code", _prompt_examples())
def test_every_prompt_example_is_accepted(code):
    check_sandbox_code(code)


@pytest.mark.unit
@pytest.mark.parametrize("code", ACCEPTED)
def test_accepted(code):
    check_sandbox_code(code)


@pytest.mark.unit
@pytest.mark.parametrize("code", REFUSED)
def test_refused(code):
    with pytest.raises(SandboxCodeNotAllowedError):
        check_sandbox_code(code)


#: Modules whose objects run processes or native code, import or look names up
#: dynamically, deserialise code, or reach files, frames or the network.
DANGEROUS_MODULES = frozenset(
    {
        "os",
        "posix",
        "posixpath",
        "sys",
        "subprocess",
        "ctypes",
        "_ctypes",
        "cffi",
        "pickle",
        "_pickle",
        "marshal",
        "shelve",
        "dill",
        "cloudpickle",
        "joblib",
        "importlib",
        "builtins",
        "socket",
        "_socket",
        "shutil",
        "pty",
        "multiprocessing",
        "signal",
        "runpy",
        "code",
        "codeop",
        "pydoc",
        "inspect",
        "gc",
        "pathlib",
        "tempfile",
        "glob",
        "linecache",
        "logging",
        "operator",
        "string",
        "types",
        "pkgutil",
        "zipimport",
        "urllib",
        "http",
        "requests",
        "urllib3",
        "fsspec",
        "ssl",
        "asyncio",
        "mmap",
        "webbrowser",
        "sqlite3",
        "zipfile",
        "tarfile",
        "platform",
        "sysconfig",
        "site",
        "traceback",
        "IPython",
        "jinja2",
        "numexpr",
        "pdb",
    }
)

#: Of those, the modules whose every function and class counts. For the rest only
#: the objects in _dangerous_objects() do (operator.add and types.SimpleNamespace
#: are harmless; attrgetter and FunctionType are not).
_EVERY_CALLABLE_COUNTS = DANGEROUS_MODULES - {"builtins", "operator", "string", "types"}


def _dangerous_objects() -> set[int]:
    import builtins
    import functools
    import operator
    import string
    import types
    import typing

    objects = [
        builtins.eval,
        builtins.exec,
        builtins.getattr,
        builtins.setattr,
        builtins.delattr,
        builtins.vars,
        builtins.globals,
        builtins.locals,
        builtins.__import__,
        builtins.breakpoint,
        builtins.input,
        operator.attrgetter,
        operator.methodcaller,
        string.Formatter,
        types.FunctionType,
        types.CodeType,
        types.MethodType,
        typing.get_type_hints,
        # register() evaluates the annotations of the function it is given.
        functools.singledispatch,
        functools.singledispatchmethod,
    ]
    return {id(o) for o in objects}


def _harmless_objects() -> set[int]:
    """Classes of a dangerous module that reach nothing: inspect's signature
    descriptions, which matplotlib exposes."""
    import inspect

    return {id(inspect.Parameter), id(inspect.Signature)}


def _top(dotted: str) -> str:
    return dotted.split(".")[0]


def _file_and_pickle_objects() -> tuple[set[int], set[int], set[str]]:
    """Functions that open a path (accepted only when called with a literal file
    name, so a route to one counts in every form but a call), functions and modules
    that unpickle or load native code (a route counts in every form), by identity."""
    import builtins
    import io

    path_functions: list[Any] = [builtins.open, io.open, io.FileIO, io.open_code]
    any_form: list[Any] = []
    modules = {"numpy.ctypeslib", "numpy.lib.format", "pandas.io.pickle"}
    try:
        import numpy as np

        path_functions += [
            np.load,
            np.fromfile,
            np.loadtxt,
            np.genfromtxt,
            np.fromregex,
            np.memmap,
        ]
        any_form += [np.ctypeslib.load_library, np.lib.format.read_array]
    except ImportError:
        pass
    try:
        import pandas as pd
        from pandas.io import common as pandas_io_common

        any_form += [pd.read_pickle, pd.to_pickle, pandas_io_common.get_handle]
        modules.add("pandas.compat.pickle_compat")
    except ImportError:
        pass
    return {id(f) for f in path_functions}, {id(f) for f in any_form}, modules


def _dangerous(value: Any, objects: set[int]) -> bool:
    if isinstance(value, types.ModuleType):
        return _top(value.__name__) in DANGEROUS_MODULES
    if id(value) in _harmless_objects():
        return False
    if id(value) in objects:
        return True
    module = getattr(value, "__module__", None)
    if callable(value) and isinstance(module, str):
        return _top(module) in _EVERY_CALLABLE_COUNTS
    return type(value).__module__ == "os"  # os.environ


def _accepted(code: str) -> bool:
    try:
        check_sandbox_code(code)
    except SandboxCodeNotAllowedError:
        return False
    return True


def _members(module: types.ModuleType) -> list[tuple[str, Any]]:
    """A module's attributes, plus its public submodules whether or not anything has
    imported them yet (numpy and scipy load theirs on first access)."""
    members = dict(vars(module))
    for info in pkgutil.iter_modules(getattr(module, "__path__", None) or []):
        if info.name in members or info.name.startswith("_"):
            continue
        try:
            members[info.name] = importlib.import_module(
                f"{module.__name__}.{info.name}"
            )
        except Exception:  # noqa: BLE001 - a submodule that cannot load is unreachable
            continue
    return sorted(members.items())


def reachable_leaks(start: str, max_depth: int = 6) -> list[str]:
    """Every attribute path from the module ``start`` that the check accepts and
    that reaches something it must not: a process, native, import, lookup,
    deserialisation or file function or module (in any form the rules refuse it in:
    as a value, as the receiver of an attribute, called, or imported from
    ``start``), or any module used as a value. Traversal follows the module
    attributes the check accepts as receivers, which is how far code can go."""
    objects = _dangerous_objects()
    path_functions, any_form, unpickling_modules = _file_and_pickle_objects()
    root = importlib.import_module(start)
    queue: list[tuple[types.ModuleType, list[str]]] = [(root, [])]
    seen = {id(root)}
    leaks = []
    while queue:
        module, chain = queue.pop(0)
        if len(chain) >= max_depth:
            continue
        for name, value in _members(module):
            ref = ".".join(["m", *chain, name])
            prefix = f"import {start} as m\n"
            forms = {
                "value": f"{prefix}v = {ref}",
                "receiver": f"{prefix}v = {ref}.mean",
                "call": f"{prefix}{ref}()",
            }
            if not chain:
                forms["import"] = f"from {start} import {name}"
            accepted = [form for form, code in forms.items() if _accepted(code)]
            is_module = isinstance(value, types.ModuleType)
            if is_module and value.__name__ in unpickling_modules:
                bad = accepted
            elif id(value) in any_form or _dangerous(value, objects):
                bad = [f for f in accepted if not (is_module and f == "call")]
            elif id(value) in path_functions:
                bad = [f for f in accepted if f != "call"]
            elif is_module:
                bad = [f for f in accepted if f == "value"]
            else:
                bad = []
            if bad:
                path = ".".join([start, *chain, name])
                leaks.append(f"{path} ({', '.join(bad)})")
            elif is_module and "receiver" in accepted and id(value) not in seen:
                seen.add(id(value))
                queue.append((value, [*chain, name]))
    return leaks


#: Libraries the ``[test]`` extra installs, so a walk from them must run rather
#: than skip. Only a library outside the extra (none, today) is skipped.
_INSTALLED_FOR_TESTS = {"pandas", "numpy", "scipy", "matplotlib", "seaborn"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "start",
    sorted(
        sandbox_code_checks.IMPORTABLE_MODULES
        | sandbox_code_checks.IMPORTABLE_SUBMODULES
    ),
)
def test_no_route_from_an_importable_module_is_accepted(start):
    """Universe closure over the installed libraries: walk every module attribute
    the code could reach from each importable module, and fail on any route the
    check accepts. The standard library and every library the [test] extra installs
    must be present, so a missing one fails rather than skips."""
    top = start.split(".")[0]
    if top not in _INSTALLED_FOR_TESTS and top not in sys.stdlib_module_names:
        pytest.importorskip(top)
    importlib.import_module(start)

    assert reachable_leaks(start) == []


@pytest.mark.unit
def test_the_walk_reports_a_route_the_check_accepts(monkeypatch):
    """Non-vacuity: with one name taken off the refused list, the walk finds the
    route that name was closing (enum exposes the built-ins module as bltns)."""
    monkeypatch.setattr(
        sandbox_code_checks,
        "REFUSED_MODULE_NAMES",
        sandbox_code_checks.REFUSED_MODULE_NAMES - {"bltns"},
    )

    assert any(leak.startswith("enum.bltns ") for leak in reachable_leaks("enum"))


@pytest.mark.unit
def test_the_walk_reports_a_pickle_reader_the_check_accepts(monkeypatch):
    """Non-vacuity for the file and pickle half: with read_pickle listed as a
    reader, the walk from pandas reports it."""
    monkeypatch.setattr(
        sandbox_code_checks, "READERS", sandbox_code_checks.READERS | {"read_pickle"}
    )
    monkeypatch.setattr(
        sandbox_code_checks,
        "REFUSED_NAME_PARTS",
        tuple(p for p in sandbox_code_checks.REFUSED_NAME_PARTS if p != "pickle"),
    )

    assert any(
        leak.startswith("pandas.read_pickle ") for leak in reachable_leaks("pandas")
    )


def _positional_pickle_flags() -> dict[str, set[int]]:
    """Every function an importable numpy namespace exposes that takes
    ``allow_pickle`` positionally, by name, with the position it takes it at."""
    np = pytest.importorskip("numpy")
    found: dict[str, set[int]] = {}
    namespaces = [np]
    for dotted in sorted(sandbox_code_checks.MODULE_NAMESPACES):
        if dotted.startswith("numpy."):
            value = np
            for part in dotted.split(".")[1:]:
                value = getattr(value, part)
            namespaces.append(value)
    for namespace in namespaces:
        for name, value in sorted(vars(namespace).items()):
            if name.startswith("_") or not callable(value):
                continue
            try:
                parameters = list(inspect.signature(value).parameters.values())
            except (TypeError, ValueError):
                continue
            for index, parameter in enumerate(parameters):
                if parameter.name == "allow_pickle" and parameter.kind in (
                    parameter.POSITIONAL_ONLY,
                    parameter.POSITIONAL_OR_KEYWORD,
                ):
                    found.setdefault(name, set()).add(index)
    return found


@pytest.mark.unit
def test_every_positional_pickle_flag_is_checked():
    """Universe closure: each numpy function that takes allow_pickle positionally
    is in PICKLE_FLAG_POSITIONS at that position, so the flag cannot be set by
    position on any of them; and the derived set is not empty."""
    found = _positional_pickle_flags()
    assert found, "no numpy function takes allow_pickle positionally"
    for name, positions in found.items():
        assert positions == {sandbox_code_checks.PICKLE_FLAG_POSITIONS.get(name)}, name
        # A literal file name first, so only the position list can refuse the call.
        args = ", ".join(["'a.txt'"] + ["None"] * (max(positions) - 1) + ["True"])
        assert not _accepted(f"import numpy as np\nnp.{name}({args})"), name


@pytest.mark.unit
def test_a_positional_pickle_flag_is_accepted_without_the_position_list(monkeypatch):
    """Non-vacuity: without PICKLE_FLAG_POSITIONS the positional flag is accepted,
    so the refusal above is that list's doing."""
    monkeypatch.setattr(sandbox_code_checks, "PICKLE_FLAG_POSITIONS", {})

    assert _accepted("import numpy as np\nnp.load('x.txt', None, True)")


def _submodule_cases() -> list[Any]:
    """Every public submodule of an importable package or listed namespace that is
    not itself listed, as (parent path, leaf name), from the installed libraries."""
    cases = []
    # Runs at collection, before any fixture: keep the recursion limit the imports
    # below would raise (see _keep_the_recursion_limit).
    limit = sys.getrecursionlimit()
    for parent in sorted(
        sandbox_code_checks.IMPORTABLE_MODULES | sandbox_code_checks.MODULE_NAMESPACES
    ):
        try:
            module = importlib.import_module(parent)
        except ImportError:
            continue
        for info in pkgutil.iter_modules(getattr(module, "__path__", None) or []):
            child = f"{parent}.{info.name}"
            if info.name.startswith("_") or child in (
                sandbox_code_checks.MODULE_NAMESPACES
            ):
                continue
            cases.append(pytest.param(parent, info.name, id=child))
    sys.setrecursionlimit(limit)
    return cases


@pytest.mark.unit
@pytest.mark.parametrize("parent, leaf", _submodule_cases())
def test_every_submodule_of_an_importable_package_is_refused_as_a_value(parent, leaf):
    """Universe closure for SUBMODULE_NAMES: a submodule the namespace lists do not
    name may not be reached as a value or navigated, so it cannot be aliased."""
    top, *rest = parent.split(".")
    ref = ".".join(["m", *rest, leaf])
    for code in (f"import {top} as m\nv = {ref}", f"import {top} as m\n{ref}.x()"):
        with pytest.raises(SandboxCodeNotAllowedError):
            check_sandbox_code(code)


@pytest.mark.unit
def test_the_submodule_universe_is_not_empty():
    """Non-vacuity: numpy is installed for the tests and has unlisted
    submodules."""
    assert any(p.values[0] == "numpy" for p in _submodule_cases())


@pytest.mark.unit
@pytest.mark.parametrize(
    "path", sorted(sandbox_code_checks.MODULE_NAMESPACES - {"pandas.offsets"})
)
def test_every_listed_namespace_is_a_module(path):
    """A path listed as a module namespace must really be a module, or the rule that
    a module may not be used as a value would not cover what it stands for.
    pandas.offsets is the one listed module that is reached only as an attribute."""
    top, *rest = path.split(".")
    pytest.importorskip(top)
    value = importlib.import_module(top)
    for part in rest:
        if not hasattr(value, part):
            value = importlib.import_module(f"{value.__name__}.{part}")
        else:
            value = getattr(value, part)
    assert isinstance(value, types.ModuleType)


def _misses(cases: list[tuple[str, str]]) -> list[str]:
    """The cases whose code is accepted, or refused without the expected words."""
    missed = []
    for code, expected in cases:
        try:
            check_sandbox_code(code)
        except SandboxCodeNotAllowedError as e:
            if expected not in str(e):
                missed.append(f"{code!r}: {str(e)[:160]}")
        else:
            missed.append(f"{code!r}: accepted")
    return missed


@pytest.mark.unit
class TestEveryListEntryIsEnforced:
    """Each member of each list, checked on its own with the message it should
    produce, so an entry that stops working fails here even when another rule
    would still refuse the corpus case that mentions it."""

    def test_refused_names(self):
        names = (
            sandbox_code_checks.REFUSED_NAMES | sandbox_code_checks.REFUSED_MODULE_NAMES
        )
        assert _misses([(f"x.{n}", f"attribute {n!r}") for n in sorted(names)]) == []

    def test_refused_name_prefixes_and_parts(self):
        cases = [
            (f"x.{p}probe", "attribute ")
            for p in sandbox_code_checks.REFUSED_NAME_PREFIXES
        ] + [(f"x.a{p}b", "attribute ") for p in sandbox_code_checks.REFUSED_NAME_PARTS]
        assert _misses(cases) == []

    def test_dynamic_names(self):
        cases = [
            (f"v = {n}", f"use of {n!r}")
            for n in sorted(sandbox_code_checks.DYNAMIC_NAMES)
        ]
        assert _misses(cases) == []

    def test_path_functions(self):
        names = sandbox_code_checks.PATH_OPENERS | sandbox_code_checks.PATH_WRITERS
        cases = [
            (f"f = x.{n}", f"{n!r} used other than by calling it")
            for n in sorted(names)
        ] + [(f"x.{n}(p)", f"{n}() of a path other than") for n in sorted(names)]
        assert _misses(cases) == []

    def test_refused_settings(self):
        prefix = "import matplotlib.pyplot as plt\n"
        keys = [entry.rstrip(".") for entry in sandbox_code_checks.REFUSED_SETTINGS]
        keys += [f"{entry}x" for entry in sandbox_code_checks.REFUSED_SETTINGS]
        cases = (
            [(f"{prefix}plt.rcParams[{k!r}] = 1", "loads a module") for k in keys]
            + [
                (f"{prefix}plt.rcParams.update({{{k!r}: 1}})", "loads a module")
                for k in keys
            ]
            + [(f"{prefix}plt.rc({k!r}, x=1)", "loads a module") for k in keys]
            + [
                (f"{prefix}plt.rc_context({{{k!r}: 1}})", "loads a module")
                for k in keys
            ]
        )
        assert _misses(cases) == []
        # Anywhere else such a string is a value like any other.
        check_sandbox_code("v = ['backend', 'animation', 'pgf']")

    def test_refused_keywords(self):
        cases = [
            (f"f({kw}=1)", f"the keyword {kw!r}")
            for kw in sorted(sandbox_code_checks.REFUSED_KEYWORDS)
        ]
        assert _misses(cases) == []

    def test_submodule_names(self):
        cases = [
            (f"import json\nv = json.{n}", "used as a value")
            for n in sorted(sandbox_code_checks.SUBMODULE_NAMES)
        ]
        assert _misses(cases) == []

    def test_the_small_lists_are_pinned(self):
        """These lists are short and each member changes what is refused, so their
        exact contents are written out here: dropping a member fails this test even
        though the cases below, built from the lists, would shrink with it."""
        assert sandbox_code_checks.SETTINGS_MAPPINGS == {
            "rcParams",
            "rcParamsDefault",
            "rcParamsOrig",
        }
        assert sandbox_code_checks.SETTINGS_CALLS == {
            "set_option",
            "option_context",
            "rc",
            "rc_context",
        }
        assert sandbox_code_checks.NAMED_CHOICE_CALLS == {"use", "switch_backend"}
        assert sandbox_code_checks.PATH_KEYWORDS == {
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
        assert sandbox_code_checks.PICKLE_FLAG_POSITIONS == {"load": 2, "save": 2}
        assert sandbox_code_checks.AGGREGATION_CALLS == {
            "agg",
            "aggregate",
            "apply",
            "transform",
        }
        assert sandbox_code_checks.AGGREGATION_PARAMETERS == {
            "axis": {"index", "columns", "rows"},
            "engine": {"cython", "numba", "python"},
            "interpolation": {"linear", "lower", "higher", "midpoint", "nearest"},
            "method": {"average", "min", "max", "first", "dense"},
        }

    def test_settings_mappings_calls_and_choices(self):
        cases = (
            [
                (f"x.{n}[k] = 1", "computed key")
                for n in sorted(sandbox_code_checks.SETTINGS_MAPPINGS)
            ]
            + [
                (f"f = x.{n}", f"{n!r} used other than by calling it")
                for n in sorted(
                    sandbox_code_checks.SETTINGS_CALLS
                    | sandbox_code_checks.NAMED_CHOICE_CALLS
                )
            ]
            + [
                (f"x.{n}(name)", f"{n}()")
                for n in sorted(sandbox_code_checks.NAMED_CHOICE_CALLS)
            ]
        )
        assert _misses(cases) == []

    def test_path_keywords_and_aggregation_calls(self):
        cases = [
            (f"df.to_csv({kw}=p)", "to_csv() of a path other than")
            for kw in sorted(sandbox_code_checks.PATH_KEYWORDS)
        ] + [
            (f"df.{n}('to_clipboard')", f"{n}() with an argument that is neither")
            for n in sorted(sandbox_code_checks.AGGREGATION_CALLS)
        ]
        assert _misses(cases) == []

    def test_every_aggregation_name_and_reader_is_accepted(self):
        for name in sorted(sandbox_code_checks.AGGREGATION_NAMES):
            check_sandbox_code(f"df.agg({name!r})\ndf.agg(t=('v', {name!r}))")
        for name in sorted(sandbox_code_checks.AGGREGATION_BUILTINS):
            check_sandbox_code(f"df.agg({name})")
        for name in sorted(sandbox_code_checks.READERS):
            check_sandbox_code(f"import pandas as pd\npd.{name}('query_results.csv')")
        for suffix in sandbox_code_checks.FILE_SUFFIXES:
            check_sandbox_code(f"open('out{suffix}')")


@pytest.mark.unit
@pytest.mark.parametrize(
    "code, hinted",
    [
        pytest.param("df.code.sum()", True, id="column-named-like-a-module"),
        pytest.param("import numpy as np\nd = np.dtypes", False, id="module-value"),
        pytest.param("x.__class__", False, id="private-attribute"),
        pytest.param(
            "import matplotlib.pyplot as plt\nplt.rcParams.keys", False, id="settings"
        ),
        pytest.param("'{0.system}'.format(x)", False, id="format-field"),
    ],
)
def test_the_column_hint_is_given_only_for_a_refused_attribute_name(code, hinted):
    with pytest.raises(SandboxCodeNotAllowedError) as raised:
        check_sandbox_code(code)
    assert ("df['name']" in str(raised.value)) is hinted


def _tools() -> Any:
    # Typed Any: the type checker reads a Strands tool method's signature with
    # `self` unbound, although the descriptor binds it at run time.
    from idp_common.agents.analytics.tools.code_interpreter_tools import (
        CodeInterpreterTools,
    )

    tools = CodeInterpreterTools(MagicMock(), region="us-east-1")
    tools._invoke_code_interpreter_tool = MagicMock(return_value={"ok": True})
    return tools


@pytest.mark.unit
class TestExecutePython:
    def test_refused_code_is_not_sent_to_the_sandbox(self):
        tools = _tools()

        out = json.loads(tools.execute_python("import socket"))

        assert out["isError"] is True
        assert "socket" in out["error"]
        tools._invoke_code_interpreter_tool.assert_not_called()

    def test_the_description_is_checked_with_the_code(self):
        """The description is prepended as a comment line; a newline in it would
        otherwise start a line of code that was never checked."""
        tools = _tools()

        out = json.loads(
            tools.execute_python("print(1)", description="chart\nimport socket")
        )

        assert out["isError"] is True
        tools._invoke_code_interpreter_tool.assert_not_called()

    def test_accepted_code_is_sent(self):
        tools = _tools()

        tools.execute_python("print(1)")

        call = tools._invoke_code_interpreter_tool.call_args
        assert call.args[0] == "executeCode"
        assert call.args[1]["code"] == guarded_code("print(1)")
        assert call.args[1]["code"].startswith(GUARD_SOURCE)
