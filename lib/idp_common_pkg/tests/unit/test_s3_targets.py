# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The shared rule for which S3 bucket and key an API resolver may act on.

Two controls with different jobs, and the tests are split the same way: the bucket
allow-list bounds *which* bucket, and applies to reads and writes alike; the
write-once key rule bounds *where in* a bucket a write may land, and applies to writes
only — reading a configuration revision body or a run manifest is a legitimate thing
for the UI to do.
"""

from unittest import mock

import pytest

from idp_common import s3_targets

pytestmark = pytest.mark.unit

WIRED = {
    "INPUT_BUCKET": "stack-input",
    "OUTPUT_BUCKET": "stack-output",
    "CONFIGURATION_BUCKET": "stack-config",
}


class TestResolvingTheAllowList:
    def test_only_wired_names_contribute(self):
        assert s3_targets.resolve_allowed_buckets(WIRED) == {
            "stack-input",
            "stack-output",
            "stack-config",
        }

    def test_an_empty_value_is_not_a_wired_bucket(self):
        """Otherwise the empty string joins the allow-list and matches a caller who
        supplies no bucket at all."""
        allowed = s3_targets.resolve_allowed_buckets({**WIRED, "TEST_SET_BUCKET": ""})

        assert "" not in allowed
        assert len(allowed) == 3

    def test_nothing_wired_gives_an_empty_set(self):
        assert s3_targets.resolve_allowed_buckets({}) == set()


class TestTheBucketAllowList:
    def test_a_wired_bucket_is_permitted(self):
        s3_targets.assert_bucket_allowed(
            "stack-input", s3_targets.resolve_allowed_buckets(WIRED)
        )

    def test_a_foreign_bucket_is_refused(self):
        with pytest.raises(PermissionError) as excinfo:
            s3_targets.assert_bucket_allowed(
                "someone-elses-bucket", s3_targets.resolve_allowed_buckets(WIRED)
            )

        # The dispatcher picks 403 from the exception CLASS NAME, falling back to an
        # anchored message prefix. Both have to hold or the refusal becomes a 500,
        # so both are asserted — and the CLASS is the narrower claim of the two:
        # `ResourceAccessDenied` is what tells a consumer this was a refusal of the
        # OBJECT the caller named rather than of their GROUP (see
        # idp_common.api_adapter.ResourceAccessDenied and issue #1308). It is a
        # PermissionError subclass, so every mapping that keyed on PermissionError
        # still applies, and the "Unauthorized" message prefix means even a
        # dispatcher that predates the class maps this to 403 rather than 500.
        assert type(excinfo.value).__name__ == "ResourceAccessDenied"
        assert isinstance(excinfo.value, PermissionError)
        assert str(excinfo.value).startswith("Unauthorized")

    def test_the_refusal_discloses_neither_the_bucket_nor_the_allow_list(self):
        with pytest.raises(PermissionError) as excinfo:
            s3_targets.assert_bucket_allowed(
                "someone-elses-bucket", s3_targets.resolve_allowed_buckets(WIRED)
            )

        message = str(excinfo.value)
        assert "someone-elses-bucket" not in message
        for name in WIRED.values():
            assert name not in message

    def test_an_empty_allow_list_refuses_everything(self):
        """Fails CLOSED. The resolver code and the variables that configure it are one
        CloudFormation resource, so an empty set is a template fault — and reading a
        template fault as "allow every bucket this role can reach" is the one reading
        that turns the fault into the gadget the list exists to prevent."""
        with pytest.raises(PermissionError, match="not configured"):
            s3_targets.assert_bucket_allowed("stack-input", set())


class TestTheWriteOnceKeyRule:
    @pytest.mark.parametrize(
        "key",
        [
            "config_revisions/default/000001.json.gz",
            "config_revisions/Production/000412.json.gz",
            "mydoc.pdf/runs/20260101T000000Z-abc/manifest.json",
            "some/nested/doc.pdf/runs/20260101T000000Z-abc/manifest.json",
            "runs/20260101T000000Z-abc/manifest.json",
        ],
    )
    def test_a_write_once_key_is_refused(self, key):
        with pytest.raises(PermissionError) as excinfo:
            s3_targets.assert_key_writable(key)

        assert str(excinfo.value).startswith("Unauthorized")

    @pytest.mark.parametrize(
        "key",
        [
            "invoice.pdf",
            "lending/statement.pdf",
            "document/20260101_000000_scan.pdf",
            # Near-misses, so the patterns are not looser than intended.
            "my_config_revisions_notes.txt",
            "runs/manifest.json",
            "mydoc.pdf/runs/20260101T000000Z-abc/output.json",
            "config_revisions_backup/default/1.json.gz",
        ],
    )
    def test_an_ordinary_key_is_permitted(self, key):
        s3_targets.assert_key_writable(key)

    def test_every_rule_names_what_it_protects(self):
        """A pattern with no stated store is one nobody can check or retire."""
        for pattern, what in s3_targets.WRITE_ONCE_KEY_RULES:
            assert what and isinstance(what, str)
            assert pattern.pattern

    def test_the_reason_identifies_which_store(self):
        revision = s3_targets.write_once_reason(
            "config_revisions/default/000001.json.gz"
        )
        manifest = s3_targets.write_once_reason("d.pdf/runs/r/manifest.json")

        assert revision is not None and "revision" in revision
        assert manifest is not None and "manifest" in manifest
        assert s3_targets.write_once_reason("invoice.pdf") is None


class TestTheCombinedWriteCheck:
    def test_both_controls_are_applied(self):
        allowed = s3_targets.resolve_allowed_buckets(WIRED)

        # Wrong bucket, ordinary key.
        with pytest.raises(PermissionError):
            s3_targets.assert_write_target_allowed("elsewhere", "a.pdf", allowed)

        # Right bucket, write-once key.
        with pytest.raises(PermissionError):
            s3_targets.assert_write_target_allowed(
                "stack-config", "config_revisions/default/000001.json.gz", allowed
            )

    def test_a_legitimate_write_is_permitted(self):
        """The control that matters most: this is a live path the UI uses, so a rule
        that over-refuses breaks document upload."""
        s3_targets.assert_write_target_allowed(
            "stack-input",
            "lending/invoice.pdf",
            s3_targets.resolve_allowed_buckets(WIRED),
        )

    def test_the_bucket_is_checked_before_the_key(self):
        """A caller naming a foreign bucket learns nothing about our key layout."""
        with pytest.raises(PermissionError) as excinfo:
            s3_targets.assert_write_target_allowed(
                "elsewhere", "config_revisions/default/000001.json.gz", {"stack-input"}
            )

        assert "bucket" in str(excinfo.value)


class TestTheReadPathDoesNotGetTheKeyRule:
    def test_reading_a_write_once_object_is_not_refused_by_the_bucket_check(self):
        """The configuration UI reads revision bodies and the version viewer reads run
        manifests. Only writes consult the key rule."""
        s3_targets.assert_bucket_allowed(
            "stack-config", s3_targets.resolve_allowed_buckets(WIRED)
        )


class TestAnObjectNameIsOneKeySegment:
    @pytest.mark.parametrize("name", ["invoice.pdf", "Q3 report (final).pdf", "a.b.c"])
    def test_a_plain_file_name_is_accepted(self, name):
        s3_targets.assert_object_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "config_library/catalog.json",
            "versions/1/baseline/x.zip",
            "/abs.pdf",
            "dir\\file.pdf",
            ".",
            "..",
            "line\nbreak.pdf",
            "nul\x00.pdf",
            "",
            None,
        ],
    )
    def test_a_path_or_a_non_name_is_refused(self, name):
        with pytest.raises(ValueError):
            s3_targets.assert_object_name(name)


class TestARelativeKeyIsCanonical:
    @pytest.mark.parametrize(
        "key", ["a.pdf", "lending/2026/a.pdf", "doc.pdf/sections/1/result.json"]
    )
    def test_a_canonical_key_is_accepted(self, key):
        s3_targets.assert_relative_key(key)

    @pytest.mark.parametrize(
        "key",
        [
            "a/../b.pdf",
            "../b.pdf",
            "a/./b.pdf",
            "/a.pdf",
            "a//b.pdf",
            "a/",
            "a\\b.pdf",
            "a/\tb.pdf",
            "",
        ],
    )
    def test_a_non_canonical_key_is_refused(self, key):
        with pytest.raises(ValueError):
            s3_targets.assert_relative_key(key)


class TestAMediaTypeIsParsedNotPrefixMatched:
    @pytest.mark.parametrize(
        ("value", "parsed"),
        [
            ("application/pdf", "application/pdf"),
            ("Text/HTML; charset=utf-8", "text/html"),
            (" image/svg+xml ", "image/svg+xml"),
            (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        ],
    )
    def test_one_media_type_parses(self, value, parsed):
        assert s3_targets.media_type(value) == parsed

    @pytest.mark.parametrize(
        "value",
        ["text/html,", "text/html,text/plain", "text / html", "texthtml", "", None],
    )
    def test_a_near_miss_does_not_parse(self, value):
        """A browser sniffs a value it cannot parse, so these must read as
        "unknown" rather than as some type other than the blocked one."""
        assert s3_targets.media_type(value) is None


class TestAnOperationWritesOnlyItsOwnBuckets:
    def test_a_destination_of_the_operation_is_accepted(self):
        s3_targets.assert_destination_bucket(
            "stack-output", ("INPUT_BUCKET", "OUTPUT_BUCKET"), WIRED
        )

    def test_another_deployment_bucket_is_refused(self):
        """The Configuration bucket is ours, so the allow-list admits it; it is
        not a destination of a document upload, so this refuses it."""
        assert "stack-config" in s3_targets.resolve_allowed_buckets(WIRED)
        with pytest.raises(s3_targets.ResourceAccessDenied) as excinfo:
            s3_targets.assert_destination_bucket(
                "stack-config", ("INPUT_BUCKET", "OUTPUT_BUCKET"), WIRED
            )
        assert str(excinfo.value).startswith("Unauthorized")

    def test_an_unwired_destination_admits_nothing(self):
        with pytest.raises(PermissionError):
            s3_targets.assert_destination_bucket("", ("TEST_SET_BUCKET",), WIRED)


class TestRefusalsAreLogged:
    """Each refusal raises ``PermissionError`` and, given a logger, says why."""

    def test_an_empty_allow_list_refuses_and_logs_an_error(self):
        logger = mock.Mock()
        with pytest.raises(PermissionError, match="^Unauthorized"):
            s3_targets.assert_bucket_allowed("any-bucket", set(), logger=logger)
        logger.error.assert_called_once()

    def test_a_bucket_outside_the_allow_list_refuses_and_logs_a_warning(self):
        logger = mock.Mock()
        with pytest.raises(PermissionError, match="^Unauthorized"):
            s3_targets.assert_bucket_allowed("other", {"ours"}, logger=logger)
        logger.warning.assert_called_once()

    def test_a_write_that_names_a_prefix_is_refused(self):
        logger = mock.Mock()
        key = "uploads/${filename}"
        assert s3_targets.effective_key(key) == ("prefix", "uploads/")
        with pytest.raises(PermissionError, match="single object"):
            s3_targets.assert_key_writable(key, logger=logger)
        logger.warning.assert_called_once()

    @pytest.mark.parametrize(
        "key",
        [
            "config_revisions/profile-a/7.json",
            "doc.pdf/runs/run-1/manifest.json",
            "set-1/versions/2/baseline/doc.pdf/result.json",
        ],
    )
    def test_a_write_once_key_refusal_is_logged(self, key):
        logger = mock.Mock()
        with pytest.raises(PermissionError):
            s3_targets.assert_key_writable(key, logger=logger)
        logger.warning.assert_called_once()

    def test_a_bucket_this_operation_does_not_write_is_refused_and_logged(self):
        logger = mock.Mock()
        env = {"INPUT_BUCKET": "in", "OUTPUT_BUCKET": "out"}
        with pytest.raises(PermissionError):
            s3_targets.assert_destination_bucket(
                "out", ["INPUT_BUCKET"], env, logger=logger
            )
        logger.warning.assert_called_once()


class TestContentTypeHelpers:
    @pytest.mark.parametrize(
        "declared,expected",
        [
            ("application/pdf", "application/pdf"),
            ("text/plain; charset=UTF-8", "text/plain; charset=utf-8"),
            ("text/plain; boundary=x", "text/plain"),
            ("application/json; charset=utf-8", "application/json"),
            ("application/xml", s3_targets.GENERIC_BINARY_TYPE),
            ("image/svg+xml", s3_targets.GENERIC_BINARY_TYPE),
            ("text/html; charset=utf-8", s3_targets.GENERIC_BINARY_TYPE),
            ("not a type", s3_targets.GENERIC_BINARY_TYPE),
            (None, s3_targets.GENERIC_BINARY_TYPE),
        ],
    )
    def test_safe_content_type(self, declared, expected):
        assert s3_targets.safe_content_type(declared) == expected

    @pytest.mark.parametrize(
        "declared,disposition",
        [
            ("application/pdf", "inline"),
            ("image/png", "inline"),
            ("application/xml", "attachment"),
            ("text/html", "attachment"),
            (None, "attachment"),
        ],
    )
    def test_response_content_disposition(self, declared, disposition):
        assert s3_targets.response_content_disposition(declared) == disposition
        assert s3_targets.is_inline_safe(declared) is (disposition == "inline")
