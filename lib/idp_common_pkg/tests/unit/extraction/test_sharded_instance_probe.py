# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#772 (option 2): the multi-instance detection probe on SHARDED Advanced sections.

Each shard's transport model carries the probe; ``extract_one_shard`` removes each
shard's answer from its fields (and from its inline assessment) and persists it
beside them; the merge reports the LARGEST shard answer as a lower bound for the
section ("at least N"). Covered on both runtimes: the in-process scheduler behind
``concurrent_structured_output_async``, and the Step Functions route, where each
shard runs in ``run_one_section_shard`` and the merge reads the persisted records
in ``merge_section_shards``. A shard persisted before this change carries no
``instance_probe`` and reads as "not probed", never as a count.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from idp_common.config.models import IDPConfig
from idp_common.extraction import agentic_idp
from idp_common.extraction import runtime as rt
from idp_common.extraction.instance_probe import INSTANCE_PROBE_FIELD
from idp_common.extraction.service import (
    ExtractionResult,
    ExtractionService,
    SectionInfo,
)
from idp_common.models import Document, Status

pytestmark = pytest.mark.unit

SCHEMA = {
    "$id": "Statement",
    "type": "object",
    "properties": {
        "Account": {"type": "string", "description": "account number"},
        "Transactions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"Amount": {"type": "string"}},
            },
        },
    },
}


def _svc(detection: bool = True, schema: dict | None = None) -> ExtractionService:
    schema = schema or SCHEMA
    cfg = IDPConfig(
        **{
            "extraction": {
                "agentic": {"enabled": True, "max_concurrent_batches": 4},
                "multi_instance_detection": {"enabled": detection},
            },
            "assessment": {"enabled": False},
            "classes": [schema],
        }
    )
    svc = ExtractionService(config=cfg)
    svc._reset_context()
    svc._class_schema = schema
    svc._class_label = "Statement"
    return svc


def _payload(start: int, end: int) -> dict[str, Any]:
    return {
        "content": [{"text": f"pages {start}-{end}"}],
        "page_start": start,
        "page_end": end,
        "total_pages": 6,
    }


class _Store(rt.NoopShardPersistence):
    def __init__(self, records: dict | None = None):
        self.records: dict = dict(records or {})

    def load(self, section_id, page_start, page_end):
        return self.records.get((page_start, page_end))

    def save(self, section_id, page_start, page_end, result):
        self.records[(page_start, page_end)] = dict(result)


def _runner(answers: dict[int, Any], inline: bool = False):
    """A fake shard agent answering ``answers[page_start]`` as the probe."""

    async def _run(*, payload, data_format, **_kwargs):
        fields: dict[str, Any] = {
            "Account": f"A-{payload['page_start']}",
            "Transactions": [{"Amount": str(payload["page_start"])}],
        }
        if payload["page_start"] in answers:
            fields[INSTANCE_PROBE_FIELD] = answers[payload["page_start"]]
        metering: dict[str, Any] = {"Extraction/bedrock/m": {"inputTokens": 1}}
        if inline:
            metering["_integrated_field_assessment"] = {
                "Account": {"confidence": 0.9},
                INSTANCE_PROBE_FIELD: {"confidence": 0.5},
            }
        return data_format(**fields), {"metering": metering}

    return _run


# --------------------------------------------------------------------------
# The shard model
# --------------------------------------------------------------------------


def test_shard_model_carries_the_probe_only_when_detection_is_on():
    on = _svc()._agentic_shard_model("Statement")
    assert INSTANCE_PROBE_FIELD in on.model_fields
    assert rt.carries_instance_probe(on)

    off = _svc(detection=False)._agentic_shard_model("Statement")
    assert INSTANCE_PROBE_FIELD not in off.model_fields
    assert not rt.carries_instance_probe(off)
    # Without detection the model is exactly the plain shard model.
    plain = _svc(detection=False)._shard_transport_model(SCHEMA, "Statement")
    assert set(off.model_fields) == set(plain.model_fields)


def test_a_class_declaring_the_probe_name_keeps_its_own_field():
    declared = {
        **SCHEMA,
        "properties": {
            **SCHEMA["properties"],
            INSTANCE_PROBE_FIELD: {"type": "string"},
        },
    }
    svc = _svc(schema=declared)
    model = svc._agentic_shard_model("Statement")
    assert not rt.carries_instance_probe(model)

    async def _go():
        return await rt.extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload=_payload(0, 3),
            model_id="m",
            data_format=model,
            config=svc.config,
            section_id="s",
            shard_runner=_runner({0: "the user's value"}),
        )

    fields, response = asyncio.run(_go())
    assert fields[INSTANCE_PROBE_FIELD] == "the user's value"
    assert rt.SHARD_INSTANCE_PROBE_KEY not in response


