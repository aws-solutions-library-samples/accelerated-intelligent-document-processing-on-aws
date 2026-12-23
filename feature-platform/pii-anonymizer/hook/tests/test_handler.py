# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the PII Anonymization preprocessing hook.

These pin the safety-critical behaviors WITHOUT invoking Bedrock/Textract or
the vendored redactor (redaction itself is exercised in integration/E2E):

- re-entrancy guard: a redacted copy the hook wrote is skipped (no loop), and a
  REDACTED marker in a name does not by itself exempt a document
- halt decision derives from mode (redacted_only -> halt, else continue)
- redacted copy is written to the Input bucket under the reserved prefix
  with the companion config-version stamped as S3 metadata
- an unsupported format stops the run in stop mode, and passes through with a
  warning in continue mode
- config precedence: mode/companion come from the document's config version
- caller-supplied attributes are carried onto the redacted copy by sidecar, or
  inline (by ``encode_for_upload``'s rule) when a sidecar cannot be used,
  best-effort with the outcome in the audit row, and a document without them
  is copied exactly as before
"""

import importlib
import io
import json
import logging
import os
import sys

import pytest

HOOK_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INPUT_BUCKET", "input-bkt")
    monkeypatch.setenv("WORKING_BUCKET", "working-bkt")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "ConfigTable")
    monkeypatch.setenv("REDACTED_SUFFIX", "(REDACTED)")
    sys.path.insert(0, HOOK_DIR)
    yield
    sys.path.remove(HOOK_DIR)
    sys.modules.pop("handler", None)


def _load():
    if "handler" in sys.modules:
        del sys.modules["handler"]
    return importlib.import_module("handler")


def _assert_skipped_without_redacting(mod, document, args=None):
    called = {"redact": False}
    mod._redact_to_scratch = lambda *a, **k: called.__setitem__("redact", True)  # type: ignore
    out = mod.lambda_handler(
        {"hookPoint": "preprocessing", "argsMap": args or {}, "document": document},
        None,
    )
    assert out["halt"] is False
    assert out["skipped"] is True
    assert "redacted copy" in out["reason"]
    assert called["redact"] is False


def test_a_copy_carrying_the_hooks_submission_source_is_skipped():
    # The redacted copy this hook wrote is recognised by the submission-source
    # metadata it stamps on it, whatever profile's hook arguments are in force
    # when it comes back, so no pairing of profiles can make it loop.
    mod = _load()
    _assert_skipped_without_redacting(
        mod,
        {
            "input_key": "foo(REDACTED).pdf",
            "id": "x",
            "config_version": "some_other_profile",
            "submission_source": "pii-anonymizer",
        },
        {"companion_config_version": "base__pii_target"},
    )


def test_an_older_copy_under_the_companion_profile_is_skipped():
    # A copy written before the hook stamped submission-source: processed under
    # the companion profile it was stamped with and named with the marker.
    mod = _load()
    _assert_skipped_without_redacting(
        mod,
        {
            "input_key": "foo(REDACTED).pdf",
            "id": "x",
            "config_version": "base__pii_target",
        },
        {"companion_config_version": "base__pii_target"},
    )


def test_the_guard_value_is_the_one_intake_treats_as_this_hooks():
    from idp_common.config.prefix_mappings import (
        INTERNAL_SUBMISSION_SOURCES,
        SUBMISSION_SOURCE_PII_ANONYMIZER,
    )

    mod = _load()
    assert mod._SUBMISSION_SOURCE == SUBMISSION_SOURCE_PII_ANONYMIZER
    assert mod._SUBMISSION_SOURCE in INTERNAL_SUBMISSION_SOURCES
    # The copy is written with a literal (so the repository's producer scan can
    # read it); the guard recognises the copy by the constant. They must agree.
    with open(os.path.join(HOOK_DIR, "handler.py"), encoding="utf-8") as handle:
        assert f'"submission-source": "{mod._SUBMISSION_SOURCE}"' in handle.read()


@pytest.mark.parametrize("mode", ["redactcopy_and_stop", "redactcopy_and_continue"])
def test_a_marker_in_the_name_does_not_exempt_an_upload(monkeypatch, mode):
    """The uploader chooses the name, so under the initiating profile a document
    named with the REDACTED marker is redacted like any other. This replaces a
    test that pinned the opposite: any name ending in the marker was skipped and
    processed unredacted, in either mode."""
    mod = _load()
    called = {}

    def _redact(doc, cfg, did):
        called["key"] = doc["input_key"]
        return _redaction_stub()

    monkeypatch.setattr(mod, "_redact_to_scratch", _redact)
    copies = {}
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: copies.update(kw) or {})
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": mode, "companion_config_version": "base__pii_target"},
            "document": {
                "input_key": "foo(REDACTED).pdf",
                "id": "foo(REDACTED).pdf",
                "config_version": "base__pii_stop",
            },
        },
        None,
    )
    assert called["key"] == "foo(REDACTED).pdf"
    assert "skipped" not in out
    assert out["halt"] is (mode == "redactcopy_and_stop")
    # The copy gets a second marker and the companion profile, so it is the
    # companion copy the guard skips when it comes back.
    assert copies["Key"] == "foo(REDACTED)(REDACTED).pdf"
    assert copies["Metadata"]["config-version"] == "base__pii_target"


def test_an_unmarked_document_under_the_companion_profile_is_redacted(monkeypatch):
    """When companion_config_version is unset it defaults to ``default``, so a
    hook registered on ``default`` runs under its own companion profile. The
    profile alone must not skip the originals there; the copy is told apart by
    the marker it also carries."""
    mod = _load()
    called = {}
    monkeypatch.setattr(
        mod,
        "_redact_to_scratch",
        lambda doc, cfg, did: (
            called.setdefault("key", doc["input_key"]) and _redaction_stub()
        ),
    )
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: {})
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": "redactcopy_and_stop"},
            "document": {
                "input_key": "a.pdf",
                "id": "a.pdf",
                "config_version": "default",
            },
        },
        None,
    )
    assert called["key"] == "a.pdf"
    assert out["halt"] is True and out["redactedKey"] == "a(REDACTED).pdf"


def test_missing_input_key_skips():
    mod = _load()
    out = mod.lambda_handler(
        {"hookPoint": "preprocessing", "document": {"id": "x"}}, None
    )
    assert out["halt"] is False and out["skipped"] is True


def _redaction_stub(**over):
    base = {
        "scratch_key": "pii_scratch/x/redacted_foo.txt",
        "out_ext": "pdf",
        "pii_count": 3,
        "replacements": 3,
        "mapping": None,
    }
    base.update(over)
    return base


def test_stop_mode_halts_and_writes_copy(monkeypatch):
    mod = _load()
    monkeypatch.setattr(
        mod, "_redact_to_scratch", lambda doc, cfg, did: _redaction_stub()
    )
    copies = {}
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: copies.update(kw) or {})
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {
                "mode": "redactcopy_and_stop",
                "companion_config_version": "base__pii_target",
            },
            "document": {
                "input_key": "foo.pdf",
                "id": "foo.pdf",
                "input_bucket": "input-bkt",
                "config_version": "base__pii_stop",
            },
        },
        None,
    )
    # halt=true signals the workflow's terminal path; the HOST tracker deletes
    # the original (race-free) — the hook does NOT delete.
    assert out["halt"] is True
    assert out["redactedKey"] == "foo(REDACTED).pdf"
    assert out["companionConfigVersion"] == "base__pii_target"
    assert copies["Bucket"] == "input-bkt"
    assert copies["Key"] == "foo(REDACTED).pdf"
    # `submission-source` is what exempts this copy from config prefix mappings
    # (idp_common.config.prefix_mappings). It is asserted here, in the same place as
    # the companion version, because the copy lands BESIDE the original: without it,
    # a mapping on the original's prefix governs the copy too, and a mapping in
    # `reject` mode refuses it — after which this mode's halt=true has already told
    # the host to delete the original. That combination loses the document outright,
    # so the exemption is a correctness property of this write and not a nicety.
    assert copies["Metadata"] == {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
    }


# ---------------------------------------------------------------------------
# Caller-supplied attributes (#1851): the redacted copy carries the original's
# ---------------------------------------------------------------------------
_ATTRS = {
    "account_id": "ACME-0042",
    "claim-ref": "c/1 — é",  # not inline-safe: a hyphen and non-ASCII
    "amount": 12.5,
    "count": 3,
    "flag": True,
    "tags": ["a", "b"],
}


def _run_with_attributes(
    monkeypatch, attributes, input_key="in/foo.pdf", put=None, audit=None
):
    mod = _load()
    monkeypatch.setattr(
        mod, "_redact_to_scratch", lambda doc, cfg, did: _redaction_stub()
    )
    if audit is not None:
        monkeypatch.setattr(mod, "_write_audit", audit.append)
    calls = []
    monkeypatch.setattr(
        mod._s3,
        "put_object",
        put or (lambda **kw: calls.append(("put", kw)) or {}),
    )
    monkeypatch.setattr(
        mod._s3, "copy_object", lambda **kw: calls.append(("copy", kw)) or {}
    )
    document = {
        "input_key": input_key,
        "id": input_key,
        "config_version": "base__pii_stop",
    }
    if attributes is not None:
        document["attributes"] = attributes
    mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"companion_config_version": "base__pii_target"},
            "document": document,
        },
        None,
    )
    return calls


def test_redacted_copy_carries_the_originals_attributes(monkeypatch):
    calls = _run_with_attributes(monkeypatch, _ATTRS)
    # The sidecar is written FIRST: the copy's arrival starts intake, which reads
    # the sidecar exactly once.
    assert [c[0] for c in calls] == ["put", "copy"]
    put, copy = calls[0][1], calls[1][1]
    assert put["Bucket"] == "input-bkt"
    assert put["Key"] == "in/foo(REDACTED).pdf.idp-attributes.json"
    # The role's Input-bucket PutObject grant is `*${RedactedSuffix}*`, so the
    # sidecar is writable only because its key carries the marker.
    assert "(REDACTED)" in put["Key"]
    assert json.loads(put["Body"].decode("utf-8")) == _ATTRS
    assert copy["Metadata"] == {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
        "idp-attributes-uri": "s3://input-bkt/in/foo(REDACTED).pdf.idp-attributes.json",
    }


def test_intake_reads_the_redacted_copys_attributes_back_unchanged(monkeypatch):
    """End to end against the library's own intake reader, not a restatement of it.

    This is what holds the hook's two spelled-out names (the metadata key and the
    sidecar suffix) equal to ``idp_common.document_attributes``: if either drifts,
    intake rejects the sidecar and the attributes come back empty.
    """
    from idp_common import document_attributes as da

    calls = _run_with_attributes(monkeypatch, _ATTRS)
    put, copy = calls[0][1], calls[1][1]

    class _FakeS3:
        def get_object(self, Bucket, Key, Range=None):
            assert (Bucket, Key) == (put["Bucket"], put["Key"])
            return {"Body": io.BytesIO(put["Body"])}

    intake = da.read_object_attributes(
        copy["Metadata"], copy["Bucket"], _FakeS3(), document_key=copy["Key"]
    )
    assert intake.dropped == []
    assert intake.attributes == _ATTRS


@pytest.mark.parametrize("attributes", [None, {}, "not-a-mapping"])
def test_a_document_without_attributes_gets_the_copy_it_always_did(
    monkeypatch, attributes
):
    calls = _run_with_attributes(monkeypatch, attributes)
    assert [c[0] for c in calls] == ["copy"]
    assert calls[0][1]["Metadata"] == {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
    }


def test_attribute_values_are_not_logged(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _run_with_attributes(monkeypatch, _ATTRS)
    assert "ACME-0042" not in caplog.text


def test_continue_mode_does_not_halt(monkeypatch):
    mod = _load()
    monkeypatch.setattr(
        mod, "_redact_to_scratch", lambda doc, cfg, did: _redaction_stub()
    )
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: {})
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {
                "mode": "redactcopy_and_continue",
                "companion_config_version": "base__pii_target",
            },
            "document": {
                "input_key": "a.pdf",
                "id": "a.pdf",
                "config_version": "base__pii_go",
            },
        },
        None,
    )
    assert out["halt"] is False
    assert out["redactedKey"] == "a(REDACTED).pdf"


def test_store_mapping_opt_in(monkeypatch):
    mod = _load()
    monkeypatch.setattr(
        mod,
        "_redact_to_scratch",
        lambda doc, cfg, did: _redaction_stub(mapping={"John Smith": "Jane Doe"}),
    )
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: {})
    stored = {}
    monkeypatch.setattr(
        mod,
        "_store_mapping",
        lambda did, ver, m: bool(stored.update({"m": m, "ver": ver}) or True),
    )
    # store_mapping=false -> not stored
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": "redactcopy_and_continue"},
            "document": {"input_key": "a.pdf", "id": "a.pdf", "config_version": "v1"},
        },
        None,
    )
    assert out["mappingStored"] is False
    assert stored == {}
    # store_mapping=true -> stored, keyed to the ORIGINAL's config version
    out2 = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": "redactcopy_and_continue", "store_mapping": "true"},
            "document": {"input_key": "b.pdf", "id": "b.pdf", "config_version": "v1"},
        },
        None,
    )
    assert out2["mappingStored"] is True
    assert stored["ver"] == "v1"
    assert stored["m"] == {"John Smith": "Jane Doe"}


def test_unsupported_format_stops_the_run_in_stop_mode(monkeypatch):
    """Stop mode processes only a redacted copy, so a document the hook cannot
    redact must not continue: the hook raises and the preset's onError=fail
    stops the run. This replaces a test that pinned the opposite (the original
    passed through unredacted with halt=false)."""
    mod = _load()
    monkeypatch.setattr(mod, "_redact_to_scratch", lambda doc, cfg, did: None)
    copies = {}
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: copies.update(kw) or {})
    with pytest.raises(RuntimeError) as err:
        mod.lambda_handler(
            {
                "hookPoint": "preprocessing",
                "argsMap": {"mode": "redactcopy_and_stop"},
                "document": {"input_key": "movie.mp3", "id": "m"},
            },
            None,
        )
    message = str(err.value)
    assert "movie.mp3" in message and ".mp3" in message
    assert "not processed" in message and "Supported:" in message
    assert copies == {}


def test_unknown_mode_with_an_unsupported_format_stops_the_run(monkeypatch):
    # An unrecognised mode resolves to stop mode, so it fails closed too.
    mod = _load()
    monkeypatch.setattr(mod, "_redact_to_scratch", lambda doc, cfg, did: None)
    with pytest.raises(RuntimeError, match=r"\.mp3"):
        mod.lambda_handler(
            {
                "hookPoint": "preprocessing",
                "argsMap": {"mode": "banana"},
                "document": {"input_key": "movie.mp3", "id": "m"},
            },
            None,
        )


def test_unsupported_format_passes_through_with_a_warning_in_continue_mode(
    monkeypatch, caplog
):
    # Continue mode processes the original by design; no redacted copy exists.
    mod = _load()
    monkeypatch.setattr(mod, "_redact_to_scratch", lambda doc, cfg, did: None)
    with caplog.at_level(logging.WARNING):
        out = mod.lambda_handler(
            {
                "hookPoint": "preprocessing",
                "argsMap": {"mode": "redactcopy_and_continue"},
                "document": {"input_key": "movie.mp3", "id": "m"},
            },
            None,
        )
    assert out["halt"] is False
    assert out["skipped"] is True
    assert "unsupported" in out["reason"]
    assert any(
        r.levelno == logging.WARNING and "No redacted copy" in r.getMessage()
        for r in caplog.records
    )


def test_missing_bucket_environment_stops_the_run_in_stop_mode(monkeypatch):
    monkeypatch.setenv("WORKING_BUCKET", "")
    mod = _load()
    with pytest.raises(RuntimeError, match="WORKING_BUCKET"):
        mod.lambda_handler(
            {
                "hookPoint": "preprocessing",
                "argsMap": {"mode": "redactcopy_and_stop"},
                "document": {"input_key": "a.pdf", "id": "a"},
            },
            None,
        )
    out = _load().lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": "redactcopy_and_continue"},
            "document": {"input_key": "a.pdf", "id": "a"},
        },
        None,
    )
    assert out["halt"] is False and out["skipped"] is True


def test_unknown_mode_defaults_to_stop(monkeypatch):
    mod = _load()
    monkeypatch.setattr(
        mod, "_redact_to_scratch", lambda doc, cfg, did: _redaction_stub()
    )
    monkeypatch.setattr(mod._s3, "copy_object", lambda **kw: {})
    out = mod.lambda_handler(
        {
            "hookPoint": "preprocessing",
            "argsMap": {"mode": "banana"},
            "document": {"input_key": "a.pdf", "id": "a.pdf", "config_version": "v1"},
        },
        None,
    )
    assert out["mode"] == mod._MODE_STOP
    assert out["halt"] is True


def test_build_pii_config_from_args():
    mod = _load()
    cfg = mod._build_pii_config({})
    # Default is Claude Haiku (large output budget for dense forms).
    assert cfg["model"]["provider"] == "anthropic"
    assert "haiku" in cfg["model"]["id"]
    assert cfg["redaction"]["mode"] == "synthetic"
    # Required hard-accessed blocks for the image path are always present.
    assert cfg["performance"]["dpi"] == 300
    assert "process_embedded_images" in cfg["processing"]
    # amazon inferred for a nova id; dpi + redaction from args
    cfg2 = mod._build_pii_config(
        {
            "model_id": "us.amazon.nova-lite-v1:0",
            "redaction_mode": "blackout",
            "detection_dpi": "150",
        }
    )
    assert cfg2["model"]["provider"] == "amazon"
    assert cfg2["redaction"]["mode"] == "blackout"
    assert cfg2["performance"]["dpi"] == 150


_HAIKU = "anthropic.claude-haiku-4-5-20251001-v1:0"


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", f"us.{_HAIKU}"),
        ("us-west-2", f"us.{_HAIKU}"),
        ("eu-central-1", f"eu.{_HAIKU}"),
        ("eu-west-1", f"eu.{_HAIKU}"),
        # The deploy-time swap leaves Haiku 4.5 alone in Canada: its us. profile
        # is callable there.
        ("ca-central-1", f"us.{_HAIKU}"),
    ],
)
def test_the_default_model_is_callable_from_the_region(monkeypatch, region, expected):
    monkeypatch.setenv("AWS_REGION", region)
    mod = _load()
    assert mod._build_pii_config({})["model"]["id"] == expected
    assert mod._build_pii_config({"model_id": ""})["model"]["id"] == expected


def test_the_default_model_reads_the_session_region(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-3")
    assert _load()._build_pii_config({})["model"]["id"] == f"eu.{_HAIKU}"


def test_a_configured_model_is_used_as_given(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    cfg = _load()._build_pii_config({"model_id": f"us.{_HAIKU}"})
    assert cfg["model"]["id"] == f"us.{_HAIKU}"


def test_redacted_input_key_deterministic():
    mod = _load()
    # Marker appended to the stem, beside the original (same folder).
    assert mod._redacted_input_key("sub/dir/doc.pdf") == "sub/dir/doc(REDACTED).pdf"
    assert mod._redacted_input_key("/leading.pdf") == "leading(REDACTED).pdf"


def test_redacted_input_key_rewrites_extension():
    """When the redaction output format differs, the copy key carries the real
    output extension so the host ingests it as the right type."""
    mod = _load()
    assert mod._redacted_input_key("w2.pdf", "txt") == "w2(REDACTED).txt"
    assert mod._redacted_input_key("a/b/scan.png", "png") == "a/b/scan(REDACTED).png"


def test_is_redacted_key_guard():
    mod = _load()
    assert mod._is_redacted_key("foo(REDACTED).pdf") is True
    assert mod._is_redacted_key("dir/bar(REDACTED).txt") is True
    assert mod._is_redacted_key("foo.pdf") is False
    # marker only counts when it's the stem suffix, not anywhere in the name
    assert mod._is_redacted_key("foo(REDACTED)extra.pdf") is False


def test_is_hook_written_copy_signals():
    mod = _load()
    copy = mod._is_hook_written_copy
    # The hook's own metadata is enough on its own, whatever the name or profile.
    assert copy({"submission_source": "pii-anonymizer"}, "foo.pdf", "t") is True
    # Any other submission source is not this hook's.
    assert copy({"submission_source": "test-studio"}, "foo.pdf", "t") is False
    # The fallback needs both the companion profile and the marker.
    assert copy({"config_version": "t"}, "foo(REDACTED).pdf", "t") is True
    assert copy({"config_version": "s"}, "foo(REDACTED).pdf", "t") is False
    assert copy({"config_version": "t"}, "foo.pdf", "t") is False
    assert copy({}, "foo(REDACTED).pdf", "t") is False


def test_a_failed_sidecar_write_still_writes_the_copy(monkeypatch, caplog):
    """The shipped posture is onError=fail, so a raise here would stop the document.

    Carrying attributes is best-effort: the copy is written without them.
    """

    def refuse(**_kw):
        raise RuntimeError("throttled")

    caplog.set_level(logging.WARNING)
    calls = _run_with_attributes(monkeypatch, _ATTRS, put=refuse)
    assert [c[0] for c in calls] == ["copy"]
    assert "idp-attributes-uri" not in calls[0][1]["Metadata"]
    assert "could not be written" in caplog.text
    assert "ACME-0042" not in caplog.text


def test_a_non_ascii_key_writes_the_copy_without_attributes(monkeypatch, caplog):
    """A set that does not fit inline needs a sidecar, and S3 user metadata is
    ASCII-only, so the URI naming it cannot be sent for this key. The copy must
    still be written, and the audit row must say the attributes were dropped."""
    caplog.set_level(logging.WARNING)
    audit = []
    calls = _run_with_attributes(
        monkeypatch, _ATTRS, input_key="in/résumé.pdf", audit=audit
    )
    assert [c[0] for c in calls] == ["copy"]
    assert calls[0][1]["Metadata"] == {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
    }
    assert [row["attributesCarried"] for row in audit] == ["dropped"]
    assert "not printable ASCII" in caplog.text
    assert "ACME-0042" not in caplog.text


# An attribute set intake accepts that also fits inline metadata: printable-ASCII
# string values and no hyphen in any key. Validated by the library below so the
# fixture cannot drift from what a real original carries.
_INLINE_ATTRS = {"account_id": "ACME-0042", "source": "portal"}


def _read_back(copy, put=None):
    """The copy's attributes as intake reads them, through the library's reader."""
    from idp_common import document_attributes as da

    class _FakeS3:
        def get_object(self, Bucket, Key, Range=None):
            assert put is not None, "intake read a sidecar the hook never wrote"
            assert (Bucket, Key) == (put["Bucket"], put["Key"])
            return {"Body": io.BytesIO(put["Body"])}

    return da.read_object_attributes(
        copy["Metadata"], copy["Bucket"], _FakeS3(), document_key=copy["Key"]
    )


def test_the_inline_fixture_is_a_set_intake_accepts():
    from idp_common import document_attributes as da

    assert da.validate_attributes(_INLINE_ATTRS) == _INLINE_ATTRS


def test_a_set_that_fits_inline_is_carried_inline_for_a_non_ascii_key(monkeypatch):
    """Inline metadata needs no sidecar URI, so a key that is not ASCII loses
    nothing: intake reads the same set back from the copy's own metadata."""
    audit = []
    calls = _run_with_attributes(
        monkeypatch, _INLINE_ATTRS, input_key="in/résumé.pdf", audit=audit
    )
    assert [c[0] for c in calls] == ["copy"]
    copy = calls[0][1]
    assert copy["Metadata"] == {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
        "idp-attr-account-id": "ACME-0042",
        "idp-attr-source": "portal",
    }
    intake = _read_back(copy)
    assert intake.dropped == []
    assert intake.attributes == _INLINE_ATTRS
    assert [row["attributesCarried"] for row in audit] == ["inline"]


