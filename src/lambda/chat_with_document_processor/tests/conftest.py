# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test configuration for chat_with_document_processor.

Sets fake AWS credentials + mocks ``idp_common`` imports that would otherwise
require the Lambda layer. Tests install an emission sink via ``set_sink`` and
patch the Bedrock surface instead of relying on those packages being installed
locally.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# Required env vars read at module import / handler entry.
os.environ.setdefault("TRACKING_TABLE_NAME", "tracking-table")
os.environ.setdefault("CONFIGURATION_TABLE_NAME", "config-table")
os.environ.setdefault("OUTPUT_BUCKET", "output-bucket")
# Must be non-empty: an unset UsersTable DENIES the turn (fail-closed scope
# lookup), so leaving it blank would make every test a scope denial. Tests that
# exercise the unset case override it explicitly.
os.environ.setdefault("USERS_TABLE_NAME", "users-table")

# Stub `idp_common.*` symbols that the processor imports. The real package is
# delivered via a Lambda layer at deploy time; for unit tests we only need to
# mock the symbols the module references at import time.
sys.modules.setdefault("idp_common", MagicMock())
_cfg_mod = MagicMock()
_cfg_mod.get_config = MagicMock(return_value={})
sys.modules["idp_common.config"] = _cfg_mod

# config_scope is loaded for REAL rather than stubbed: it is the security boundary
# the RBAC test below exercises, and a MagicMock would make that test pass
# regardless of what the matcher does. The module is dependency-free (stdlib
# only), so loading it from the repo costs nothing.
_scope_spec = importlib.util.spec_from_file_location(
    "idp_common.config_scope",
    Path(__file__).resolve().parents[4] / "lib/idp_common_pkg/idp_common/config_scope.py",
)
_scope_mod = importlib.util.module_from_spec(_scope_spec)
_scope_spec.loader.exec_module(_scope_mod)
sys.modules["idp_common.config_scope"] = _scope_mod

# stored_pages is loaded for REAL as well: the processor reads every page through
# its expand_stored_pages (#2439), and a MagicMock in its place would hand the
# chat a mock instead of the document record. Reading needs the standard library
# only.
_pages_spec = importlib.util.spec_from_file_location(
    "idp_common.stored_pages",
    Path(__file__).resolve().parents[4] / "lib/idp_common_pkg/idp_common/stored_pages.py",
)
_pages_mod = importlib.util.module_from_spec(_pages_spec)
_pages_spec.loader.exec_module(_pages_mod)
sys.modules["idp_common.stored_pages"] = _pages_mod

# chat_models is loaded for REAL too: it decides which model a turn may run on,
# and a stub would pass the model-choice tests whatever the rule did. Its one
# idp_common import, retired_models, is stdlib-only and loaded the same way. Only
# the schema read (load_offered_chat_models) touches DynamoDB, and the tests that
# reach it patch it on the processor module.
_lib = Path(__file__).resolve().parents[4] / "lib/idp_common_pkg/idp_common"
for _name, _path in (
    ("idp_common.config.retired_models", _lib / "config/retired_models.py"),
    ("idp_common.chat_models", _lib / "chat_models.py"),
):
    _spec = importlib.util.spec_from_file_location(_name, _path)
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_name] = _mod
    _spec.loader.exec_module(_mod)

# log_sanitizer is loaded for REAL for the same two reasons: it is stdlib-only, and
# a MagicMock would not survive the handler's `json.dumps` of the redacted event.
# The processor redacts what it logs because that event carries the user's prompt
# and `callerSub`; an identity stub here would let a regression in that pass.
_sanitizer_spec = importlib.util.spec_from_file_location(
    "idp_common.utils.log_sanitizer",
    Path(__file__).resolve().parents[4]
    / "lib/idp_common_pkg/idp_common/utils/log_sanitizer.py",
)
_sanitizer_mod = importlib.util.module_from_spec(_sanitizer_spec)
_sanitizer_spec.loader.exec_module(_sanitizer_mod)
sys.modules["idp_common.utils.log_sanitizer"] = _sanitizer_mod

# api_adapter is loaded for REAL: it is stdlib-only, and it decides what text an
# unexpected failure reaches the caller with, which a MagicMock would hide.
_adapter_spec = importlib.util.spec_from_file_location(
    "idp_common.api_adapter",
    Path(__file__).resolve().parents[4] / "lib/idp_common_pkg/idp_common/api_adapter.py",
)
_adapter_mod = importlib.util.module_from_spec(_adapter_spec)
_adapter_spec.loader.exec_module(_adapter_mod)
sys.modules["idp_common.api_adapter"] = _adapter_mod