def test_the_shard_validator_does_not_object_to_the_probe_on_a_strict_schema():
    strict = {**SCHEMA, "additionalProperties": False}
    cfg = IDPConfig(
        **{
            "extraction": {
                "agentic": {"enabled": True},
                "multi_instance_detection": {"enabled": True},
                "validation": {"enabled": True},
            },
            "classes": [strict],
        }
    )
    svc = ExtractionService(config=cfg)
    svc._reset_context()
    svc._class_schema = strict
    validate = svc._shard_schema_validator()
    assert validate is not None
    ok, feedback = validate({"Account": "A", INSTANCE_PROBE_FIELD: 2})
    assert ok is True, feedback


# --------------------------------------------------------------------------
# extract_one_shard: removal, persistence, resume
# --------------------------------------------------------------------------


def _run_shard(model, store, runner, start=0, end=3, assess_runner=None):
    async def _go():
        return await rt.extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload=_payload(start, end),
            model_id="m",
            data_format=model,
            config=_svc().config,
            section_id="s",
            persistence=store,
            shard_runner=runner,
            assess_runner=assess_runner,
        )

    return asyncio.run(_go())


def test_a_shard_answer_is_removed_from_its_fields_and_persisted_beside_them():
    model = _svc()._agentic_shard_model("Statement")
    store = _Store()
    fields, response = _run_shard(model, store, _runner({0: 3}, inline=True))

    assert INSTANCE_PROBE_FIELD not in fields
    assert response[rt.SHARD_INSTANCE_PROBE_KEY] == 3
    record = store.records[(0, 3)]
    assert record["instance_probe"] == 3
    assert INSTANCE_PROBE_FIELD not in record["extracted_fields"]
    # The shard agent's inline per-field assessment loses it too.
    assessment = response["_shard_assessment"]["assessment"]
    assert INSTANCE_PROBE_FIELD not in assessment
    assert "Account" in assessment


def test_a_probed_shard_with_no_usable_answer_is_probed_but_uncounted():
    model = _svc()._agentic_shard_model("Statement")
    store = _Store()
    fields, response = _run_shard(model, store, _runner({}))
    assert INSTANCE_PROBE_FIELD not in fields
    assert response[rt.SHARD_INSTANCE_PROBE_KEY] is None
    assert store.records[(0, 3)]["instance_probe"] is None


def test_a_cached_shard_reports_its_persisted_answer_and_an_old_one_none():
    model = _svc()._agentic_shard_model("Statement")
    fields = {"Account": "A", "Transactions": []}

    def _never(**_kwargs):
        raise AssertionError("a persisted shard must not run its agent again")

    store = _Store({(0, 3): {"extracted_fields": fields, "instance_probe": 2}})
    _fields, response = _run_shard(model, store, _never)
    assert response[rt.SHARD_INSTANCE_PROBE_KEY] == 2

    # Persisted before the probe reached the sharded path: not probed.
    store = _Store({(0, 3): {"extracted_fields": fields}})
    _fields, response = _run_shard(model, store, _never)
    assert rt.SHARD_INSTANCE_PROBE_KEY not in response


def test_the_assessment_checkpoint_keeps_the_answer_for_a_resume():
    """B5: the extraction is persisted before the separate in-shard assessment,
    and a retry re-runs only the assessment. The answer must survive that."""
    model = _svc()._agentic_shard_model("Statement")
    seen: list[dict] = []

    class _Recording(_Store):
        def save(self, section_id, page_start, page_end, result):
            seen.append(dict(result))
            super().save(section_id, page_start, page_end, result)

    store = _Recording()

    async def _assess(*, extracted_fields, payload):
        assert INSTANCE_PROBE_FIELD not in extracted_fields
        return {"assessment": {"Account": {"confidence": 0.8}}, "alerts": []}

    _run_shard(model, store, _runner({0: 4}), assess_runner=_assess)
    checkpoint = seen[0]
    assert checkpoint["assessment_pending"] is True
    assert checkpoint["instance_probe"] == 4

    # A retry after the checkpoint alone resumes assessment and keeps the answer.
    resumed = _Store({(0, 3): checkpoint})

    def _never(**_kwargs):
        raise AssertionError("the agent must not run again on a resume")

    _fields, response = _run_shard(model, resumed, _never, assess_runner=_assess)
    assert response[rt.SHARD_INSTANCE_PROBE_KEY] == 4
    assert resumed.records[(0, 3)]["instance_probe"] == 4


