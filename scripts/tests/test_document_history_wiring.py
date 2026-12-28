# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda that records document history is wired to write it.

The document history (``idp_common.document_history``) lives in the tracking
table, beside the run records: ``PK=doc#<key>``, ``SK=hist#...``. A writer builds
its store from ``DOCUMENT_HISTORY_TABLE`` and does nothing when the variable is
unset, so a function that lost the variable would record nothing and fail no test.
Queue writers go further: their history entry is a ``Put`` in the **same**
``TransactWriteItems`` as the queue's own history item, so a function that lost its
tracking-table ``dynamodb:PutItem`` would fail every review action it performs
(plan IDP-0015, D3). Neither defect is visible in the code, only in the template.

This gate holds both halves for every function in ``WIRING``:

* a ``history`` function has ``DOCUMENT_HISTORY_TABLE`` set to the tracking table,
  and an **unconditional** policy statement granting ``dynamodb:PutItem`` on the
  tracking table's ARN, with SAM policy templates (``DynamoDBCrudPolicy``) expanded
  from ``samtranslator``'s own ``policy_templates.json``;
* the ``history_reader`` (``listDocumentHistory``) has the tracking table, the HITL
  table for the legacy phase (GetItem and Query) and the page-token key.

A DynamoDB policy cannot restrict a sort-key prefix, so the ``PutItem`` is
table-wide; the templates say so beside each grant.

``test_every_store_building_function_is_inventoried`` closes the universe: a
function whose source builds a review-queue store or a document history store must
appear in ``WIRING``, so a new writer cannot be added without a decision here.
"""

from __future__ import annotations

import fnmatch
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set

import idp_common_carriers
import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

API_RESOLVERS = "nested/api-resolvers/template.yaml"
MAIN = "template.yaml"
PATTERN = "patterns/unified/template.yaml"

#: The name each template knows the tracking table by: a parameter in the two
#: nested stacks, a resource in the parent.
TRACKING_SYMBOL = {
    API_RESOLVERS: "TrackingTableName",
    MAIN: "TrackingTable",
    PATTERN: "TrackingTable",
}
HITL_SYMBOL = {
    API_RESOLVERS: "HITLTableName",
    MAIN: "HITLTable",
    PATTERN: "HITLTableName",
}

HISTORY_ENV = "DOCUMENT_HISTORY_TABLE"
PAGE_TOKEN_KEY_ENV = "PAGE_TOKEN_KMS_KEY_ARN"  # idp_common.page_tokens.KEY_ARN_ENV


class Wiring(NamedTuple):
    template: str
    kind: str  # "history" | "history_reader" | "queue_store_read_only"
    why: str


WIRING: Dict[str, Wiring] = {
    # nested/api-resolvers
    "ReviewQueuesResolverFunction": Wiring(
        API_RESOLVERS, "history", "every queue action records its entry"
    ),
    "BulkReviewResolverFunction": Wiring(
        API_RESOLVERS, "history", "bulk skip and Send to review record entries"
    ),
    "BulkReviewWorkerFunction": Wiring(
        API_RESOLVERS, "history", "runs the bulk skips, which record entries"
    ),
    "ProcessChangesResolverFunction": Wiring(
        API_RESOLVERS,
        "history",
        "processChanges, updateDocumentSections and saveDocumentSectionEdits",
    ),
    "ReprocessDocumentResolverFunction": Wiring(
        API_RESOLVERS, "history", "reprocessed and superseded entries"
    ),
    "AbortWorkflowResolverFunction": Wiring(
        API_RESOLVERS, "history", "withdraws the review item, a queue event"
    ),
    "DocumentVersionsResolverFunction": Wiring(
        API_RESOLVERS, "history_reader", "listDocumentHistory"
    ),
    "ConfigurationResolverFunction": Wiring(
        API_RESOLVERS,
        "queue_store_read_only",
        "reads the queue definitions only; writes no queue or history item",
    ),
    "DeleteDocumentResolverFunction": Wiring(
        API_RESOLVERS,
        "queue_store_read_only",
        "purges a deleted document's review items and history; records nothing",
    ),
    # template.yaml
    "ReviewQueueSweeperFunction": Wiring(
        MAIN, "history", "lease expiry and finalize records entries"
    ),
    "WorkflowTracker": Wiring(MAIN, "history", "run_finished and queue activation"),
    "QueueSender": Wiring(MAIN, "history", "uploaded, reuploaded and carry-forward"),
    "CompleteSectionReviewFunction": Wiring(
        MAIN, "history", "section_reviewed, field_edited and skip_all"
    ),
    "PostProcessingDecompressor": Wiring(
        MAIN,
        "queue_store_read_only",
        "reads the questionnaire results a run references; writes no queue or history item",
    ),
    # patterns/unified
    "RoutingFunction": Wiring(PATTERN, "history", "routed and rerouted entries"),
    "ApplyReviewChangesFunction": Wiring(
        PATTERN, "history", "completed review and field edits at finalize"
    ),
    "ProcessResultsFunction": Wiring(
        PATTERN, "history", "places a document in a review queue"
    ),
    "BDAProcessResultsFunction": Wiring(
        PATTERN, "history", "places a document in a review queue"
    ),
}

#: Source text that means a function builds a store that may write history.
STORE_MARKERS = (
    "create_review_store",
    "create_review_queue_service",
    "ReviewStore(",
    "history_store_from_env",
    "DocumentHistoryStore(",
    "legacy_skip",
)


# --------------------------------------------------------------------------- yaml


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag_to_python(loader, tag_suffix, node):
    name = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag_to_python)


@lru_cache(maxsize=None)
def _resources(template: str) -> Dict[str, Any]:
    doc = yaml.load((REPO_ROOT / template).read_text(), Loader=_CfnLoader) or {}
    return doc.get("Resources") or {}


def _properties(logical_id: str) -> Dict[str, Any]:
    wiring = WIRING[logical_id]
    resource = _resources(wiring.template).get(logical_id)
    assert resource, f"{logical_id} is not declared in {wiring.template}"
    return resource.get("Properties") or {}


def _env(logical_id: str) -> Dict[str, Any]:
    return ((_properties(logical_id).get("Environment") or {}).get("Variables")) or {}


def _as_list(value) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# --------------------------------------------------------------- SAM expansion


@lru_cache(maxsize=None)
def _sam_policy_templates() -> Dict[str, Any]:
    import samtranslator

    data_file = (
        Path(samtranslator.__file__).parent
        / "policy_templates_data"
        / "policy_templates.json"
    )
    return json.loads(data_file.read_text())["Templates"]


def _sam_template_grants_put_on_table(name: str) -> bool:
    """Whether SAM's ``name`` template grants PutItem on the table it names."""
    templates = _sam_policy_templates()
    assert name in templates, f"{name} is not a SAM policy template"
    for statement in templates[name]["Definition"]["Statement"]:
        if statement.get("Effect", "Allow") != "Allow":
            continue
        if not _actions_include(statement.get("Action"), "dynamodb:PutItem"):
            continue
        for resource in _as_list(statement.get("Resource")):
            text = json.dumps(resource)
            if "table/${tableName}" in text and "/index" not in text:
                return True
    return False


