# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Runtime-agnostic adapter to the SEED document generator (``seed-data``).

This module is the SINGLE seam between the accelerator and the standalone
generator. It is imported lazily (never from ``synthesis/__init__.py``) so that
schema authoring, the catalog and the bridge all work without the generator
installed.

Two responsibilities:

1. :func:`generator_available` - a cheap capability probe. The whole feature
   degrades by *capability*: only document generation needs the generator;
   schema authoring + config/test-set creation always work. Callers (the Quick
   Start Agent, the ``idp-cli bootstrap`` command, a ``bootstrapCapabilities``
   GraphQL field) check this first and fall back gracefully with install
   guidance rather than failing.

2. :func:`synthesize` - generate ``count`` labeled documents from a written
   ``schema_dir`` and report progress via an injected ``status_cb``. Because
   the host injects ``status_cb`` and this function imports the generator
   lazily, the exact same entrypoint runs in a container Lambda, an AgentCore
   Runtime, or locally.

The generator's import path / entrypoint is intentionally indirected through
``_import_generator`` so the packaging decision is isolated to one place. The
generator is the published ``seed-data`` package (module ``seed_data``); we call
its typed ``Generator`` facade (``seed_data.Generator.generate_batch``).
"""

from __future__ import annotations

import glob
import inspect
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from idp_common.regional_models import (
    AGENT_MODEL_ID,
    SONNET_4_6_MODEL_ID,
    regional_default,
    stack_region,
)

logger = logging.getLogger(__name__)

# Progress callback: (percent_complete: float 0-100, message: str) -> None
StatusCallback = Callable[[float, str], None]

# Install guidance surfaced when the generator is unavailable. Kept here so the
# CLI, the agent, and the GraphQL capability field all give the same message.
INSTALL_HINT = (
    "The synthetic document generator is not installed. Install it with "
    "`pip install seed-data`, or in a deployed stack set the "
    "`EnableConfigBootstrap` parameter to true (requires an AgentCore Runtime "
    "in a supported region). Schema authoring and config creation still work "
    "without it; you can also upload your own example documents to build a "
    "test set."
)


# The PDF backend SEED renders with, named here rather than left to SEED's
# default. SEED offers three: the two HTML backends ("xhtml2pdf", "weasyprint")
# give its document-generator model a render tool, while "reportlab" gives it a
# shell tool instead, so that it can run the Python script it writes. Naming the
# backend keeps the model's tool set fixed if SEED's default ever changes.
# xhtml2pdf is the one SEED documents as needing no system libraries.
SEED_RENDERER = "xhtml2pdf"


@dataclass
class SynthesisJob:
    """Inputs for one synthesis run. Runtime-agnostic (no AWS handles)."""

    schema_dir: str
    out_dir: str
    count: int = 3
    threshold: int = 7
    augment: bool = False
    extra: Optional[str] = None
    model_id: Optional[str] = None
    sample_pdfs: List[str] = field(default_factory=list)
    #: The Region the run's Bedrock calls must be callable from. When unset it is
    #: derived (see :func:`_job_region`).
    region: Optional[str] = None


@dataclass
class SynthesisUsage:
    """What one run actually consumed.

    Recorded because a cost or duration estimate is only as good as the runs it
    was calibrated on, and none of this is recoverable after the fact: the
    generator reports it per document and nothing else persists it.

    ``attempts`` counts pipeline node executions, which rise with the critic
    threshold — a document rejected and re-rendered costs another pass. That is
    the dominant source of cost variance between runs.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    attempts: int = 0
    docs_measured: int = 0
    scores: List[int] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "totalTokens": self.total_tokens,
            "attempts": self.attempts,
            "docsMeasured": self.docs_measured,
            "meanScore": (
                round(sum(self.scores) / len(self.scores), 2) if self.scores else None
            ),
        }


@dataclass
class SynthesisResult:
    """Outputs of a synthesis run."""

    success: bool
    packet_dir: Optional[str] = None
    docs_completed: int = 0
    docs_requested: int = 0
    error: Optional[str] = None
    usage: Optional[SynthesisUsage] = None


