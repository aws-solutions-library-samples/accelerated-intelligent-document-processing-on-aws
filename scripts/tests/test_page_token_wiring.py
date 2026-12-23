# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every function that seals page tokens has the key and the grants, and one codec
issues every page token.

``idp_common.page_tokens`` seals API page tokens with KMS under the stack's
customer-managed key, named by ``PAGE_TOKEN_KMS_KEY_ARN``. A function that seals
without the variable, or without ``kms:Encrypt`` and ``kms:Decrypt`` on the key,
fails every paged request with a 500 in a deployed stack and in no unit test, so
the wiring is asserted here against the source templates. The last test is the
guard against the readable cursors the codec replaced coming back.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import deployment_key as dk
import idp_common_carriers
import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
NESTED = REPO_ROOT / "nested/api-resolvers/template.yaml"
MAIN = REPO_ROOT / "template.yaml"
KEY_ENV = "PAGE_TOKEN_KMS_KEY_ARN"
NESTED_KEY_PARAMETER = "CustomerManagedEncryptionKeyArn"

#: The functions that seal or open page tokens, and the template defining each.
PAGE_TOKEN_FUNCTIONS = {
    "ReviewQueuesResolverFunction": NESTED,
    "BulkReviewResolverFunction": NESTED,
    "ListDocumentsGSIResolverFunction": NESTED,
    "ListDocumentsByDateRangeResolverFunction": NESTED,
    # listAgentJobs is served by the dispatcher itself (ddb_direct.py).
    "HttpApiDispatcherFunction": NESTED,
    "ListAgentChatSessionsFunction": NESTED,
    "TestSetResolverFunction": NESTED,
    "FinetuningJobsResolverFunction": MAIN,
    # Attribute lookups (#1851) seal their page tokens too.
    "DocumentVersionsResolverFunction": NESTED,
}


def _load(path: Path) -> dict:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    return load_cfn_template(str(path))


@pytest.fixture(scope="module")
def templates() -> dict[Path, dict]:
    return {NESTED: _load(NESTED), MAIN: _load(MAIN)}


def _names_the_key(node: Any, template_path: Path) -> bool:
    if template_path == NESTED:
        return node in ({"!Ref": NESTED_KEY_PARAMETER}, {"Ref": NESTED_KEY_PARAMETER})
    return dk.is_deployment_key_arn(node)


def _statements(properties: dict) -> list[dict]:
    out = []
    for policy in properties.get("Policies") or []:
        if isinstance(policy, dict):
            out.extend(s for s in policy.get("Statement") or [] if isinstance(s, dict))
    return out


def _actions(statement: dict) -> set[str]:
    action = statement.get("Action") or []
    return {action} if isinstance(action, str) else set(action)


def _resources(statement: dict) -> list[Any]:
    resource = statement.get("Resource")
    return resource if isinstance(resource, list) else [resource]


def _functions(template: dict) -> dict[str, dict]:
    return {
        name: body.get("Properties") or {}
        for name, body in (template.get("Resources") or {}).items()
        if isinstance(body, dict) and body.get("Type") == "AWS::Serverless::Function"
    }


@pytest.mark.parametrize("name", sorted(PAGE_TOKEN_FUNCTIONS))
def test_every_function_that_seals_page_tokens_has_the_key_and_the_grants(
    templates, name
):
    path = PAGE_TOKEN_FUNCTIONS[name]
    properties = _functions(templates[path])[name]
    variables = (properties.get("Environment") or {}).get("Variables") or {}
    assert KEY_ENV in variables, f"{name} seals page tokens but has no {KEY_ENV}"
    assert _names_the_key(variables[KEY_ENV], path), (
        f"{name}'s {KEY_ENV} does not name the stack's key: {variables[KEY_ENV]!r}"
    )
    granted: set[str] = set()
    for statement in _statements(properties):
        if statement.get("Effect") != "Allow":
            continue
        if any(_names_the_key(r, path) for r in _resources(statement)):
            granted |= _actions(statement)
    for action in ("kms:Encrypt", "kms:Decrypt"):
        assert action in granted, f"{name} lacks {action} on the stack's key"


def _code_dir(
    template_path: Path, properties: dict, body: dict | None = None
) -> Path | None:
    if body is not None and properties.get("PackageType") == "Image":
        # A container image names its code in Metadata.IdpImage.source.
        path = idp_common_carriers.function_code_dir(
            template_path.relative_to(REPO_ROOT).as_posix(), body
        )
        return path if path is not None and path.is_dir() else None
    code_uri = properties.get("CodeUri")
    if not isinstance(code_uri, str):
        return None
    base = template_path.parent if template_path == NESTED else REPO_ROOT
    path = (base / code_uri).resolve()
    return path if path.is_dir() else None