# ------------------------------------------------------------------- matching


def _actions_include(actions, wanted: str) -> bool:
    return any(
        isinstance(a, str) and fnmatch.fnmatchcase(wanted.lower(), a.lower())
        for a in _as_list(actions)
    )


def _is_table_arn(resource, symbol: str) -> bool:
    """``resource`` is exactly the named table's ARN (not an index)."""
    if isinstance(resource, dict):
        if "Fn::GetAtt" in resource:
            att = resource["Fn::GetAtt"]
            att = ".".join(att) if isinstance(att, list) else att
            return att == f"{symbol}.Arn"
        if "Fn::Sub" in resource:
            sub = resource["Fn::Sub"]
            text = sub[0] if isinstance(sub, list) else sub
            return isinstance(text, str) and (
                text.endswith(f":table/${{{symbol}}}") or text == f"${{{symbol}.Arn}}"
            )
    return False


def _statements(policy) -> List[dict]:
    if isinstance(policy, dict) and "Statement" in policy:
        return [s for s in _as_list(policy["Statement"]) if isinstance(s, dict)]
    return []


def _unconditional_put_on_table(policies: Iterable[Any], symbol: str) -> bool:
    for policy in policies:
        if not isinstance(policy, dict):
            continue  # a managed policy name: no DynamoDB grant of ours
        if "Fn::If" in policy:
            # A conditional grant may be absent on a deployment; a queue write
            # with no PutItem fails, so it does not count.
            continue
        for name in ("DynamoDBCrudPolicy", "DynamoDBWritePolicy"):
            if name in policy:
                table = (policy[name] or {}).get("TableName")
                if table == {"Ref": symbol} and _sam_template_grants_put_on_table(name):
                    return True
        for statement in _statements(policy):
            if statement.get("Effect") != "Allow":
                continue
            if not _actions_include(statement.get("Action"), "dynamodb:PutItem"):
                continue
            if any(
                _is_table_arn(r, symbol) for r in _as_list(statement.get("Resource"))
            ):
                return True
    return False


def _granted_on_table(policies: Iterable[Any], symbol: str, action: str) -> bool:
    """``action`` on ``symbol``'s table, counting either branch of an ``Fn::If``."""
    for policy in policies:
        if not isinstance(policy, dict):
            continue
        if "Fn::If" in policy:
            branches = policy["Fn::If"][1:]
            if _granted_on_table(branches, symbol, action):
                return True
            continue
        for statement in _statements(policy):
            if statement.get("Effect") != "Allow":
                continue
            if _actions_include(statement.get("Action"), action) and any(
                _is_table_arn(r, symbol) for r in _as_list(statement.get("Resource"))
            ):
                return True
    return False


