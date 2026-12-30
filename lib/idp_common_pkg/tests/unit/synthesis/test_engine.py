# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for synthesis.engine adapter (seed_data Generator mocked)."""

import json
import sys
import types
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from idp_common.synthesis import engine, packet_io

pytestmark = pytest.mark.unit


class _FakeGeneratedDoc:
    """Stand-in for seed_data's GeneratedDoc (typed attrs + lazy .data)."""

    def __init__(self, pdf, data_json_path, success=True, augmented_path=None):
        self.success = success
        self.pdf_path = pdf
        self.augmented_path = augmented_path
        self.data_json_path = data_json_path

    @property
    def data(self):
        if not self.data_json_path:
            return None
        with open(self.data_json_path, encoding="utf-8") as fh:
            return json.load(fh)


class _FakeBatchResult:
    def __init__(self, docs):
        self.documents = docs

    @property
    def succeeded(self):
        return [d for d in self.documents if d.success]


def _install_fake_seed_data(monkeypatch, docs, captured=None):
    """Register a fake ``seed_data`` module exposing Generator + ModelConfig."""

    class _Generator:
        def __init__(self, **kwargs):
            if captured is not None:
                captured["init"] = kwargs

        def generate_batch(self, schema_dir, *, count, scenario, on_document=None):
            if captured is not None:
                captured["call"] = {
                    "schema_dir": schema_dir,
                    "count": count,
                    "scenario": scenario,
                }
            for i, d in enumerate(docs, start=1):
                if on_document:
                    on_document(i, len(docs), d)
            return _FakeBatchResult(docs)

    fake = types.ModuleType("seed_data")
    fake.Generator = _Generator
    fake.ModelConfig = lambda **kwargs: kwargs
    monkeypatch.setitem(sys.modules, "seed_data", fake)


def _write_schema_dir(tmp_path):
    schema_dir = tmp_path / "schema"
    schema_dir.mkdir()
    (schema_dir / "schema.json").write_text(
        json.dumps(
            {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": "Paystub",
                "type": "object",
                "properties": {"EmployeeName": {"type": "string"}},
            }
        )
    )
    return str(schema_dir)


def _make_generated_doc(tmp_path, idx, data):
    pdf = tmp_path / f"gen_{idx}.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    dj = tmp_path / f"gen_{idx}.json"
    dj.write_text(json.dumps(data))
    return _FakeGeneratedDoc(pdf=str(pdf), data_json_path=str(dj))


class TestEstimateCost:
    def test_scales_with_count_and_threshold(self):
        low = engine.estimate_cost(5, threshold=7)
        high = engine.estimate_cost(5, threshold=8)
        assert low["documents"] == 5
        assert high["estimated_usd_low"] > low["estimated_usd_low"]