# --------------------------------------------------------------------------
# The merge: the maximum, as a lower bound
# --------------------------------------------------------------------------


def _dicts(*probes: Any) -> list[dict[str, Any]]:
    out = []
    for i, probe in enumerate(probes):
        record: dict[str, Any] = {
            "extracted_fields": {"Account": "A", "Transactions": []},
            "page_start": i * 3,
            "page_end": i * 3 + 3,
        }
        if probe != "absent":
            record["instance_probe"] = probe
        out.append(record)
    return out


def test_the_merge_reports_the_largest_shard_answer_not_the_sum():
    model = _svc()._agentic_shard_model("Statement")
    _merged, metering, _c = rt.merge_shard_dicts(_dicts(2, 3, 2), model)
    marker = metering[rt.MERGED_INSTANCE_PROBE_KEY]
    assert marker == {
        "value": 3,
        "per_shard": [2, 3, 2],
        "shards_probed": 3,
        "num_shards": 3,
    }


def test_unprobed_and_unanswered_shards_count_for_nothing():
    model = _svc()._agentic_shard_model("Statement")
    _m, metering, _c = rt.merge_shard_dicts(_dicts("absent", None, 2), model)
    marker = metering[rt.MERGED_INSTANCE_PROBE_KEY]
    assert marker["value"] == 2
    assert marker["per_shard"] == [None, None, 2]
    assert marker["shards_probed"] == 2

    # No shard probed (every record predates the change): no marker at all.
    _m, metering, _c = rt.merge_shard_dicts(_dicts("absent", "absent"), model)
    assert rt.MERGED_INSTANCE_PROBE_KEY not in metering


def test_the_service_reads_the_marker_as_a_lower_bound_and_removes_it():
    svc = _svc()
    metering = {
        rt.MERGED_INSTANCE_PROBE_KEY: {
            "value": 3,
            "per_shard": [1, 3],
            "shards_probed": 2,
            "num_shards": 2,
        },
        "_merged_assessment": {"Account": {}, INSTANCE_PROBE_FIELD: {}},
    }
    value, shards = svc._take_merged_instance_probe(metering)
    assert value == 3
    assert shards == {"per_shard": [1, 3], "shards_probed": 2, "num_shards": 2}
    assert rt.MERGED_INSTANCE_PROBE_KEY not in metering
    assert INSTANCE_PROBE_FIELD not in metering["_merged_assessment"]

    count, meta = svc._resolve_instance_reporting(
        ExtractionResult(
            extracted_fields={"Account": "A"},
            metering={},
            parsing_succeeded=True,
            total_duration=0.0,
            instance_count=1,
            instance_probe=value,
            instance_probe_shards=shards,
        )
    )
    assert count == 3
    assert meta["instance_probe"] == 3
    assert meta["instance_probe_lower_bound"] is True
    assert meta["instance_source"] == "suspected"
    assert meta["instance_probe_shards"]["per_shard"] == [1, 3]


def test_the_single_agent_probe_is_not_marked_as_a_lower_bound():
    svc = _svc()
    _count, meta = svc._resolve_instance_reporting(
        ExtractionResult(
            extracted_fields={"Account": "A"},
            metering={},
            parsing_succeeded=True,
            total_duration=0.0,
            instance_count=1,
            instance_probe=3,
        )
    )
    assert meta["instance_probe"] == 3
    assert "instance_probe_lower_bound" not in meta
    assert "instance_probe_shards" not in meta


