# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
The vendored page_tokens copies must never drift from the canonical module.

The two document-list resolvers and the chat-session list seal their page
tokens but carry no idp_common layer, so they vendor idp_common/page_tokens.py
verbatim, as the document-list resolvers do config_scope.py. A codec that
differs between listings would seal or refuse tokens differently from the rest
of the API. This test is the guard.
"""

import importlib.util
from pathlib import Path

import boto3
import pytest
from moto import mock_aws


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "lib" / "idp_common_pkg").is_dir():
            return parent
    raise RuntimeError("repo root not found")


REPO_ROOT = _repo_root()
CANONICAL = REPO_ROOT / "lib/idp_common_pkg/idp_common/page_tokens.py"
VENDORED = [
    REPO_ROOT
    / "nested/api-resolvers/src/lambda/list_documents_gsi_resolver/page_tokens.py",
    REPO_ROOT
    / "nested/api-resolvers/src/lambda/list_documents_range_resolver/page_tokens.py",
    REPO_ROOT
    / "nested/api-resolvers/src/lambda/list_agent_chat_sessions_resolver/page_tokens.py",
]


@pytest.mark.unit
def test_canonical_module_exists():
    assert CANONICAL.exists(), f"canonical page-token module missing: {CANONICAL}"


@pytest.mark.unit
@pytest.mark.parametrize(
    "vendored", VENDORED, ids=lambda p: p.parent.name.split("_")[2]
)
def test_vendored_copy_matches_canonical(vendored):
    assert vendored.exists(), f"missing vendored copy: {vendored}"
    assert vendored.read_bytes() == CANONICAL.read_bytes(), (
        f"{vendored} has drifted from {CANONICAL}. Re-sync with:\n"
        f"  cp lib/idp_common_pkg/idp_common/page_tokens.py "
        f"{vendored.relative_to(REPO_ROOT)}"
    )


@pytest.mark.unit
def test_the_vendored_copy_seals_and_opens(monkeypatch):
    """Smoke-test the copy that actually ships in this function's bundle."""
    spec = importlib.util.spec_from_file_location("vendored_page_tokens", VENDORED[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        arn = boto3.client("kms", region_name="us-east-1").create_key()["KeyMetadata"][
            "Arn"
        ]
        module.clear_client_cache()
        token = module.seal(
            {"k": {"PK": "doc#a", "SK": "none"}},
            operation="listDocuments",
            principal="sub:s-1",
            key_arn=arn,
        )
        assert "doc#a" not in token
        assert module.unseal(
            token, operation="listDocuments", principal="sub:s-1", key_arn=arn
        ) == {"k": {"PK": "doc#a", "SK": "none"}}
        with pytest.raises(module.PageTokenRefused):
            module.unseal(
                token, operation="listDocuments", principal="sub:s-2", key_arn=arn
            )
        module.clear_client_cache()