class TestSynthesizeShaping:
    def test_shapes_batch_into_test_set_layout(self, tmp_path, monkeypatch):
        schema_dir = _write_schema_dir(tmp_path)
        out_dir = str(tmp_path / "out")

        docs = [
            _make_generated_doc(tmp_path, 1, {"EmployeeName": "Jane"}),
            _make_generated_doc(tmp_path, 2, {"EmployeeName": "John"}),
        ]

        captured = {}
        _install_fake_seed_data(monkeypatch, docs, captured)
        monkeypatch.setattr(engine, "_pdf_page_indices", lambda p: [0])

        job = engine.SynthesisJob(
            schema_dir=schema_dir, out_dir=out_dir, count=2, extra="diverse paystubs"
        )
        progress = []
        result = engine.synthesize(job, status_cb=lambda pct, msg: progress.append(pct))

        assert result.success
        assert result.docs_completed == 2
        assert progress and progress[-1] >= 90
        # job.extra is passed through as the generate_batch scenario.
        assert captured["call"]["scenario"] == "diverse paystubs"

        documents = packet_io.read_packet(result.packet_dir)
        assert len(documents) == 2
        section = documents[0].sections[0]
        assert section["document_class"]["type"] == "Paystub"
        assert "EmployeeName" in section["inference_result"]

    def test_no_successful_docs_returns_failure(self, tmp_path, monkeypatch):
        schema_dir = _write_schema_dir(tmp_path)
        failed = _FakeGeneratedDoc(pdf=None, data_json_path=None, success=False)
        _install_fake_seed_data(monkeypatch, [failed])

        job = engine.SynthesisJob(
            schema_dir=schema_dir, out_dir=str(tmp_path / "out"), count=1
        )
        result = engine.synthesize(job)
        assert not result.success
        assert result.docs_completed == 0

    def test_raises_when_generator_unavailable(self, tmp_path):
        with patch.object(
            engine, "generator_available", return_value=(False, "no mod")
        ):
            job = engine.SynthesisJob(
                schema_dir=_write_schema_dir(tmp_path), out_dir=str(tmp_path / "o")
            )
            with pytest.raises(RuntimeError):
                engine.synthesize(job)

    def test_a_generator_under_another_module_name_is_not_available(self, monkeypatch):
        """Only ``seed_data`` counts as the generator.

        ``synthesize`` imports ``Generator`` from ``seed_data`` by name, so a
        module with a ``Generator`` attribute importable under a different name
        (the pre-release ``doc_gen_agent``) must not make the probe report the
        generator available: the run would then raise ImportError mid-job.
        """
        legacy = types.ModuleType("doc_gen_agent")
        legacy.Generator = object
        monkeypatch.setitem(sys.modules, "doc_gen_agent", legacy)
        # None in sys.modules makes ``import seed_data`` raise ImportError.
        monkeypatch.setitem(sys.modules, "seed_data", None)

        available, reason = engine.generator_available()

        assert available is False
        assert "seed_data" in reason

    def test_seed_data_with_generator_is_available(self, monkeypatch):
        _install_fake_seed_data(monkeypatch, [])
        assert engine.generator_available() == (True, "")

    def test_generator_is_given_an_html_renderer(self, tmp_path, monkeypatch):
        """The adapter names SEED's PDF backend instead of taking SEED's default.

        In seed-data 0.0.7, ``seed_data.stages.document.HTML_RENDERERS`` is
        ``("xhtml2pdf", "weasyprint")``: those give the document-generator model a
        ``render_html_to_pdf`` tool, and any other backend (``"reportlab"``) gives
        it the strands ``shell`` tool instead. The fake ``Generator`` records the
        keyword arguments it is built with, so an omitted ``renderer`` fails here
        rather than silently following SEED's default.
        """
        seed_html_renderers = ("xhtml2pdf", "weasyprint")
        doc = _make_generated_doc(tmp_path, 1, {"EmployeeName": "Jane"})
        captured = {}
        _install_fake_seed_data(monkeypatch, [doc], captured)
        monkeypatch.setattr(engine, "_pdf_page_indices", lambda p: [0])

        job = engine.SynthesisJob(
            schema_dir=_write_schema_dir(tmp_path),
            out_dir=str(tmp_path / "out"),
            count=1,
        )
        assert engine.synthesize(job).success

        assert captured["init"].get("renderer") == "xhtml2pdf"
        assert captured["init"]["renderer"] in seed_html_renderers