def test_a_set_that_fits_inline_still_uses_the_sidecar_for_an_ascii_key(monkeypatch):
    """The sidecar stays the first route: it is byte-exact, and inline metadata
    is only the fallback for when a sidecar cannot be used."""
    audit = []
    calls = _run_with_attributes(monkeypatch, _INLINE_ATTRS, audit=audit)
    assert [c[0] for c in calls] == ["put", "copy"]
    put, copy = calls[0][1], calls[1][1]
    assert copy["Metadata"]["idp-attributes-uri"].endswith(put["Key"])
    assert not any(n.startswith("idp-attr-") for n in copy["Metadata"])
    assert _read_back(copy, put).attributes == _INLINE_ATTRS
    assert [row["attributesCarried"] for row in audit] == ["sidecar"]


def test_a_failed_sidecar_write_falls_back_to_inline(monkeypatch):
    def refuse(**_kw):
        raise RuntimeError("throttled")

    audit = []
    calls = _run_with_attributes(monkeypatch, _INLINE_ATTRS, put=refuse, audit=audit)
    assert [c[0] for c in calls] == ["copy"]
    copy = calls[0][1]
    assert "idp-attributes-uri" not in copy["Metadata"]
    assert _read_back(copy).attributes == _INLINE_ATTRS
    assert [row["attributesCarried"] for row in audit] == ["inline"]


