# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A large document's section Maps export their results to S3; the assembly reads them.

``ProcessSectionsDistributed``, which runs a document of more than 30 sections
(#2498), has a ``ResultWriter``: its output is the Map Run ARN and the location of a
manifest, not the result array, because an array of up to about 2 KB per section
passes the 256 KiB state payload limit at around 500 sections. The INLINE
``ProcessSections`` that runs any smaller document returns the array.
``idp_common.s3.read_map_results`` turns either shape back into the list the assembly
step has always iterated. These tests write the export the way Step Functions
documents it (a ``manifest.json`` listing ``SUCCEEDED_n.json`` files whose entries
carry each child's output as a JSON string) and check that the assembly gives the
same document from it as from the inline list.
"""

from __future__ import annotations

import json

import pytest

from idp_common.models import Document, Section, Status
from idp_common.s3 import read_map_results
from tests.unit.lambdas._assembly import assembled, run_pipeline, section_result
from tests.unit.lambdas._review_env import ALERT, BUCKET, KEY, config, result_uri

pytestmark = pytest.mark.unit

MAP_RUN = "arn:aws:states:us-east-1:111122223333:mapRun:sm/ProcessSections:run-1"
PREFIX = "map_results/sections/run-1"
CHILD_ARN_PREFIX = "arn:aws:states:us-east-1:111122223333:execution:sm/ProcessSections:"


def _child(output, index: int) -> dict:
    """One entry of a result file, in the shape ResultWriter writes it."""
    return {
        "ExecutionArn": f"{CHILD_ARN_PREFIX}child-{index}",
        "Input": json.dumps({"section_id": str(index)}),
        "InputDetails": {"Included": True},
        "Name": f"child-{index}",
        "Output": json.dumps(output),
        "OutputDetails": {"Included": True},
        "RedriveCount": 0,
        "RedriveStatus": "NOT_REDRIVABLE",
        "StartDate": "2026-12-01T00:00:00.000Z",
        "Status": "SUCCEEDED",
        "StopDate": "2026-12-01T00:00:01.000Z",
    }


def _export(env, outputs, *, files: int = 1, failed=None, pending=None) -> dict:
    """Write ``outputs`` as a ResultWriter export and return the Map's output."""
    succeeded = []
    for n in range(files):
        key = f"{PREFIX}/SUCCEEDED_{n}.json"
        body = [
            _child(output, index)
            for index, output in enumerate(outputs)
            if index % files == n
        ]
        env.s3.put_object(Bucket=env.bucket, Key=key, Body=json.dumps(body))
        succeeded.append({"Key": key, "Size": 1})
    listed = {}
    for status, entries in (("FAILED", failed), ("PENDING", pending)):
        listed[status] = []
        if entries is not None:
            key = f"{PREFIX}/{status}_0.json"
            env.s3.put_object(Bucket=env.bucket, Key=key, Body=json.dumps(entries))
            listed[status].append({"Key": key, "Size": 1})
    manifest_key = f"{PREFIX}/manifest.json"
    env.s3.put_object(
        Bucket=env.bucket,
        Key=manifest_key,
        Body=json.dumps(
            {
                "DestinationBucket": env.bucket,
                "MapRunArn": MAP_RUN,
                "ResultFiles": {**listed, "SUCCEEDED": succeeded},
            }
        ),
    )
    return {
        "MapRunArn": MAP_RUN,
        "ResultWriterDetails": {"Bucket": env.bucket, "Key": manifest_key},
    }


def _section(section_id, marker="base", alert=False):
    return Section(
        section_id=section_id,
        classification=f"Invoice-{marker}",
        page_ids=[section_id],
        extraction_result_uri=result_uri(section_id),
        confidence_threshold_alerts=[dict(ALERT)] if alert else [],
    )


def _base(*ids):
    return Document(
        id=KEY,
        input_bucket="in",
        input_key=KEY,
        output_bucket=BUCKET,
        status=Status.EXTRACTING,
        num_pages=len(ids),
        config_version="default",
        sections=[_section(i) for i in ids],
    )


def _summary(document):
    return [(s["section_id"], s["classification"]) for s in document["sections"]]


class TestReadMapResults:
    """``read_map_results`` on its own."""

    def test_an_inline_list_is_returned_as_it_is(self):
        results = [{"section_id": "2"}, {"section_id": "1"}]
        assert read_map_results(results, order=["1", "2"]) is results

    def test_no_output_is_no_results(self):
        assert read_map_results(None) == []

    @pytest.mark.parametrize(
        "value",
        [{"MapRunArn": MAP_RUN}, {"ResultWriterDetails": {"Bucket": BUCKET}}, "x"],
        ids=["no-details", "no-key", "a-string"],
    )
    def test_a_value_of_neither_shape_is_refused(self, value):
        with pytest.raises(ValueError, match="ResultWriterDetails"):
            read_map_results(value)

    def test_every_succeeded_file_is_read(self, review_env):
        outputs = [{"section_id": str(i)} for i in range(5)]
        got = read_map_results(_export(review_env, outputs, files=3))
        assert sorted(o["section_id"] for o in got) == ["0", "1", "2", "3", "4"]

    def test_order_restores_the_item_order(self, review_env):
        outputs = [{"section_id": i} for i in ("3", "1", "x", "2")]
        got = read_map_results(_export(review_env, outputs), order=["1", "2", "3"])
        assert [o["section_id"] for o in got] == ["1", "2", "3", "x"]

    def test_an_unhashable_key_sorts_to_the_tail_instead_of_raising(self, review_env):
        """The policy Map binds ``section_id`` to the section entry it iterates,
        which is an id only while the document is compressed; a dict there, or in
        ``order``, has no position and must not fail the consolidation."""
        entry = {"section_id": "4", "classification": "c"}
        outputs = [{"section_id": "2"}, {"section_id": entry}, {"section_id": "1"}]
        got = read_map_results(
            _export(review_env, outputs), order=["1", ["not", "an", "id"], "2"]
        )
        assert [o["section_id"] for o in got] == ["1", "2", entry]

    def test_a_failed_child_is_refused_rather_than_dropped(self, review_env):
        export = _export(
            review_env,
            [{"section_id": "1"}],
            failed=[{**_child({"section_id": "2"}, 2), "Status": "FAILED"}],
        )
        with pytest.raises(ValueError, match="FAILED"):
            read_map_results(export)

    def test_an_empty_failed_or_pending_file_is_not_a_failure(self, review_env):
        export = _export(review_env, [{"section_id": "1"}], failed=[], pending=[])
        assert read_map_results(export) == [{"section_id": "1"}]

    def test_a_pending_child_is_refused(self, review_env):
        export = _export(
            review_env, [{"section_id": "1"}], pending=[_child({"section_id": "2"}, 2)]
        )
        with pytest.raises(ValueError, match="PENDING"):
            read_map_results(export)

    def test_an_output_left_out_of_its_file_is_refused(self, review_env):
        export = _export(review_env, [{"section_id": "1"}])
        key = f"{PREFIX}/SUCCEEDED_0.json"
        entry = {**_child({"section_id": "1"}, 1), "OutputDetails": {"Included": False}}
        del entry["Output"]
        review_env.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps([entry]))
        with pytest.raises(ValueError, match="no output"):
            read_map_results(export)

    @pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED"])
    def test_a_result_file_with_no_key_is_refused_as_unusable(self, review_env, status):
        export = _export(review_env, [{"section_id": "1"}])
        manifest_key = export["ResultWriterDetails"]["Key"]
        manifest = json.loads(
            review_env.s3.get_object(Bucket=BUCKET, Key=manifest_key)["Body"].read()
        )
        manifest["ResultFiles"][status] = [{"Size": 1}]
        review_env.s3.put_object(
            Bucket=BUCKET, Key=manifest_key, Body=json.dumps(manifest)
        )
        with pytest.raises(ValueError, match="no Key"):
            read_map_results(export)

    def test_a_manifest_with_no_result_files_is_no_results(self, review_env):
        export = _export(review_env, [], files=0)
        assert read_map_results(export) == []


class TestTheAssemblyReadsTheExport:
    """``Pipeline_AssembleDocumentStep`` given the export, against the inline list."""

    def _run(self, base, results):
        return assembled(run_pipeline(None, base, results, cfg=config()))

    def test_the_export_assembles_the_document_the_inline_list_does(self, review_env):
        base = _base("1", "2", "3")
        results = [section_result(_section(i, marker="map")) for i in ("1", "2", "3")]
        inline = self._run(base, results)
        exported = self._run(base, _export(review_env, results, files=2))
        assert _summary(exported) == _summary(inline)
        assert _summary(exported) == [
            ("1", "Invoice-map"),
            ("2", "Invoice-map"),
            ("3", "Invoice-map"),
        ]
        assert exported["metering"] == inline["metering"]

    def test_results_exported_out_of_order_are_reviewed_in_the_documents_order(
        self, review_env
    ):
        """What only the restored order decides: the legacy review's record order.

        The sections themselves are merged by id, so their order would survive
        any result order. The legacy review's ``hitl_metadata`` is appended in the
        order the results are read, so it is the observable that an export read
        without ``order`` gets wrong.
        """
        base = _base("1", "2", "3")
        results = [
            section_result(_section(i, marker="map", alert=True))
            for i in ("3", "1", "2")
        ]
        response = run_pipeline(
            None, base, _export(review_env, results), cfg=config(hitl=True)
        )
        document = assembled(response)
        assert response["hitl_triggered"] is True
        assert [m["record_number"] for m in document["hitl_metadata"]] == [1, 2, 3]

    def test_a_section_the_map_did_not_run_is_kept(self, review_env):
        base = _base("1", "2", "3")
        results = [section_result(_section("2", marker="map"))]
        document = self._run(base, _export(review_env, results))
        assert _summary(document) == [
            ("1", "Invoice-base"),
            ("2", "Invoice-map"),
            ("3", "Invoice-base"),
        ]

    def test_a_failed_section_in_the_export_still_fails_the_assembly(self, review_env):
        base = _base("1", "2")
        failed = Document(
            id=KEY,
            input_bucket="in",
            input_key=KEY,
            output_bucket=BUCKET,
            status=Status.FAILED,
            sections=[_section("2", marker="map")],
        )
        failed.errors = ["extraction refused"]
        results = [
            {"section_id": "2", "document": failed.to_dict()},
            section_result(_section("1", marker="map")),
        ]
        with pytest.raises(
            Exception, match="Processing failed for 1 out of 2"
        ) as raised:
            self._run(base, _export(review_env, results))
        assert "Processing failed for section 2: extraction refused" in str(
            raised.value
        ), "the ordinal is the section's place in the document, as it was inline"
