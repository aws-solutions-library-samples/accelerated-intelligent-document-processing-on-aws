# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The vendored ``stored_pages`` copies match ``idp_common.stored_pages``, and the
resolver that ships one returns a long document's pages (#2439).

``listDocumentsByDateRange`` carries no idp_common layer and returns each
document's tracking record whole, so it vendors the module to expand a page list
stored compressed. A copy that drifted would read the list differently from the
rest of the API.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common.stored_pages import (
    PAGES_ATTRIBUTE,
    PAGES_COMPRESSED_ATTRIBUTE,
    compress_pages,
)

REPO_ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "lib" / "idp_common_pkg").is_dir()
)
CANONICAL = REPO_ROOT / "lib/idp_common_pkg/idp_common/stored_pages.py"
_LAMBDA = REPO_ROOT / "nested/api-resolvers/src/lambda"
# The resolvers that carry no idp_common layer and so vendor the module.
VENDORED = [_LAMBDA / "list_documents_range_resolver/stored_pages.py"]

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("vendored", VENDORED, ids=lambda p: p.parent.name)
def test_vendored_copy_matches_canonical(vendored):
    assert vendored.read_text() == CANONICAL.read_text(), (
        f"{vendored} has drifted from {CANONICAL}. Re-sync with:\n"
        f"  cp {CANONICAL.relative_to(REPO_ROOT)} {vendored.relative_to(REPO_ROOT)}"
    )


def test_every_resolver_that_imports_the_module_without_the_layer_has_a_copy():
    """A resolver importing the bare module name must ship the vendored copy."""
    importers = sorted(
        path.parent
        for path in _LAMBDA.glob("*/*.py")
        if any(
            line.split("#")[0]
            .strip()
            .startswith(("import stored_pages", "from stored_pages "))
            for line in path.read_text().splitlines()
        )
    )
    assert importers, "no resolver imports the vendored module"
    assert set(importers) == {path.parent for path in VENDORED}


def test_the_vendored_copy_reads_with_no_idp_common(tmp_path):
    """The resolver has no idp_common layer: reading a stored list must not need it."""
    script = tmp_path / "probe.py"
    script.write_text(
        "import importlib.abc, importlib.util, sys\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] == 'idp_common':\n"
        "            raise ImportError('blocked: ' + name)\n"
        "sys.meta_path.insert(0, Block())\n"
        "spec = importlib.util.spec_from_file_location('stored_pages', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "item = {'PagesCompressed': mod.compress_pages([{'Id': 1, 'Class': 'W2'}])}\n"
        "pages = mod.expand_stored_pages(item)['Pages']\n"
        "assert [p['Class'] for p in pages] == ['W2'], pages\n"
        "print('READ-OK')\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", str(script), str(VENDORED[0])],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "READ-OK" in result.stdout


def _load_range_resolver(monkeypatch):
    path = _LAMBDA / "list_documents_range_resolver/index.py"
    monkeypatch.syspath_prepend(str(path.parent))
    for name in ("stored_pages", "page_tokens", "testrun_documents"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location("list_range_2439", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "list_range_2439", module)
    spec.loader.exec_module(module)
    return module


def test_the_range_listing_returns_a_long_documents_pages(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    pages = [
        {
            "Id": i,
            "Class": "Paystub",
            "ClassReason": f"reason {i}",
            "TextUri": "s3://o/t",
        }
        for i in range(1, 6)
    ]
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="tracking",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table.put_item(
            Item={
                "PK": "doc#long.pdf",
                "SK": "none",
                "ObjectKey": "long.pdf",
                PAGES_COMPRESSED_ATTRIBUTE: compress_pages(pages),
            }
        )
        table.put_item(
            Item={
                "PK": "doc#short.pdf",
                "SK": "none",
                "ObjectKey": "short.pdf",
                PAGES_ATTRIBUTE: pages,
            }
        )
        resolver = _load_range_resolver(monkeypatch)
        documents = resolver._batch_get_documents("tracking", ["long.pdf", "short.pdf"])

    for key in ("long.pdf", "short.pdf"):
        document = documents[key]
        assert PAGES_COMPRESSED_ATTRIBUTE not in document
        assert [int(p["Id"]) for p in document[PAGES_ATTRIBUTE]] == [1, 2, 3, 4, 5]
        assert [p["ClassReason"] for p in document[PAGES_ATTRIBUTE]] == [
            f"reason {i}" for i in range(1, 6)
        ]