def _boundary_set(limit_offset):
    """Valid attributes making the copy's metadata ``limit + limit_offset`` long.

    Three values, because one string is bounded well below S3's metadata limit.
    """
    from idp_common import document_attributes as da

    base = {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
    }
    keys = ("note1", "note2", "note3")
    used = sum(len(n) + len(v) for n, v in base.items())
    used += sum(len(da.METADATA_PREFIX + k) for k in keys)
    total = da.S3_METADATA_LIMIT_BYTES - used + limit_offset
    first = total // len(keys)
    lengths = [first, first, total - 2 * first]
    return da.validate_attributes({k: "x" * n for k, n in zip(keys, lengths)})


_ROUTE_CASES = [
    {"account_id": "ACME-0042"},
    _INLINE_ATTRS,
    {"claim-ref": "c1"},  # a hyphen in the key: inline would rename it
    {"name": "é"},  # non-ASCII value
    {"name": "tab\there"},  # not printable
    {"name": " padded "},  # leading/trailing whitespace is stripped in transit
    {"name": "two  spaces"},  # SigV4 signs the collapsed form: not guaranteed
    {"amount": 12.5},
    {"flag": True},
    {"tags": ["a", "b"]},
    _ATTRS,
]


@pytest.mark.parametrize("case", [*range(len(_ROUTE_CASES)), "at-limit", "over-limit"])
def test_the_inline_fallback_is_the_one_encode_for_upload_chooses(monkeypatch, case):
    """The hook does not import ``idp_common``, so its inline decision is a
    restatement; this holds it equal to the library's, including exactly at S3's
    metadata limit and one byte over it. A non-ASCII key rules the sidecar out,
    so the copy is inline exactly when ``encode_for_upload`` would inline, or,
    for a value whose whitespace the library refuses to inline, exactly when it
    would inline the set with that whitespace collapsed."""
    from idp_common import document_attributes as da

    if case == "at-limit":
        attributes = _boundary_set(0)
    elif case == "over-limit":
        attributes = _boundary_set(1)
    else:
        attributes = da.validate_attributes(_ROUTE_CASES[case])
    base = {
        "config-version": "base__pii_target",
        "submission-source": "pii-anonymizer",
    }
    expected_metadata, sidecar_body = da.encode_for_upload(attributes, base)

    audit = []
    calls = _run_with_attributes(
        monkeypatch, attributes, input_key="in/résumé.pdf", audit=audit
    )
    assert [c[0] for c in calls] == ["copy"]
    copy = calls[0][1]
    # Only printable values are trimmed; a tab or newline still rules inline out.
    collapsed = {
        k: (" ".join(v.split()) if isinstance(v, str) and v.isprintable() else v)
        for k, v in attributes.items()
    }
    trimmed_metadata, trimmed_sidecar = da.encode_for_upload(collapsed, base)
    if sidecar_body is None:
        assert copy["Metadata"] == expected_metadata
        assert audit[0]["attributesCarried"] == "inline"
    elif collapsed != attributes and trimmed_sidecar is None:
        assert copy["Metadata"] == trimmed_metadata
        assert audit[0]["attributesCarried"] == "inline-trimmed"
    else:
        assert copy["Metadata"] == base
        assert audit[0]["attributesCarried"] == "dropped"