def _import_generator():
    """Import the SEED generator module, or raise ImportError.

    Indirected so the packaging mechanism is isolated. The generator is the
    published ``seed-data`` package (module ``seed_data``) and nothing else:
    :func:`synthesize` and the helpers beside it import ``seed_data`` by name,
    so a module importable under any other name could pass this probe and then
    fail mid-run.
    """
    import seed_data  # type: ignore  # noqa: F401

    # Require the typed Generator facade (seed-data >= 0.0.5). An older build
    # that only exposed run_batch would import fine but fail in synthesize(), so
    # treat a missing Generator as "not available" with actionable guidance.
    if not hasattr(seed_data, "Generator"):
        raise ImportError(
            "Installed generator lacks the 'Generator' API (needs seed-data >= 0.0.5)"
        )
    return seed_data


def generator_available() -> Tuple[bool, str]:
    """Return ``(available, reason)`` for the document generator.

    Cheap, side-effect-free import probe. ``reason`` is empty when available,
    otherwise a human-readable explanation (the import error) suitable for
    surfacing alongside :data:`INSTALL_HINT`.
    """
    try:
        _import_generator()
        return True, ""
    except ImportError as e:
        return False, str(e)
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("Unexpected error probing generator availability: %s", e)
        return False, str(e)


#: SEED's model roles in the pinned release, with the registry key each defaults
#: to (``seed_data.stages.base.ModelConfig``). The roles and their defaults are
#: read from SEED; a value here is used only for a declared role whose default
#: cannot be read.
_SEED_ROLE_DEFAULTS = {
    "data": "sonnet",
    "doc": "sonnet",
    "critic": "haiku",
    "aug": "sonnet",
    "batch": "sonnet",
}
#: The roles a job's own model replaces. The critic, augmentation and batch
#: roles keep SEED's defaults.
_JOB_MODEL_ROLES = ("data", "doc")

#: The ``seed-data`` release the data generator's image pins
#: (``feature-platform/idp-data-generator/agent-source/Dockerfile``), and the model
#: ids that release's registry gives the keys SEED's roles default to. Read from that
#: release's ``seed_data/model_registry.py``. ``_regional_registry_ids`` must
#: translate each of them, and ``tests/unit/synthesis/test_engine.py`` fails when
#: the Dockerfile pins another release, so a bump has to re-read the registry.
SEED_DATA_VERSION = "0.0.7"
SEED_DEFAULT_REGISTRY_IDS = {
    "sonnet": SONNET_4_6_MODEL_ID,
    "haiku": AGENT_MODEL_ID,
}

_GEO_PREFIX = re.compile(r"^(us|eu|ca|apac|jp|au|us-gov|global)\.")


def _base_model_id(model_id: str) -> str:
    return _GEO_PREFIX.sub("", model_id)


def _regional_registry_ids(region: str) -> Dict[str, str]:
    """SEED's default ``us.`` ids -> the id callable from ``region``.

    SEED's registry names only ``us.`` profiles, which an EU Region rejects, and
    the roles a job does not set run on them. Its default roles use Claude Haiku
    4.5 and Sonnet 4.6, the two ids translated here.
    """
    return {
        AGENT_MODEL_ID: regional_default(AGENT_MODEL_ID, region),
        SONNET_4_6_MODEL_ID: regional_default(SONNET_4_6_MODEL_ID, region),
    }


def _registered_key(models: Dict[str, Any], key: str, model_id: str) -> str:
    """A registry key for ``model_id`` that keeps ``key``'s output budget."""
    if models[key].get("model_id") == model_id:
        return key
    regional_key = f"{key}@{model_id}"
    models.setdefault(regional_key, {**models[key], "model_id": model_id})
    return regional_key