def test_the_warning_says_at_least_for_a_lower_bound_only():
    svc = _svc()
    base = {
        "instance_count": 3,
        "instance_source": "suspected",
        "instance_probe": 3,
        "instance_extracted_count": 1,
    }
    issues = svc._build_extraction_issues(
        extracted_fields={"Account": "A", "Transactions": [{"Amount": "1"}]},
        metadata={**base, "instance_probe_lower_bound": True},
        section_id="1",
    )
    issue = next(i for i in issues if i.code == "extraction_multi_instance_suspected")
    assert "at least 3 separate" in issue.message
    assert "At least 2 record(s) are NOT in the result" in issue.message
    assert issue.details["lower_bound"] is True

    issues = svc._build_extraction_issues(
        extracted_fields={"Account": "A", "Transactions": [{"Amount": "1"}]},
        metadata=base,
        section_id="1",
    )
    issue = next(i for i in issues if i.code == "extraction_multi_instance_suspected")
    assert "at least" not in issue.message.lower()
    assert issue.details["lower_bound"] is False


def test_the_tracking_row_carries_the_lower_bound_for_the_api():
    """The API's ``ProcessingIssue`` exposes ``lowerBound``, not ``details``, so
    the web UI's record-count badge can say "at least N" only if the row's issue
    item carries it. A single-agent count must not get the flag."""
    from idp_common.models import deserialize_issue_list, serialize_issue_list

    svc = _svc()
    base = {
        "instance_count": 3,
        "instance_source": "suspected",
        "instance_probe": 3,
        "instance_extracted_count": 1,
    }
    fields = {"Account": "A", "Transactions": [{"Amount": "1"}]}

    def _row_item(metadata):
        issues = svc._build_extraction_issues(
            extracted_fields=fields, metadata=metadata, section_id="1"
        )
        rows = serialize_issue_list(issues)
        return next(
            r for r in rows if r["code"] == "extraction_multi_instance_suspected"
        )

    sharded = _row_item({**base, "instance_probe_lower_bound": True})
    assert sharded["lowerBound"] is True
    # The stored item still round-trips to the same issue.
    back = deserialize_issue_list([sharded])[0]
    assert back.details["lower_bound"] is True

    single = _row_item(base)
    assert "lowerBound" not in single


def test_the_tracking_row_carries_the_extracted_count_for_the_api():
    """The web UI's record-count popover says "{extracted} of {count}" from the
    issue item's ``extractedCount`` (#753); without it, a section that returned
    2 of 4 records is told only the first was extracted."""
    from idp_common.models import deserialize_issue_list, serialize_issue_list

    svc = _svc()
    metadata = {
        "instance_count": 4,
        "instance_source": "suspected",
        "instance_probe": 4,
        "instance_extracted_count": 2,
    }
    fields = {"Account": "A", "Transactions": [{"Amount": "1"}]}
    issues = svc._build_extraction_issues(
        extracted_fields=fields, metadata=metadata, section_id="1"
    )
    row = next(
        r
        for r in serialize_issue_list(issues)
        if r["code"] == "extraction_multi_instance_suspected"
    )
    assert row["extractedCount"] == 2
    assert "returned 2" in row["message"]
    back = deserialize_issue_list([row])[0]
    assert back.details["extracted_instance_count"] == 2


def test_only_an_integer_extracted_count_reaches_the_row():
    """``extractedCount`` is an ``Int`` in the API: an issue with no count, or a
    non-integer one, gets no field rather than a value the schema rejects."""
    from idp_common.models import ProcessingIssue, serialize_issue_list

    def _issue(details):
        return ProcessingIssue(
            stage="extraction",
            severity="warning",
            code="extraction_multi_instance_suspected",
            message="m",
            details=details,
        )

    rows = serialize_issue_list(
        [
            _issue({}),
            _issue({"extracted_instance_count": "2"}),
            _issue({"extracted_instance_count": True}),
            _issue({"extracted_instance_count": 3}),
        ]
    )
    assert [r.get("extractedCount") for r in rows] == [None, None, None, 3]
    assert "extractedCount" not in rows[0]


# --------------------------------------------------------------------------
# Wiring: in-process sharding through _invoke_extraction_model
# --------------------------------------------------------------------------


def _section_info() -> SectionInfo:
    return SectionInfo(
        class_label="Statement",
        sorted_page_ids=["1", "2", "3", "4", "5", "6"],
        page_indices=[0, 1, 2, 3, 4, 5],
        output_bucket="out",
        output_key="k",
        output_uri="s3://out/k",
        start_page=1,
        end_page=6,
    )


def _prepare_in_process(svc: ExtractionService) -> None:
    svc._document = Document(
        id="d",
        input_key="d.pdf",
        input_bucket="in",
        output_bucket="out",
        status=Status.EXTRACTING,
    )
    svc._page_texts = [f"page {i}" for i in range(6)]
    svc._document_text = "\n".join(svc._page_texts)
    svc._page_images = []
    svc._shard_persistence = None