# Stub idp_common.bedrock.client — used by the processor for the sampling-param
# and reasoning-effort capability gates, and default_client (passed to the OpenAI
# streaming generator).
#
# These MUST be real callables, not bare MagicMock attributes: a MagicMock
# attribute is truthy, so `if not strips_sampling_params(model)` would evaluate
# False for EVERY model and silently drop `temperature` from every chat request.
# Mirrors the real predicates in idp_common/bedrock/client.py.
_bedrock_mod = MagicMock()
_is_claude_4_7 = lambda model_id: (  # noqa: E731
    "claude-opus-4-7" in model_id
    or "claude-opus-4-8" in model_id
    or "claude-4-7" in model_id
    or "claude-opus-5" in model_id
    or "claude-sonnet-5" in model_id
)
_bedrock_mod.is_claude_4_7_model = _is_claude_4_7
_bedrock_mod.is_grok_model = lambda model_id: "xai.grok" in (model_id or "")
_bedrock_mod.is_astra_model = lambda model_id: "openai.gpt-6-astra" in (model_id or "")
_bedrock_mod.strips_sampling_params = lambda model_id: (
    _is_claude_4_7(model_id)
    or "xai.grok" in (model_id or "")
    or "openai.gpt-6-astra" in (model_id or "")
)
_bedrock_mod.is_claude_effort_model = lambda model_id: any(
    t in (model_id or "")
    for t in (
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-opus-4-5",
        "claude-opus-4-6",
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-fable-5",
    )
)
_bedrock_mod.CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_bedrock_mod.GROK_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh")
# Astra is a THIRD vocabulary: Claude's values plus "none". It accepts "max"
# (which Grok rejects) and rejects "minimal" (which GPT-5.x accepts).
_bedrock_mod.ASTRA_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
_bedrock_mod.default_client = MagicMock()
# Read by idp_common.chat_models.invoke_chat_lambda_hook (loaded for real above);
# a MagicMock here would send the hook turn with a mock as its model id.
_bedrock_mod.LAMBDA_HOOK_MODEL_ID = "LambdaHook"
# The idp_common.bedrock facade exposes stream_responses_api (OpenAI GPT-5.x
# streaming chat path). Tests patch this generator.
_bedrock_facade = MagicMock()
_bedrock_facade.stream_responses_api = MagicMock()
sys.modules["idp_common.bedrock"] = _bedrock_facade
sys.modules["idp_common.bedrock.client"] = _bedrock_mod

# The guardrail parser is loaded for REAL: it is stdlib-only, and a MagicMock
# attribute is truthy, so a stub would attach a fake ``guardrailConfig`` to every
# converse_stream call these tests make and hide whether the processor passes the
# configured guardrail at all.
_guardrail_spec = importlib.util.spec_from_file_location(
    "idp_common.bedrock.guardrail",
    Path(__file__).resolve().parents[4]
    / "lib/idp_common_pkg/idp_common/bedrock/guardrail.py",
)
_guardrail_mod = importlib.util.module_from_spec(_guardrail_spec)
_guardrail_spec.loader.exec_module(_guardrail_mod)
sys.modules["idp_common.bedrock.guardrail"] = _guardrail_mod

# Stub idp_common.bedrock.openai_responses.is_openai_responses_model — used by
# the processor to route GPT-5.x chat to the non-streaming Responses API.
_openai_responses_mod = MagicMock()


def _fake_is_openai_responses_model(model_id):
    if not model_id:
        return False
    base = model_id.split(".", 1)[-1] if model_id[:3] in ("us.", "eu.") else model_id
    return base.startswith("openai.gpt-5") or model_id.startswith("openai.gpt-5")


_openai_responses_mod.is_openai_responses_model = _fake_is_openai_responses_model
sys.modules["idp_common.bedrock.openai_responses"] = _openai_responses_mod


# Stub idp_common.bedrock.model_utils.parse_model_id — used by the processor
# to split tier suffixes (:priority / :flex) off the model ID and pass the
# tier via performanceConfig.
def _fake_parse_model_id(model_id):
    if not model_id:
        return model_id, None
    parts = model_id.split(":")
    if len(parts) <= 2:
        return model_id, None
    potential_tier = parts[-1].lower().strip()
    if potential_tier in ("flex", "priority"):
        return ":".join(parts[:-1]), potential_tier
    return model_id, None


_model_utils_mod = MagicMock()
_model_utils_mod.parse_model_id = _fake_parse_model_id
sys.modules["idp_common.bedrock.model_utils"] = _model_utils_mod