def _seed_role_defaults() -> Dict[str, str]:
    """Each role SEED's ``ModelConfig`` declares -> the registry key it defaults to.

    The roles are SEED's own, so a role a ``seed-data`` release adds is translated
    too. Only declared roles: ``ModelConfig`` silently ignores a role it does not
    declare, so passing one would look like a setting that took effect. A role
    whose default cannot be read takes ``_SEED_ROLE_DEFAULTS``' value, and a role
    with neither is left to SEED with a warning, because its model is then not
    translated. When the declarations cannot be read, no role is returned, and
    the caller passes only the job's own roles, which is what the engine passed
    before it set every role.
    """
    try:
        from seed_data import ModelConfig

        fields = ModelConfig.model_fields
    except Exception:
        return {}
    roles: Dict[str, str] = {}
    for role, field_info in fields.items():
        default = getattr(field_info, "default", None)
        if not isinstance(default, str):
            default = _SEED_ROLE_DEFAULTS.get(role)
        if default is None:
            logger.warning(
                "SEED role %s has no readable default model; it is left to SEED "
                "and its model is not translated for the Region",
                role,
            )
            continue
        roles[role] = default
    return roles


def _seed_role_models(model_id: Optional[str], region: str) -> Dict[str, str]:
    """``ModelConfig`` arguments for every SEED role, callable from ``region``.

    Each role gets a registry key, so it keeps the registry's output budget: a
    raw id falls back to SEED's 8192, which truncates large documents. A job's
    model that is not in the registry but is a Region's profile of a model that
    is (``eu.anthropic.claude-sonnet-4-6``) is registered under a key that copies
    that entry. Without SEED's registry, the job's model is passed as it is and
    the other roles are left to SEED. A role whose registry id has no
    translation is logged, because in a Region that needs one it will fail.
    """
    try:
        from seed_data.utils import MODELS
    except Exception:  # pragma: no cover - defensive
        return {role: model_id for role in _JOB_MODEL_ROLES} if model_id else {}

    translated = _regional_registry_ids(region)
    needs_translation = any(v != k for k, v in translated.items())
    roles: Dict[str, str] = {}
    for role, key in _seed_role_defaults().items():
        if key not in MODELS:
            continue
        current = MODELS[key].get("model_id", "")
        if needs_translation and current not in translated:
            logger.warning(
                "SEED role %s defaults to %s, which has no translation for %s; "
                "its Bedrock calls may be refused there",
                role,
                current,
                region,
            )
        roles[role] = _registered_key(MODELS, key, translated.get(current, current))
    if model_id:
        job_key = _seed_model_key(model_id)
        if job_key == model_id:
            base = _base_model_id(model_id)
            for key, entry in list(MODELS.items()):
                if "@" not in key and _base_model_id(entry.get("model_id", "")) == base:
                    job_key = _registered_key(MODELS, key, model_id)
                    break
        for role in _JOB_MODEL_ROLES:
            roles[role] = job_key
    return roles


def _job_region(job: "SynthesisJob") -> str:
    """The Region a run's model ids must be callable from.

    The job's own, else ``AWS_REGION`` / ``AWS_DEFAULT_REGION``, else the
    ``region`` of a shared config file, which is all ``boto3.Session`` adds.
    ``synthesize`` hands the result to SEED's session, so its Bedrock client calls
    the Region the roles were translated for.
    """
    if job.region:
        return job.region
    region = stack_region()
    if region:
        return region
    try:
        import boto3

        return boto3.Session().region_name or ""
    except Exception:  # pragma: no cover - defensive
        return ""


def _seed_model_key(model_id: str) -> str:
    """Map a raw Bedrock model ID back to its SEED registry key when known.

    SEED's registry keys carry a high per-model max_tokens (e.g. 63999); a raw
    model ID that isn't a key falls back to SEED's 8192 default, which truncates
    large documents (bank statements, long tables). Return the matching key so
    the model keeps its real output budget; pass unknown IDs through unchanged.
    """
    try:
        from seed_data.utils import MODELS

        for key, entry in MODELS.items():
            if entry.get("model_id") == model_id:
                return key
    except Exception:  # pragma: no cover - defensive
        pass
    return model_id