@pytest.mark.parametrize("detection", [True, False])
def test_in_process_sharding_reports_the_shards_lower_bound(monkeypatch, detection):
    svc = _svc(detection=detection)
    _prepare_in_process(svc)
    sent: list[set[str]] = []
    inner = _runner({0: 1, 3: 2}, inline=True)

    async def _recording(**kwargs):
        sent.append(set(kwargs["data_format"].model_fields))
        return await inner(**kwargs)

    monkeypatch.setattr(agentic_idp, "default_shard_runner", _recording)
    with (
        patch.object(
            svc,
            "_build_shard_payloads",
            return_value=[_payload(0, 3), _payload(3, 6)],
        ),
        patch.object(svc, "_build_assess_runner", return_value=None),
    ):
        result = svc._invoke_extraction_model(
            content=[{"text": "extract"}],
            system_prompt="s",
            section_info=_section_info(),
        )

    assert len(sent) == 2
    assert all((INSTANCE_PROBE_FIELD in s) is detection for s in sent)
    assert INSTANCE_PROBE_FIELD not in result.extracted_fields
    assert rt.MERGED_INSTANCE_PROBE_KEY not in result.metering
    # The collated inline assessment scores the declared fields only.
    merged_assessment = result.metering.get("_merged_assessment")
    assert isinstance(merged_assessment, dict) and "Account" in merged_assessment
    assert INSTANCE_PROBE_FIELD not in merged_assessment
    if detection:
        assert result.instance_probe == 2
        assert result.instance_probe_shards == {
            "per_shard": [1, 2],
            "shards_probed": 2,
            "num_shards": 2,
        }
    else:
        assert result.instance_probe is None
        assert result.instance_probe_shards is None
    # Both shards' rows survive the merge either way.
    assert [r["Amount"] for r in result.extracted_fields["Transactions"]] == [
        "0",
        "3",
    ]


# --------------------------------------------------------------------------
# Wiring: the Step Functions route
# --------------------------------------------------------------------------


def _sfn_patches(svc: ExtractionService, shard_model: Any):
    return (
        patch.object(svc, "_validate_and_find_section", return_value=object()),
        patch.object(svc, "_prepare_section_info", return_value=_section_info()),
        patch.object(svc, "_prepare_section_context", return_value=True),
        patch.object(
            svc,
            "_build_agentic_shard_plan",
            return_value=("m", shard_model, [_payload(0, 3), _payload(3, 6)], None),
        ),
        patch.object(svc, "_persist_section_id", return_value="sec"),
        patch.object(svc, "_build_assess_runner", return_value=None),
    )


def test_run_one_section_shard_persists_the_shards_answer(monkeypatch):
    svc = _svc()
    model = svc._agentic_shard_model("Statement")
    monkeypatch.setattr(agentic_idp, "default_shard_runner", _runner({3: 2}))
    store = _Store()
    p = _sfn_patches(svc, model)
    with p[0], p[1], p[2], p[3], p[4], p[5]:
        out = svc.run_one_section_shard(
            Document(id="d", input_key="d.pdf", output_bucket="out"),
            "1",
            shard_index=1,
            persistence=store,
        )
    assert out["status"] == "complete"
    record = store.records[(3, 6)]
    assert record["instance_probe"] == 2
    assert INSTANCE_PROBE_FIELD not in record["extracted_fields"]


@pytest.mark.parametrize(
    ("persisted", "expected", "lower_bound"),
    [
        ((1, 3), 3, True),
        (("absent", "absent"), None, False),
    ],
)
def test_merge_section_shards_reads_the_persisted_answers(
    persisted, expected, lower_bound
):
    svc = _svc()
    model = svc._agentic_shard_model("Statement")
    store = _Store({(d["page_start"], d["page_end"]): d for d in _dicts(*persisted)})
    captured: dict[str, Any] = {}

    def _capture(document, section, result, *args, **kwargs):
        captured["result"] = result
        captured["meta"] = svc._resolve_instance_reporting(result)[1]

    p = _sfn_patches(svc, model)
    with (
        p[0],
        p[1],
        p[2],
        p[3],
        p[4],
        p[5],
        patch.object(
            svc,
            "_validate_and_maybe_escalate",
            side_effect=lambda **kw: (
                kw["extracted_fields"],
                kw["structured_data"],
                None,
                None,
                True,
            ),
        ),
        patch.object(svc, "_check_extraction_completeness"),
        patch.object(svc, "_save_results", side_effect=_capture),
    ):
        svc.merge_section_shards(
            Document(id="d", input_key="d.pdf", output_bucket="out"),
            "1",
            persistence=store,
        )
    result = captured["result"]
    assert INSTANCE_PROBE_FIELD not in result.extracted_fields
    assert rt.MERGED_INSTANCE_PROBE_KEY not in result.metering
    assert result.instance_probe == expected
    assert captured["meta"].get("instance_probe_lower_bound", False) is lower_bound