#: The library calls that seal or open a page token on the caller's behalf. A
#: function reaches the codec through the layer when its code calls one of
#: these, without ever naming `page_tokens` (the review and bulk resolvers do).
SEALING_CALLS = frozenset(
    {
        "list_queue_items",
        "list_my_work",
        "list_queues",
        "get_job",
        "list_jobs",
        "encode_cursor",
        "decode_cursor",
    }
)


def _imports_the_codec(code_dir: Path) -> bool:
    for source in code_dir.rglob("*.py"):
        if source.name.startswith("test_") or source.name == "page_tokens.py":
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", "")
                )
                if name in SEALING_CALLS:
                    return True
            if isinstance(node, ast.Import):
                if any(a.name.split(".")[-1] == "page_tokens" for a in node.names):
                    return True
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.endswith("page_tokens"):
                    return True
                if any(a.name == "page_tokens" for a in node.names):
                    return True
    return False


def test_no_other_function_imports_the_codec(templates):
    importers = set()
    scanned = 0
    for path, template in templates.items():
        resources = template.get("Resources") or {}
        for name, properties in _functions(template).items():
            code_dir = _code_dir(path, properties, resources[name])
            if code_dir is None:
                continue
            scanned += 1
            if _imports_the_codec(code_dir):
                importers.add(name)
    assert scanned > len(PAGE_TOKEN_FUNCTIONS), "the scan read no function code"
    assert importers, "no function imports page_tokens; the scan reads nothing"
    # Both routes are seen: a direct import (the document-list resolvers) and a
    # sealing library call through the layer (the review and bulk resolvers).
    assert {
        "ListDocumentsGSIResolverFunction",
        "ReviewQueuesResolverFunction",
        "HttpApiDispatcherFunction",
        "ListAgentChatSessionsFunction",
        "TestSetResolverFunction",
    } <= importers
    assert importers <= set(PAGE_TOKEN_FUNCTIONS), (
        "these functions import page_tokens but are not wired with the key and "
        f"grants; add them to PAGE_TOKEN_FUNCTIONS: {sorted(importers - set(PAGE_TOKEN_FUNCTIONS))}"
    )


#: Text that only a readable page cursor (the format the codec replaced) produces.
_READABLE_CURSOR_MARKERS = {
    "lib/idp_common_pkg/idp_common/review_queues/keys.py": (
        "def encode_single_cursor",
        "def encode_multi_cursor",
    ),
    "lib/idp_common_pkg/idp_common/review_queues/bulk_jobs.py": (
        "def encode_token",
        "def decode_token",
    ),
    "nested/api-resolvers/src/lambda/list_documents_gsi_resolver/index.py": (
        "json.loads(next_token",
        "json.dumps(last_key",
    ),
    "nested/api-resolvers/src/lambda/list_documents_range_resolver/index.py": (
        "_serialize_next_token",
        "json.loads(token)",
    ),
    "nested/api-resolvers/src/lambda/finetuning_jobs_resolver/index.py": (
        "json.loads(next_token",
        'ExclusiveStartKey"] = json.loads',
    ),
    # The encoded tokens (idp_common.api_arguments) these three issued before
    # their tokens were sealed.
    "nested/api-resolvers/src/lambda/http_api_dispatcher/ddb_direct.py": (
        "decode_page_token(",
    ),
    "nested/api-resolvers/src/lambda/list_agent_chat_sessions_resolver/index.py": (
        "def _encode_page_token",
        "def _decode_page_token",
        "urlsafe_b64",
    ),
    "nested/api-resolvers/src/lambda/test_set_resolver/index.py": (
        "encode_opaque_token",
        "decode_opaque_token",
    ),
}


@pytest.mark.parametrize("relative", sorted(_READABLE_CURSOR_MARKERS))
def test_one_codec_issues_every_page_token(relative):
    text = (REPO_ROOT / relative).read_text(encoding="utf-8")
    assert "page_tokens" in text or "keys.encode_cursor" in text, (
        f"{relative} no longer uses the sealed codec"
    )
    found = [m for m in _READABLE_CURSOR_MARKERS[relative] if m in text]
    assert not found, (
        f"{relative} builds or reads a readable page cursor again ({found}); "
        "seal it with idp_common.page_tokens (or review_queues.keys.encode_cursor)"
    )