def _install_fake_render_stack(monkeypatch, *, with_policy=True):
    """Fake ``seed_data.tools`` plus the slice of xhtml2pdf 0.2.28 SEED renders with.

    Shapes follow the real packages: seed-data 0.0.7 keeps its backends in
    ``seed_data.tools._HTML_RENDERERS`` (read by ``make_render_tool``), and
    xhtml2pdf 0.2.28 exposes ``pisa.CreatePDF(..., resource_policy=...)`` and
    ``xhtml2pdf.config.resources.ResourceAccessPolicy``, whose ``allow_remote``
    defaults to True. ``with_policy=False`` models a release before that module.
    """
    calls = []

    def _seed_original(html_path, pdf_path):
        calls.append(("seed", None))

    seed_tools = types.ModuleType("seed_data.tools")
    seed_tools._HTML_RENDERERS = {
        "xhtml2pdf": _seed_original,
        "weasyprint": _seed_original,
    }
    sys.modules["seed_data"].tools = seed_tools
    monkeypatch.setitem(sys.modules, "seed_data.tools", seed_tools)

    pisa = types.ModuleType("xhtml2pdf.pisa")

    def _create_pdf(src, dest=None, encoding=None, resource_policy=None):
        calls.append(("pisa", resource_policy))
        dest.write(b"%PDF-1.4 fake")
        return SimpleNamespace(err=0)

    pisa.CreatePDF = _create_pdf
    pkg = types.ModuleType("xhtml2pdf")
    pkg.pisa = pisa
    monkeypatch.setitem(sys.modules, "xhtml2pdf", pkg)
    monkeypatch.setitem(sys.modules, "xhtml2pdf.pisa", pisa)
    if with_policy:
        config = types.ModuleType("xhtml2pdf.config")
        resources = types.ModuleType("xhtml2pdf.config.resources")

        class ResourceAccessPolicy:
            def __init__(self, allow_remote=True, **kwargs):
                self.allow_remote = allow_remote

        resources.ResourceAccessPolicy = ResourceAccessPolicy
        config.resources = resources
        pkg.config = config
        monkeypatch.setitem(sys.modules, "xhtml2pdf.config", config)
        monkeypatch.setitem(sys.modules, "xhtml2pdf.config.resources", resources)
    else:
        monkeypatch.delitem(sys.modules, "xhtml2pdf.config", raising=False)
        monkeypatch.delitem(sys.modules, "xhtml2pdf.config.resources", raising=False)
    return seed_tools._HTML_RENDERERS, _seed_original, calls


class TestRenderFetchPolicy:
    def _run(self, tmp_path, monkeypatch, *, with_policy=True):
        doc = _make_generated_doc(tmp_path, 1, {"EmployeeName": "Jane"})
        _install_fake_seed_data(monkeypatch, [doc])
        stack = _install_fake_render_stack(monkeypatch, with_policy=with_policy)
        monkeypatch.setattr(engine, "_pdf_page_indices", lambda p: [0])
        job = engine.SynthesisJob(
            schema_dir=_write_schema_dir(tmp_path),
            out_dir=str(tmp_path / "out"),
            count=1,
        )
        assert engine.synthesize(job).success
        return stack

    def test_xhtml2pdf_backend_renders_with_remote_resources_refused(
        self, tmp_path, monkeypatch
    ):
        renderers, seed_original, calls = self._run(tmp_path, monkeypatch)
        assert renderers["xhtml2pdf"] is not seed_original

        html = tmp_path / "doc.html"
        html.write_text("<img src='https://remote.example/a.png'>", encoding="utf-8")
        renderers["xhtml2pdf"](str(html), str(tmp_path / "doc.pdf"))

        assert [kind for kind, _ in calls] == ["pisa"]
        assert calls[0][1].allow_remote is False
        assert (tmp_path / "doc.pdf").read_bytes().startswith(b"%PDF")
        # Only the backend the adapter names is replaced.
        assert renderers["weasyprint"] is seed_original

    def test_render_errors_still_raise(self, tmp_path, monkeypatch):
        """SEED's backend raises when xhtml2pdf reports errors; the replacement too."""
        renderers, _, _ = self._run(tmp_path, monkeypatch)
        pisa = sys.modules["xhtml2pdf.pisa"]
        monkeypatch.setattr(
            pisa, "CreatePDF", lambda src, **kwargs: SimpleNamespace(err=2)
        )
        html = tmp_path / "doc.html"
        html.write_text("<p>x</p>", encoding="utf-8")
        with pytest.raises(RuntimeError, match="2 error"):
            renderers["xhtml2pdf"](str(html), str(tmp_path / "doc.pdf"))

    def test_seed_renderer_is_left_alone_without_the_policy_module(
        self, tmp_path, monkeypatch, caplog
    ):
        with caplog.at_level("WARNING", logger=engine.logger.name):
            renderers, seed_original, _ = self._run(
                tmp_path, monkeypatch, with_policy=False
            )
        assert renderers["xhtml2pdf"] is seed_original
        assert "Render fetch policy not applied" in caplog.text