def _seed_node_timeout_s() -> int:
    """Per-stage timeout for the generation pipeline."""
    return int(os.environ.get("SEED_NODE_TIMEOUT_S", str(3 * 3600)))


def _seed_pipeline_timeout_s() -> int:
    """Whole-pipeline timeout, always strictly greater than the per-stage one.

    These two are easy to misorder, and the failure is silent: a pipeline timeout
    at or below the stage timeout means a stage can never use the budget it was
    given, so raising the stage timeout appears to do nothing. Held at twice the
    stage timeout unless overridden higher.
    """
    node_s = _seed_node_timeout_s()
    configured = int(os.environ.get("SEED_PIPELINE_TIMEOUT_S", str(2 * node_s)))
    return max(configured, node_s * 2)


def _render_without_remote_fetches() -> None:
    """Make SEED's xhtml2pdf render tool load only local and inline resources.

    SEED renders the HTML its document-generator model writes by calling
    ``pisa.CreatePDF`` with no access policy, and xhtml2pdf's default policy
    fetches public ``http(s)`` references (images, stylesheets, ``@import``,
    fonts) while the PDF renders. SEED's own configuration has no switch for
    that, so the backend in ``seed_data.tools._HTML_RENDERERS`` is replaced
    with one that passes ``ResourceAccessPolicy(allow_remote=False)``.
    ``data:`` URIs still load, and local reads keep xhtml2pdf's default
    confinement to the process's working directory, as SEED's own call did; a
    refused reference is logged by xhtml2pdf and left out of the PDF, and the
    render carries on.

    ``make_render_tool`` reads that dict each time it builds a document
    generator, so the replacement must happen before ``generate_batch``. If
    SEED or xhtml2pdf has changed shape, this logs a warning and leaves SEED's
    renderer in place rather than failing the run.
    """
    try:
        from seed_data import tools as seed_tools
        from xhtml2pdf import pisa
        from xhtml2pdf.config.resources import ResourceAccessPolicy
    except ImportError as e:
        logger.warning("Render fetch policy not applied: %s", e)
        return

    renderers = getattr(seed_tools, "_HTML_RENDERERS", None)
    if not isinstance(renderers, dict) or SEED_RENDERER not in renderers:
        logger.warning(
            "Render fetch policy not applied: seed_data.tools has no %r renderer",
            SEED_RENDERER,
        )
        return
    if getattr(renderers[SEED_RENDERER], "_local_resources_only", False):
        return

    def _render(html_path: str, pdf_path: str) -> None:
        policy = ResourceAccessPolicy(allow_remote=False)
        with (
            open(html_path, encoding="utf-8") as src,
            open(pdf_path, "wb") as dest,
        ):
            status = pisa.CreatePDF(
                src.read(), dest=dest, encoding="utf-8", resource_policy=policy
            )
        if status.err:
            raise RuntimeError(
                f"xhtml2pdf reported {status.err} error(s) while rendering"
            )

    setattr(_render, "_local_resources_only", True)
    renderers[SEED_RENDERER] = _render
    logger.info("SEED %s renderer loads local resources only", SEED_RENDERER)


#: The directory of the fonts augraphy's Scribbles draws text with. The generator
#: image bakes Indie Flower into ``/home/appuser/fonts`` and names it here; unset,
#: it is ``fonts/`` under the working directory, the one Scribbles itself checks.
FONT_DIR_VARIABLE = "IDP_SYNTHESIS_FONT_DIR"


def baked_font_dir() -> Optional[str]:
    """The absolute directory of the baked Scribbles fonts, or None without a ``.ttf``."""
    directory = os.environ.get(FONT_DIR_VARIABLE) or os.path.join(os.getcwd(), "fonts")
    directory = os.path.abspath(directory)
    return directory if glob.glob(os.path.join(directory, "*.ttf")) else None