# --------------------------------------------------------------------------
# The correction pass after a sharded merge
# --------------------------------------------------------------------------


def test_the_correction_pass_does_not_write_the_probe_back():
    """The pass re-validates the corrected result through the shard model, which
    carries the optional probe; the re-dump must not bring it back as null."""
    from idp_common.extraction.correction_pass import Correction, apply_corrections

    model = _svc()._agentic_shard_model("Statement")
    merged = {"Account": None, "Transactions": [{"Amount": "1"}]}
    corrected, outcome = apply_corrections(
        merged, [Correction(path="Account", value="A-9")], model
    )
    assert outcome.status == "applied"
    assert corrected["Account"] == "A-9"
    assert INSTANCE_PROBE_FIELD not in corrected

    # A class whose merged result holds a field of that name keeps it.
    declared = {
        **SCHEMA,
        "properties": {
            **SCHEMA["properties"],
            INSTANCE_PROBE_FIELD: {"type": "string"},
        },
    }
    plain = _svc(schema=declared)._agentic_shard_model("Statement")
    corrected, _outcome = apply_corrections(
        {**merged, INSTANCE_PROBE_FIELD: "kept"},
        [Correction(path="Account", value="A-9")],
        plain,
    )
    assert corrected[INSTANCE_PROBE_FIELD] == "kept"


# --------------------------------------------------------------------------
# A class that declares a property of the probe's name keeps it on both routes
# --------------------------------------------------------------------------

DECLARED = {
    **SCHEMA,
    "properties": {
        **SCHEMA["properties"],
        INSTANCE_PROBE_FIELD: {"type": "string"},
    },
}


def test_in_process_sharding_keeps_a_declared_field_of_the_probe_name(monkeypatch):
    svc = _svc(schema=DECLARED)
    _prepare_in_process(svc)
    monkeypatch.setattr(
        agentic_idp, "default_shard_runner", _runner({0: "declared", 3: "declared"})
    )
    with (
        patch.object(
            svc,
            "_build_shard_payloads",
            return_value=[_payload(0, 3), _payload(3, 6)],
        ),
        patch.object(svc, "_build_assess_runner", return_value=None),
    ):
        result = svc._invoke_extraction_model(
            content=[{"text": "extract"}],
            system_prompt="s",
            section_info=_section_info(),
        )
    assert result.extracted_fields[INSTANCE_PROBE_FIELD] == "declared"
    assert result.instance_probe is None


def test_merge_section_shards_keeps_a_declared_field_of_the_probe_name():
    svc = _svc(schema=DECLARED)
    model = svc._agentic_shard_model("Statement")
    records = _dicts("absent", "absent")
    for record in records:
        record["extracted_fields"][INSTANCE_PROBE_FIELD] = "declared"
    store = _Store({(d["page_start"], d["page_end"]): d for d in records})
    captured: dict[str, Any] = {}

    def _capture(document, section, result, *args, **kwargs):
        captured["result"] = result

    p = _sfn_patches(svc, model)
    with (
        p[0],
        p[1],
        p[2],
        p[3],
        p[4],
        p[5],
        patch.object(
            svc,
            "_validate_and_maybe_escalate",
            side_effect=lambda **kw: (
                kw["extracted_fields"],
                kw["structured_data"],
                None,
                None,
                True,
            ),
        ),
        patch.object(svc, "_check_extraction_completeness"),
        patch.object(svc, "_save_results", side_effect=_capture),
    ):
        svc.merge_section_shards(
            Document(id="d", input_key="d.pdf", output_bucket="out"),
            "1",
            persistence=store,
        )
    assert captured["result"].extracted_fields[INSTANCE_PROBE_FIELD] == "declared"