_BASE = {"config-version": "base__pii_target", "submission-source": "pii-anonymizer"}


def test_no_sidecar_exact_values_go_inline_unchanged(monkeypatch, caplog):
    """Path 1 of 3: nothing to trim, so the set is inline as it is, silently."""
    caplog.set_level(logging.WARNING)
    audit = []
    attributes = {"account_id": "ACME 0042"}
    calls = _run_with_attributes(
        monkeypatch, attributes, input_key="in/résumé.pdf", audit=audit
    )
    assert calls[0][1]["Metadata"] == {**_BASE, "idp-attr-account-id": "ACME 0042"}
    assert [row["attributesCarried"] for row in audit] == ["inline"]
    assert "collapsed" not in caplog.text


def test_no_sidecar_padded_values_go_inline_trimmed(monkeypatch, caplog):
    """Path 2 of 3: a value a header cannot carry exactly is carried with its
    whitespace collapsed, rather than dropping the whole set (#2374); one warning
    names the affected keys and none of the values."""
    caplog.set_level(logging.WARNING)
    audit = []
    attributes = {
        "account_id": "  ACME-0042 ",
        "note": "two  spaces",
        "source": "portal",
    }
    calls = _run_with_attributes(
        monkeypatch, attributes, input_key="in/résumé.pdf", audit=audit
    )
    copy = calls[0][1]
    assert copy["Metadata"] == {
        **_BASE,
        "idp-attr-account-id": "ACME-0042",
        "idp-attr-note": "two spaces",
        "idp-attr-source": "portal",
    }
    assert _read_back(copy).attributes == {
        "account_id": "ACME-0042",
        "note": "two spaces",
        "source": "portal",
    }
    assert [row["attributesCarried"] for row in audit] == ["inline-trimmed"]
    warnings = [r for r in caplog.records if "collapsed" in r.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].levelno == logging.WARNING
    message = warnings[0].getMessage()
    assert "'account_id'" in message and "'note'" in message
    assert "'source'" not in message
    for value in ("ACME-0042", "two  spaces", "two spaces", "portal"):
        assert value not in message