def _scribbles_without_downloads() -> None:
    """Make augraphy's Scribbles draw text only with the baked font, never a download.

    SEED's augmentation tool builds each augraphy augmentation from the model's
    JSON (``seed_data.augment._build_augmentation`` over ``AUGMENTATION_REGISTRY``),
    so the model chooses Scribbles' ``scribbles_text_font``. Scribbles fetches any
    value that is not a local file or directory with ``requests.get``, and with
    ``"random"`` (its default) it downloads a font archive from Font Squirrel
    whenever ``fonts/*.ttf`` under the working directory is empty. SEED has no
    switch for either, so the registry's Scribbles is replaced with a subclass that
    sets ``scribbles_text_font`` to the baked font's directory whatever the model
    passed. The directory, not the ``.ttf`` file: given a file, Scribbles first
    deletes ``fonts/`` under the working directory, which is where the image bakes
    the font. Without a baked font, text scribbles are turned into line scribbles,
    which need no font. The subclass keeps Scribbles' signature, so SEED's
    parameter coercion reads the same defaults.

    SEED's registry is read each time the tool builds an augmentation, so the
    replacement must happen before ``generate_batch``. If SEED (or augraphy) has
    changed shape, this logs a warning and changes nothing.
    """
    try:
        from seed_data import augment as seed_augment
    except ImportError as e:
        # No augment extra: no augraphy, so nothing can draw scribbles.
        logger.info("Scribbles font guard not needed: %s", e)
        return
    registry = getattr(seed_augment, "AUGMENTATION_REGISTRY", None)
    if not isinstance(registry, dict) or "Scribbles" not in registry:
        logger.warning("Scribbles font guard not applied: seed_data.augment changed")
        return
    base = registry["Scribbles"]
    if getattr(base, "_baked_font_only", False):
        return
    font_dir = baked_font_dir()

    class _BakedFontScribbles(base):  # type: ignore[misc, valid-type]
        _baked_font_only = True

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            if args:
                raise TypeError("Scribbles is built with keyword arguments only")
            kwargs.pop("scribbles_text_font", None)
            if font_dir:
                kwargs["scribbles_text_font"] = font_dir
            else:
                kwargs["scribbles_type"] = "lines"
            super().__init__(**kwargs)

    try:
        setattr(
            _BakedFontScribbles.__init__,
            "__signature__",
            inspect.signature(base.__init__),
        )
    except (TypeError, ValueError):  # pragma: no cover - a C-level __init__
        pass
    _BakedFontScribbles.__name__ = base.__name__
    registry["Scribbles"] = _BakedFontScribbles
    logger.info(
        "Scribbles draws text with %s only",
        font_dir or "no font (line scribbles instead)",
    )


def _raise_seed_node_timeout() -> None:
    """Raise SEED's per-node timeout default (600s) for long high-quality runs.

    seed-data 0.0.6 added a hard per-node cap in ``build_pipeline_graph``
    (``node_timeout=600``) as a wedge safety net, but a 600s cap kills
    legitimately slow nodes (a 20-doc high-quality doc_loop can exceed it). The
    Generator API does not expose the knob, so adjust the function's default —
    ``batch.py`` holds a reference to the same function object, so this covers
    the fan-out path too. Our runtime watchdog (just under the ~8h AgentCore
    session ceiling) remains the terminal backstop. Skipped gracefully if SEED's
    signature changes.

    The default is 3h, not 1h. The cap applies per *stage*, and one stage renders
    a whole batch, so its cost scales with count x quality x augmentation rather
    than with a single document: a 49-document high-quality augmented run spent
    over an hour in doc_loop and was killed with every document lost. Prefer
    raising this over silently truncating a run. Tunable via
    SEED_NODE_TIMEOUT_S, which the generator extension exposes as a stack
    parameter.
    """
    timeout_s = _seed_node_timeout_s()
    try:
        from seed_data.stages.pipeline import build_pipeline_graph

        params = inspect.signature(build_pipeline_graph).parameters
        if "node_timeout" not in params:
            return
        if build_pipeline_graph.__kwdefaults__ and "node_timeout" in (
            build_pipeline_graph.__kwdefaults__ or {}
        ):
            build_pipeline_graph.__kwdefaults__["node_timeout"] = timeout_s
        logger.info("SEED per-node timeout set to %ds", timeout_s)
    except Exception:  # pragma: no cover - defensive
        logger.warning("Could not adjust SEED node_timeout", exc_info=True)


