# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The server's copy of the ground-truth editor's save check (#2995).

The cases mirror ``src/ui/src/components/common/__tests__/structure-edits.test.ts``:
list sizes and required fields, only violations the edit introduced, the index shift
after a removal, and leniency wherever the schema does not describe a node.
"""

import pytest

from idp_common.review_queues.label_structure import (
    MAX_PROBLEMS_NAMED,
    check_labels,
    class_config_version,
    find_class_schema,
    introduced_violations,
    structure_violations,
)

pytestmark = pytest.mark.unit

INVOICE = {
    "$id": "Invoice",
    "type": "object",
    "$defs": {
        "LineItem": {
            "type": "object",
            "properties": {
                "Description": {"type": "string"},
                "Amount": {"type": "number"},
            },
            "required": ["Amount"],
        }
    },
    "properties": {
        "InvoiceNumber": {"type": "string"},
        "LineItems": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {"$ref": "#/$defs/LineItem"},
        },
        "Vendor": {
            "anyOf": [
                {"type": "null"},
                {"type": "object", "properties": {"Name": {}}, "required": ["Name"]},
            ]
        },
    },
    "required": ["InvoiceNumber"],
}
CONFIG = {"classes": [INVOICE]}


def _kinds(violations):
    return [(v.kind, v.path, v.limit, v.field) for v in violations]


class TestStructureViolations:
    def test_a_conforming_value_has_none(self):
        value = {"InvoiceNumber": "1", "LineItems": [{"Amount": 1}]}
        assert structure_violations(INVOICE, value) == []

    def test_list_sizes_and_required_fields_through_refs_and_any_of(self):
        value = {
            "LineItems": [{"Amount": 1}, {}, {"Amount": 2}, {"Amount": 3}],
            "Vendor": {},
        }
        assert _kinds(structure_violations(INVOICE, value)) == [
            ("required", "", None, "InvoiceNumber"),
            ("maxItems", "LineItems", 3, None),
            ("required", "LineItems[1]", None, "Amount"),
            ("required", "Vendor", None, "Name"),
        ]
        assert _kinds(
            structure_violations(INVOICE, {"InvoiceNumber": "1", "LineItems": []})
        ) == [("minItems", "LineItems", 1, None)]

    def test_a_node_the_schema_does_not_describe_is_not_judged(self):
        schema = {
            "type": "object",
            "properties": {
                "Rows": {
                    "type": "array",
                    "minItems": 2,
                    "items": {"$ref": "#/$defs/Gone"},
                }
            },
        }
        # The list itself is described, so its size is judged; its rows are not.
        assert _kinds(structure_violations(schema, {"Rows": [{}]})) == [
            ("minItems", "Rows", 2, None)
        ]
        assert structure_violations(schema, {"Other": []}) == []


class TestIntroducedViolations:
    def test_only_what_the_edit_introduced(self):
        before = {"LineItems": [{"Amount": 1}]}  # already missing InvoiceNumber
        after = {"LineItems": [{"Amount": 1}, {}]}
        assert _kinds(introduced_violations(INVOICE, before, after)) == [
            ("required", "LineItems[1]", None, "Amount")
        ]

    def test_a_removal_does_not_turn_a_later_existing_problem_into_a_new_one(self):
        before = {"InvoiceNumber": "1", "LineItems": [{"Amount": 1}, {"Amount": 2}, {}]}
        after = {"InvoiceNumber": "1", "LineItems": [{"Amount": 2}, {}]}
        assert introduced_violations(INVOICE, before, after) == []


class TestFindClassSchema:
    def test_by_id_then_case_insensitively(self):
        assert find_class_schema(CONFIG, "Invoice") is INVOICE
        assert find_class_schema(CONFIG, "invoice") is INVOICE
        assert find_class_schema(CONFIG, "Receipt") is None

    def test_a_class_whose_fields_cannot_be_read_is_no_schema(self):
        legacy = {"classes": [{"name": "Invoice", "attributes": [{"name": "Total"}]}]}
        assert find_class_schema(legacy, "Invoice") is None
        assert find_class_schema(None, "Invoice") is None


class TestCheckLabels:
    STORED = {
        "document_class": {"type": "Invoice"},
        "inference_result": {"InvoiceNumber": "1", "LineItems": [{"Amount": 1}]},
    }

    def _check(self, after, stored=STORED, declared=None, load=lambda v: CONFIG):
        label = {"document_class": {"type": "Invoice"}, "inference_result": after}
        return check_labels(
            label, stored, declared_config_version=declared, load_config=load
        )

    def test_refuses_a_new_violation_and_names_it(self):
        refusal = self._check({"InvoiceNumber": "1", "LineItems": []})
        assert refusal is not None
        assert "Invoice schema" in refusal
        assert "LineItems needs at least 1 item" in refusal

    def test_accepts_labels_that_only_carry_problems_they_already_had(self):
        stored = {
            "document_class": {"type": "Invoice"},
            "inference_result": {"LineItems": []},
        }
        assert self._check({"LineItems": [], "Note": "x"}, stored=stored) is None

    def test_names_the_first_problems_and_counts_the_rest(self):
        refusal = self._check({"InvoiceNumber": "1", "LineItems": [{}] * 3 + [{}] * 5})
        assert refusal is not None
        assert f"{3 + 5 - MAX_PROBLEMS_NAMED + 1} more problems" in refusal

    def test_does_not_check_when_the_schema_cannot_be_read(self, caplog):
        def broken(_version):
            raise RuntimeError("no such profile")

        assert self._check({"LineItems": []}, load=broken) is None
        assert "no such profile" in caplog.text
        assert self._check({"LineItems": []}, load=lambda v: {"classes": []}) is None

    def test_reads_the_profile_the_editor_reads(self):
        seen = []

        def load(version):
            seen.append(version)
            return CONFIG

        stamped = {**self.STORED, "metadata": {"config_version": "lending-v2"}}
        self._check(
            {"InvoiceNumber": "1", "LineItems": [{"Amount": 1}]},
            stored=stamped,
            declared="set-profile",
            load=load,
        )
        self._check(
            {"InvoiceNumber": "1", "LineItems": [{"Amount": 1}]},
            declared="set-profile",
            load=load,
        )
        self._check({"InvoiceNumber": "1", "LineItems": [{"Amount": 1}]}, load=load)
        assert seen == ["lending-v2", "set-profile", None]

    def test_a_stamp_on_the_labels_sent_is_never_read(self):
        """The caller chose it, and the refusal names fields of the profile it selects."""
        seen = []

        def load(version):
            seen.append(version)
            return CONFIG

        label = {
            "document_class": {"type": "Invoice"},
            "metadata": {"config_version": "another-tenants-profile"},
            "inference_result": {},
        }
        check_labels(label, self.STORED, declared_config_version=None, load_config=load)
        assert seen == [None]
        assert (
            class_config_version({"metadata": {"config_version": " old "}}, "d")
            == "old"
        )
        assert class_config_version({}, "  ") is None

    def test_a_problem_the_current_draft_already_had_is_not_new(self):
        draft = {"inference_result": {"InvoiceNumber": "1", "LineItems": []}}
        after = {"InvoiceNumber": "1", "LineItems": [], "Note": "x"}
        assert self._check(after) is not None
        label = {"document_class": {"type": "Invoice"}, "inference_result": after}
        assert (
            check_labels(
                label,
                self.STORED,
                declared_config_version=None,
                load_config=lambda v: CONFIG,
                also_before=[draft],
            )
            is None
        )