def test_no_sidecar_the_size_is_the_trimmed_sets(monkeypatch):
    """A set over S3's limit as written but within it once trimmed is carried:
    the size that matters is what the copy's metadata holds."""
    audit = []
    attributes = dict(_boundary_set(0))
    attributes["note1"] = " " + attributes["note1"]
    calls = _run_with_attributes(
        monkeypatch, attributes, input_key="in/résumé.pdf", audit=audit
    )
    assert calls[0][1]["Metadata"] != _BASE
    assert [row["attributesCarried"] for row in audit] == ["inline-trimmed"]


def test_no_sidecar_a_set_too_large_for_inline_is_still_dropped(monkeypatch):
    """Path 3 of 3: trimming does not help a set that does not fit at all."""
    audit = []
    attributes = dict(_boundary_set(1))
    attributes["note1"] = " " + attributes["note1"]
    calls = _run_with_attributes(
        monkeypatch, attributes, input_key="in/résumé.pdf", audit=audit
    )
    assert calls[0][1]["Metadata"] == _BASE
    assert [row["attributesCarried"] for row in audit] == ["dropped"]


def test_the_route_cases_exercise_both_routes_and_the_limit():
    """Non-vacuity for the parametrisation above: the cases must reach both of
    ``encode_for_upload``'s outcomes, and the boundary pair must straddle it."""
    from idp_common import document_attributes as da

    base = {"config-version": "base__pii_target", "submission-source": "pii-anonymizer"}
    routes = {
        da.encode_for_upload(da.validate_attributes(a), base)[1] is None
        for a in _ROUTE_CASES
    }
    assert routes == {True, False}
    at, over = (da.encode_for_upload(_boundary_set(o), base)[1] for o in (0, 1))
    assert at is None and over is not None


def test_the_inline_names_match_the_library():
    from idp_common import document_attributes as da

    mod = _load()
    assert mod._ATTRIBUTES_INLINE_PREFIX == da.METADATA_PREFIX
    assert mod._ATTRIBUTES_URI_METADATA_KEY == da.SIDECAR_URI_METADATA_KEY
    assert mod._ATTRIBUTES_SIDECAR_SUFFIX == da.SIDECAR_SUFFIX
    assert mod._S3_METADATA_LIMIT_BYTES == da.S3_METADATA_LIMIT_BYTES


@pytest.mark.parametrize(
    ("attributes", "put_fails", "expected"),
    [
        (None, False, "none"),
        (_ATTRS, False, "sidecar"),
        (_ATTRS, True, "dropped"),
    ],
)
def test_the_audit_row_records_how_attributes_were_carried(
    monkeypatch, attributes, put_fails, expected
):
    def refuse(**_kw):
        raise RuntimeError("throttled")

    audit = []
    _run_with_attributes(
        monkeypatch, attributes, put=refuse if put_fails else None, audit=audit
    )
    assert [row["attributesCarried"] for row in audit] == [expected]
    # The outcome only, never a value.
    assert "ACME-0042" not in json.dumps(audit, default=str)