def synthesize(
    job: SynthesisJob, *, status_cb: Optional[StatusCallback] = None
) -> SynthesisResult:
    """Generate labeled documents for ``job``, reporting progress via ``status_cb``.

    Raises :class:`RuntimeError` (with :data:`INSTALL_HINT`) if the generator is
    not installed - callers should check :func:`generator_available` first and
    degrade gracefully rather than relying on this exception.

    Calls the SEED generator's ``Generator.generate_batch`` (diversity driven by
    ``job.extra`` as the scenario) and shapes the batch result into the IDP
    test-set ``input/`` + ``baseline/<pdf>/sections/<N>/result.json`` layout
    under ``job.out_dir``.
    """

    def _report(pct: float, msg: str) -> None:
        logger.info("synthesis %.0f%%: %s", pct, msg)
        if status_cb is not None:
            try:
                status_cb(pct, msg)
            except Exception:  # pragma: no cover - status is best-effort
                logger.debug("status_cb raised; ignoring", exc_info=True)

    available, reason = generator_available()
    if not available:
        raise RuntimeError(f"{INSTALL_HINT} (import error: {reason})")

    _report(5.0, f"Starting generation of {job.count} document(s)")

    from seed_data import Generator, ModelConfig

    batch_out = os.path.join(job.out_dir, "_batch")
    region = _job_region(job)
    model_kwargs = _seed_role_models(job.model_id, region)

    # Share one boto3 Session across SEED's concurrent workers. Without it SEED
    # creates a fresh Session per worker thread, which races botocore's
    # credential resolver under fan-out (NoCredentialsError in containers).
    import boto3

    _raise_seed_node_timeout()
    _render_without_remote_fetches()
    _scribbles_without_downloads()

    generator = Generator(
        models=ModelConfig(**model_kwargs),
        threshold=job.threshold,
        renderer=SEED_RENDERER,
        output_dir=batch_out,
        augment=job.augment,
        # The Region the roles were translated for, so SEED's Bedrock client
        # calls it: strands takes the session's Region before AWS_REGION.
        session=boto3.Session(region_name=region or None),
        timeout=_seed_pipeline_timeout_s(),
    )

    usage = SynthesisUsage()

    # SEED fires on_document(index, total, GeneratedDoc) as each result lands;
    # map it onto our 5-80% progress band and accumulate what the document cost.
    def _on_document(index: int, total: int, doc: Any) -> None:
        pct = 5.0 + 75.0 * (index / max(total, 1))
        _report(pct, f"Generated {index}/{total} document(s)")
        _accumulate_usage(usage, doc)

    result = generator.generate_batch(
        job.schema_dir,
        count=job.count,
        scenario=job.extra or "",
        on_document=_on_document,
    )

    documents = list(result.succeeded)
    succeeded = len(documents)
    _report(80.0, f"Generated {succeeded}/{job.count}; shaping into test-set layout")

    if succeeded == 0:
        return SynthesisResult(
            success=False,
            docs_completed=0,
            docs_requested=job.count,
            error="Generator produced no successful documents",
            # Failed runs still burned tokens; excluding them would bias any
            # estimate calibrated on this data toward optimism.
            usage=usage,
        )

    packet_dir = _shape_batch_to_packet(documents, job)
    _report(95.0, "Test-set packet layout written")
    logger.info(
        "synthesis usage: %s tokens over %s document(s), %s pipeline attempts",
        usage.total_tokens,
        usage.docs_measured,
        usage.attempts,
    )
    return SynthesisResult(
        success=True,
        packet_dir=packet_dir,
        docs_completed=succeeded,
        docs_requested=job.count,
        usage=usage,
    )