def _kms_actions_on(policies: Iterable[Any], key_value) -> Set[str]:
    actions: Set[str] = set()
    for policy in policies:
        for statement in _statements(policy) if isinstance(policy, dict) else []:
            if statement.get("Effect") == "Allow" and key_value in _as_list(
                statement.get("Resource")
            ):
                actions.update(
                    a for a in _as_list(statement.get("Action")) if isinstance(a, str)
                )
    return actions


def _ids(kind: str) -> List[str]:
    return sorted(lid for lid, w in WIRING.items() if w.kind == kind)


# ---------------------------------------------------------------------- tests


@pytest.mark.parametrize("logical_id", _ids("history"))
def test_every_writer_has_history_env(logical_id):
    template = WIRING[logical_id].template
    value = _env(logical_id).get(HISTORY_ENV)
    assert value == {"Ref": TRACKING_SYMBOL[template]}, (
        f"{logical_id} ({template}) records document history, so it needs "
        f"{HISTORY_ENV}: !Ref {TRACKING_SYMBOL[template]}; it has {value!r}. Without "
        "it history_store_from_env()/create_review_store() record nothing."
    )


@pytest.mark.parametrize("logical_id", _ids("history"))
def test_every_writer_may_put_on_tracking(logical_id):
    template = WIRING[logical_id].template
    policies = _as_list(_properties(logical_id).get("Policies"))
    assert _unconditional_put_on_table(policies, TRACKING_SYMBOL[template]), (
        f"{logical_id} ({template}) has no unconditional dynamodb:PutItem on the "
        "tracking table. The document history entry is a Put (in the queue's "
        "transaction for queue events), so every such write would be refused."
    )


def test_history_reader_is_wired():
    logical_id = "DocumentVersionsResolverFunction"
    template = WIRING[logical_id].template
    env = _env(logical_id)
    policies = _as_list(_properties(logical_id).get("Policies"))
    assert env.get("TRACKING_TABLE") == {"Ref": TRACKING_SYMBOL[template]}
    assert env.get("HITL_TABLE_NAME") == {"Ref": HITL_SYMBOL[template]}, (
        "listDocumentHistory's legacy phase reads the queue's history items"
    )
    for action in ("dynamodb:GetItem", "dynamodb:Query"):
        assert _granted_on_table(policies, HITL_SYMBOL[template], action), (
            f"{logical_id} lacks {action} on the HITL table"
        )
        assert _granted_on_table(policies, TRACKING_SYMBOL[template], action) or any(
            isinstance(p, dict)
            and (p.get("DynamoDBCrudPolicy") or p.get("DynamoDBReadPolicy") or {}).get(
                "TableName"
            )
            == {"Ref": TRACKING_SYMBOL[template]}
            for p in policies
        ), f"{logical_id} lacks {action} on the tracking table"
    key = env.get(PAGE_TOKEN_KEY_ENV)
    assert key, f"{logical_id} seals page tokens and needs {PAGE_TOKEN_KEY_ENV}"
    granted = _kms_actions_on(policies, key)
    for action in ("kms:Encrypt", "kms:Decrypt"):
        assert action in granted, f"{logical_id} lacks {action} on the page-token key"


def test_inventory_names_real_functions():
    for logical_id, wiring in WIRING.items():
        resource = _resources(wiring.template).get(logical_id)
        assert resource and resource.get("Type") == "AWS::Serverless::Function", (
            f"{logical_id} is not a function in {wiring.template}"
        )
        assert wiring.why.strip(), f"{logical_id} needs a reason"


def _source_dir(template: str, resource: Dict[str, Any]) -> Optional[Path]:
    properties = resource.get("Properties") or {}
    base = (REPO_ROOT / template).parent
    # CodeUri, or a digest-form image's Metadata.IdpImage.source.
    found = idp_common_carriers.function_code_dir(template, resource)
    if found is not None:
        return found
    image = properties.get("ImageUri")
    if isinstance(image, dict) and "Fn::Sub" in image:
        text = image["Fn::Sub"]
        text = text[0] if isinstance(text, list) else text
        tag = text.rsplit(":", 1)[-1].replace("-${ImageVersion}", "")
        candidate = base / "src" / tag.replace("-", "_")
        if candidate.is_dir():
            return candidate.resolve()
    return None


def _builds_a_store(directory: Path) -> bool:
    for path in directory.rglob("*.py"):
        parts = set(path.relative_to(directory).parts)
        if "tests" in parts or path.name.startswith("test_") or ".aws-sam" in parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(marker in text for marker in STORE_MARKERS):
            return True
    return False


def test_every_store_building_function_is_inventoried():
    missing = []
    for template in (API_RESOLVERS, MAIN, PATTERN):
        for logical_id, resource in _resources(template).items():
            if resource.get("Type") != "AWS::Serverless::Function":
                continue
            directory = _source_dir(template, resource)
            if directory is None or not directory.is_dir():
                continue
            if _builds_a_store(directory) and logical_id not in WIRING:
                missing.append(f"{template}:{logical_id} ({directory.name})")
    assert not missing, (
        "These functions build a review-queue or document history store but are "
        "not in WIRING; add each with its kind (history writers need "
        f"{HISTORY_ENV} and tracking-table dynamodb:PutItem): {missing}"
    )