class TestDocumentClassFromSchemaDir:
    def test_reads_title(self, tmp_path):
        schema_dir = _write_schema_dir(tmp_path)
        assert engine._document_class_from_schema_dir(schema_dir) == "Paystub"

    def test_falls_back_to_document(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        assert engine._document_class_from_schema_dir(str(empty)) == "Document"


@pytest.mark.unit
class TestSynthesisUsage:
    """The generator reports per-document cost; nothing else persists it."""

    def _doc(self, inp, out, attempts, score=8):
        return SimpleNamespace(
            token_usage={
                "inputTokens": inp,
                "outputTokens": out,
                "totalTokens": inp + out,
            },
            execution_order=["node"] * attempts,
            score=score,
        )

    def test_accumulates_tokens_attempts_and_scores(self):
        usage = engine.SynthesisUsage()
        engine._accumulate_usage(usage, self._doc(1000, 200, 4, score=7))
        engine._accumulate_usage(usage, self._doc(1500, 300, 6, score=9))

        assert usage.input_tokens == 2500
        assert usage.output_tokens == 500
        assert usage.total_tokens == 3000
        # Attempts are the dominant cost variance: a rejected document re-renders.
        assert usage.attempts == 10
        assert usage.docs_measured == 2
        assert usage.as_dict()["meanScore"] == 8.0

    def test_a_renamed_generator_field_does_not_fail_the_run(self):
        """Usage is telemetry. The generator is third-party, so a shape change must
        degrade the estimate rather than break generation."""
        usage = engine.SynthesisUsage()
        engine._accumulate_usage(usage, SimpleNamespace())  # no token_usage at all
        engine._accumulate_usage(usage, object())

        assert usage.total_tokens == 0

    def test_as_dict_is_dynamodb_safe(self):
        """DynamoDB rejects float, so the persisted shape must not contain one."""
        usage = engine.SynthesisUsage()
        engine._accumulate_usage(usage, self._doc(10, 5, 1, score=7))
        engine._accumulate_usage(usage, self._doc(10, 5, 1, score=8))

        assert isinstance(usage.as_dict()["meanScore"], float)
        # ...which is why the writers coerce via _decimalize before put_item.
        assert all(
            not isinstance(v, float)
            for k, v in usage.as_dict().items()
            if k != "meanScore"
        )

    def test_no_scores_reports_none_not_zero(self):
        """A mean of nothing is unknown, not 0 — 0 would read as a failing set."""
        usage = engine.SynthesisUsage()
        engine._accumulate_usage(usage, self._doc(10, 5, 1, score=None))
        assert usage.as_dict()["meanScore"] is None


# ----- every SEED role is callable from the stack's Region -------------------


def _fake_registry(monkeypatch):
    """A ``seed_data`` with SEED 0.0.7's registry shape and role defaults."""
    models = {
        key: {"model_id": model_id, "max_tokens": 63999}
        for key, model_id in engine.SEED_DEFAULT_REGISTRY_IDS.items()
    }
    models["opus"] = {
        "model_id": "us.anthropic.claude-opus-4-6-v1",
        "max_tokens": 63999,
    }
    fields = {
        role: SimpleNamespace(default=key)
        for role, key in engine._SEED_ROLE_DEFAULTS.items()
    }
    fake = types.ModuleType("seed_data")
    fake.ModelConfig = SimpleNamespace(model_fields=fields)
    utils = types.ModuleType("seed_data.utils")
    utils.MODELS = models
    monkeypatch.setitem(sys.modules, "seed_data", fake)
    monkeypatch.setitem(sys.modules, "seed_data.utils", utils)
    return models


def _resolved(models, roles):
    return {role: models[key]["model_id"] for role, key in roles.items()}


@pytest.mark.parametrize("region", ["eu-central-1", "eu-west-1"])
def test_every_role_resolves_to_an_eu_profile_in_an_eu_region(monkeypatch, region):
    """The critic, augmentation and batch roles are not set from the job; left to
    SEED they call its ``us.`` registry ids, which an EU Region rejects."""
    models = _fake_registry(monkeypatch)
    roles = engine._seed_role_models("eu.anthropic.claude-sonnet-4-6", region)
    assert set(roles) == set(engine._SEED_ROLE_DEFAULTS)
    resolved = _resolved(models, roles)
    assert all(m.startswith("eu.") for m in resolved.values()), resolved
    assert resolved["critic"] == "eu.anthropic.claude-haiku-4-5-20251001-v1:0"


def test_a_regional_job_model_keeps_the_registry_output_budget(monkeypatch):
    """A raw id falls back to SEED's 8192 tokens, which truncates large documents."""
    models = _fake_registry(monkeypatch)
    roles = engine._seed_role_models("eu.anthropic.claude-sonnet-4-6", "eu-west-1")
    assert models[roles["data"]]["max_tokens"] == 63999
    assert models[roles["doc"]]["max_tokens"] == 63999


def test_a_us_region_uses_the_registry_keys_as_they_are(monkeypatch):
    models = _fake_registry(monkeypatch)
    roles = engine._seed_role_models("us.anthropic.claude-sonnet-4-6", "us-east-1")
    assert roles == {
        "data": "sonnet",
        "doc": "sonnet",
        "critic": "haiku",
        "aug": "sonnet",
        "batch": "sonnet",
    }
    assert set(models) == {"haiku", "sonnet", "opus"}


def test_an_unknown_job_model_is_passed_as_it_is(monkeypatch):
    _fake_registry(monkeypatch)
    roles = engine._seed_role_models("custom.model-x", "eu-west-1")
    assert roles["data"] == roles["doc"] == "custom.model-x"


def test_a_regional_profile_of_any_registry_model_keeps_its_budget(monkeypatch):
    """Not only the defaults' models: a job naming another Region's profile of a
    registry model is registered under a key that copies that entry."""
    models = _fake_registry(monkeypatch)
    roles = engine._seed_role_models("eu.anthropic.claude-opus-4-6-v1", "eu-west-1")
    assert models[roles["data"]] == {
        "model_id": "eu.anthropic.claude-opus-4-6-v1",
        "max_tokens": 63999,
    }


def test_the_pinned_seed_release_is_the_one_whose_registry_is_recorded():
    """``SEED_DEFAULT_REGISTRY_IDS`` was read from one ``seed-data`` release. A
    bump can repoint ``sonnet`` or ``haiku`` at a model with no translation, so
    a new pin fails here until that release's registry is read again."""
    import re as _re
    from pathlib import Path

    dockerfile = (
        Path(__file__).resolve().parents[5]
        / "feature-platform/idp-data-generator/agent-source/Dockerfile"
    ).read_text(encoding="utf-8")
    (pinned,) = _re.findall(r"seed-data(?:\[[^\]]*\])?==([0-9][^\"\s]*)", dockerfile)
    assert pinned == engine.SEED_DATA_VERSION


@pytest.mark.parametrize("region", ["eu-central-1", "eu-west-1"])
def test_every_recorded_registry_id_is_translated(region):
    """A registry id with no EU row would leave its role on a ``us.`` profile."""
    translated = engine._regional_registry_ids(region)
    for key, model_id in engine.SEED_DEFAULT_REGISTRY_IDS.items():
        assert translated.get(model_id, model_id).startswith("eu."), key


def test_an_untranslated_registry_id_is_logged(monkeypatch, caplog):
    models = _fake_registry(monkeypatch)
    models["haiku"] = {"model_id": "us.example.unknown-v1:0", "max_tokens": 63999}
    with caplog.at_level("WARNING"):
        roles = engine._seed_role_models(None, "eu-west-1")
    assert models[roles["critic"]]["model_id"] == "us.example.unknown-v1:0"
    assert "critic" in caplog.text and "us.example.unknown-v1:0" in caplog.text


def test_a_role_seed_does_not_declare_is_not_passed(monkeypatch):
    """``ModelConfig`` silently ignores an undeclared role, so passing one would
    read as a setting that took effect."""
    _fake_registry(monkeypatch)
    fields = sys.modules["seed_data"].ModelConfig.model_fields
    del fields["batch"]
    roles = engine._seed_role_models(None, "eu-west-1")
    assert "batch" not in roles
    assert {"data", "doc", "critic", "aug"} <= set(roles)


def test_undeclared_roles_leave_only_the_jobs_roles(monkeypatch):
    """With no readable declarations, the job's own roles are what is passed."""
    _fake_registry(monkeypatch)
    sys.modules["seed_data"].ModelConfig = SimpleNamespace()
    roles = engine._seed_role_models("us.anthropic.claude-sonnet-4-6", "eu-west-1")
    assert set(roles) == {"data", "doc"}


@pytest.fixture
def _no_region_env(monkeypatch):
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)