def _accumulate_usage(usage: SynthesisUsage, doc: Any) -> None:
    """Fold one GeneratedDoc's reported cost into the run total.

    Best-effort and defensive: the generator is a third-party package, so a
    renamed field must degrade the estimate rather than fail the run.
    """
    try:
        tokens = getattr(doc, "token_usage", None) or {}
        usage.input_tokens += int(tokens.get("inputTokens", 0) or 0)
        usage.output_tokens += int(tokens.get("outputTokens", 0) or 0)
        usage.total_tokens += int(tokens.get("totalTokens", 0) or 0)
        usage.attempts += len(getattr(doc, "execution_order", None) or [])
        score = getattr(doc, "score", None)
        if isinstance(score, int):
            usage.scores.append(score)
        usage.docs_measured += 1
    except Exception as e:  # noqa: BLE001 - usage is telemetry, never load-bearing
        logger.debug("Could not read usage from generated document: %s", e)


def _shape_batch_to_packet(documents: List[Any], job: SynthesisJob) -> str:
    import json
    import shutil

    doc_class = _document_class_from_schema_dir(job.schema_dir)
    packet_dir = job.out_dir
    input_dir = os.path.join(packet_dir, "input")
    os.makedirs(input_dir, exist_ok=True)

    for idx, doc in enumerate(documents, start=1):
        # doc is a seed_data GeneratedDoc: typed attrs, with .data lazily
        # loading the paired ground-truth label from data_json_path.
        src_pdf = doc.augmented_path or doc.pdf_path
        if not src_pdf or not os.path.isfile(src_pdf):
            continue
        pdf_name = f"doc_{idx:04d}.pdf"
        shutil.copyfile(src_pdf, os.path.join(input_dir, pdf_name))

        inference_result = doc.data or {}

        page_indices = _pdf_page_indices(os.path.join(input_dir, pdf_name))
        section = {
            "document_class": {"type": doc_class},
            "split_document": {"page_indices": page_indices},
            "inference_result": inference_result,
        }
        sect_dir = os.path.join(packet_dir, "baseline", pdf_name, "sections", "1")
        os.makedirs(sect_dir, exist_ok=True)
        with open(os.path.join(sect_dir, "result.json"), "w", encoding="utf-8") as fh:
            json.dump(section, fh, indent=2)

    return packet_dir


def _document_class_from_schema_dir(schema_dir: str) -> str:
    import glob
    import json

    json_files = glob.glob(os.path.join(schema_dir, "*.json"))
    if json_files:
        try:
            with open(json_files[0], "r", encoding="utf-8") as fh:
                schema = json.load(fh)
            return (
                schema.get("title")
                or schema.get("x-aws-idp-document-type")
                or schema.get("$id")
                or "Document"
            )
        except Exception:
            pass
    return "Document"


def _pdf_page_indices(pdf_path: str) -> List[int]:
    try:
        import fitz

        with fitz.open(pdf_path) as doc:
            return list(range(doc.page_count))
    except Exception:
        return [0]


def estimate_cost(count: int, threshold: int = 7) -> Dict[str, Any]:
    """Rough cost/time estimate for a batch, for UI confirmation prompts.

    Based on measured figures: ~7 min / ~$1.72 per doc at threshold 7; quality
    loops at higher thresholds can be far more expensive, so we widen the band.
    """
    per_doc_usd = 1.75 if threshold <= 7 else 4.0
    per_doc_min = 7.0 if threshold <= 7 else 12.0
    return {
        "documents": count,
        "estimated_usd_low": round(per_doc_usd * count, 2),
        "estimated_usd_high": round(per_doc_usd * count * 2.5, 2),
        "estimated_minutes_low": round(per_doc_min * count / max(1, min(count, 3)), 1),
        "estimated_minutes_high": round(per_doc_min * count, 1),
        "note": "Estimates; actual cost depends on document complexity and retries.",
    }