def test_the_jobs_region_wins(_no_region_env, monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    job = engine.SynthesisJob(schema_dir="s", out_dir="o", region="eu-west-1")
    assert engine._job_region(job) == "eu-west-1"


def test_without_a_region_variable_the_session_region_is_used(
    _no_region_env, monkeypatch
):
    """The AgentCore runtime need not carry ``AWS_REGION``."""
    import boto3

    monkeypatch.setattr(
        boto3, "Session", lambda *a, **k: SimpleNamespace(region_name="eu-central-1")
    )
    job = engine.SynthesisJob(schema_dir="s", out_dir="o")
    assert engine._job_region(job) == "eu-central-1"


def test_synthesize_translates_the_roles_for_the_jobs_region(
    _no_region_env, tmp_path, monkeypatch
):
    """End to end through ``synthesize``: with no Region variable set, the job's
    Region still reaches the roles SEED would otherwise run on ``us.``."""
    models = _fake_registry(monkeypatch)
    captured = {}

    class _Generator:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def generate_batch(self, *_a, **_k):
            return _FakeBatchResult([])

    fake = sys.modules["seed_data"]
    fake.Generator = _Generator
    monkeypatch.setattr(engine, "generator_available", lambda: (True, ""))
    monkeypatch.setattr(engine, "_raise_seed_node_timeout", lambda: None)
    monkeypatch.setattr(engine, "_render_without_remote_fetches", lambda: None)
    monkeypatch.setattr(fake, "ModelConfig", _ConfigWithFields(fake.ModelConfig))
    job = engine.SynthesisJob(
        schema_dir=_write_schema_dir(tmp_path),
        out_dir=str(tmp_path / "out"),
        model_id="eu.anthropic.claude-sonnet-4-6",
        region="eu-west-1",
    )
    engine.synthesize(job)
    resolved = {r: models[k]["model_id"] for r, k in captured["models"].items()}
    assert all(m.startswith("eu.") for m in resolved.values()), resolved


class _ConfigWithFields:
    """A ``ModelConfig`` stand-in that is both introspectable and callable."""

    def __init__(self, declared):
        self.model_fields = declared.model_fields

    def __call__(self, **kwargs):
        return kwargs


def test_seeds_session_calls_the_region_the_roles_were_translated_for(
    _no_region_env, tmp_path, monkeypatch
):
    """strands takes the session's Region before ``AWS_REGION``; a session with
    none would send ``eu.`` ids to its own default Region."""
    _fake_registry(monkeypatch)
    captured = {}

    class _Generator:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def generate_batch(self, *_a, **_k):
            return _FakeBatchResult([])

    fake = sys.modules["seed_data"]
    fake.Generator = _Generator
    monkeypatch.setattr(engine, "generator_available", lambda: (True, ""))
    monkeypatch.setattr(engine, "_raise_seed_node_timeout", lambda: None)
    monkeypatch.setattr(engine, "_render_without_remote_fetches", lambda: None)
    monkeypatch.setattr(fake, "ModelConfig", _ConfigWithFields(fake.ModelConfig))
    job = engine.SynthesisJob(
        schema_dir=_write_schema_dir(tmp_path),
        out_dir=str(tmp_path / "out"),
        region="eu-central-1",
    )
    engine.synthesize(job)
    assert captured["session"].region_name == "eu-central-1"


def test_a_role_seed_adds_is_translated_too(monkeypatch):
    """The roles are SEED's own: a role a release adds, which
    ``_SEED_ROLE_DEFAULTS`` does not name, still runs on a translated model."""
    models = _fake_registry(monkeypatch)
    fields = sys.modules["seed_data"].ModelConfig.model_fields
    fields["judge"] = SimpleNamespace(default="haiku")
    roles = engine._seed_role_models(None, "eu-west-1")
    assert models[roles["judge"]]["model_id"].startswith("eu.")


def test_a_role_with_no_default_is_left_to_seed_with_a_warning(monkeypatch, caplog):
    _fake_registry(monkeypatch)
    fields = sys.modules["seed_data"].ModelConfig.model_fields
    fields["judge"] = SimpleNamespace(default=None)
    with caplog.at_level("WARNING"):
        roles = engine._seed_role_models(None, "eu-west-1")
    assert "judge" not in roles
    assert "judge" in caplog.text


# --------------------------------------------------------------------------- #
# augraphy's Scribbles never downloads a font
# --------------------------------------------------------------------------- #


class _FakeScribbles:
    """Stand-in for augraphy.Scribbles: records what it was built with."""

    def __init__(
        self,
        scribbles_type="random",
        scribbles_text_font="random",
        scribbles_size_range=(400, 600),
        p=1,
    ):
        self.scribbles_type = scribbles_type
        self.scribbles_text_font = scribbles_text_font
        self.scribbles_size_range = scribbles_size_range


def _seed_augment(monkeypatch):
    seed = types.ModuleType("seed_data")
    augment = types.ModuleType("seed_data.augment")
    augment.AUGMENTATION_REGISTRY = {"Scribbles": _FakeScribbles, "Jpeg": object}
    seed.augment = augment
    monkeypatch.setitem(sys.modules, "seed_data", seed)
    monkeypatch.setitem(sys.modules, "seed_data.augment", augment)
    return augment.AUGMENTATION_REGISTRY


@pytest.fixture
def baked_fonts(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / "IndieFlower-Regular.ttf").write_bytes(b"a font")
    monkeypatch.setenv(engine.FONT_DIR_VARIABLE, str(fonts))
    return fonts


class TestScribblesFont:
    def test_a_model_supplied_font_url_is_replaced_by_the_baked_font(
        self, monkeypatch, baked_fonts
    ):
        registry = _seed_augment(monkeypatch)
        engine._scribbles_without_downloads()
        built = registry["Scribbles"](
            scribbles_type="text",
            scribbles_text_font="https://www.fontsquirrel.com/fonts/download/Jinky",
        )
        assert built.scribbles_text_font == str(baked_fonts)
        assert built.scribbles_type == "text"
        # Left out, the font is the baked one too, so "random" never downloads.
        assert registry["Scribbles"]().scribbles_text_font == str(baked_fonts)
        assert registry["Jpeg"] is object

    def test_the_guard_keeps_the_signature_seed_coerces_against(
        self, monkeypatch, baked_fonts
    ):
        import inspect

        registry = _seed_augment(monkeypatch)
        engine._scribbles_without_downloads()
        assert inspect.signature(registry["Scribbles"].__init__) == inspect.signature(
            _FakeScribbles.__init__
        )
        with pytest.raises(TypeError, match="keyword"):
            registry["Scribbles"]("text")
        # Applied once, however many batches run.
        guarded = registry["Scribbles"]
        engine._scribbles_without_downloads()
        assert registry["Scribbles"] is guarded

    def test_without_a_baked_font_text_scribbles_become_lines(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv(engine.FONT_DIR_VARIABLE, str(tmp_path / "missing"))
        registry = _seed_augment(monkeypatch)
        engine._scribbles_without_downloads()
        built = registry["Scribbles"](
            scribbles_type="text", scribbles_text_font="https://example.test/f.zip"
        )
        assert built.scribbles_type == "lines"
        assert built.scribbles_text_font == "random"  # never fetched: no text drawn

    def test_the_baked_font_defaults_to_fonts_under_the_working_directory(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv(engine.FONT_DIR_VARIABLE, raising=False)
        monkeypatch.chdir(tmp_path)
        assert engine.baked_font_dir() is None
        (tmp_path / "fonts").mkdir()
        (tmp_path / "fonts" / "a.ttf").write_bytes(b"x")
        assert engine.baked_font_dir() == str(tmp_path / "fonts")

    def test_no_augment_extra_or_another_shape_changes_nothing(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "seed_data.augment", None)
        engine._scribbles_without_downloads()
        seed = types.ModuleType("seed_data")
        augment = types.ModuleType("seed_data.augment")
        seed.augment = augment
        monkeypatch.setitem(sys.modules, "seed_data", seed)
        monkeypatch.setitem(sys.modules, "seed_data.augment", augment)
        engine._scribbles_without_downloads()
        assert not hasattr(augment, "AUGMENTATION_REGISTRY")

    def test_real_scribbles_draws_text_with_the_baked_font_and_fetches_nothing(
        self, tmp_path, monkeypatch
    ):
        """With augraphy installed: a URL the model supplies is never fetched."""
        augraphy = pytest.importorskip("augraphy")
        numpy = pytest.importorskip("numpy")
        requests = pytest.importorskip("requests")
        font = next(
            iter(__import__("matplotlib").font_manager.findSystemFonts(fontext="ttf")),
            None,
        )
        if font is None:
            pytest.skip("no TrueType font on this host to bake")
        fonts = tmp_path / "baked"
        fonts.mkdir()
        (fonts / "font.ttf").write_bytes(open(font, "rb").read())
        monkeypatch.setenv(engine.FONT_DIR_VARIABLE, str(fonts))
        monkeypatch.chdir(tmp_path)
        fetched = []
        monkeypatch.setattr(requests, "get", lambda *a, **k: fetched.append(a))
        seed = types.ModuleType("seed_data")
        augment = types.ModuleType("seed_data.augment")
        augment.AUGMENTATION_REGISTRY = {"Scribbles": augraphy.Scribbles}
        seed.augment = augment
        monkeypatch.setitem(sys.modules, "seed_data", seed)
        monkeypatch.setitem(sys.modules, "seed_data.augment", augment)
        engine._scribbles_without_downloads()
        scribbles = augment.AUGMENTATION_REGISTRY["Scribbles"](
            scribbles_type="text",
            scribbles_text_font="https://www.fontsquirrel.com/fonts/download/Jinky",
            p=1,
        )
        page = numpy.full((400, 400, 3), 255, dtype=numpy.uint8)
        out = scribbles(page, force=True)
        assert fetched == []
        assert (out != page).any()
