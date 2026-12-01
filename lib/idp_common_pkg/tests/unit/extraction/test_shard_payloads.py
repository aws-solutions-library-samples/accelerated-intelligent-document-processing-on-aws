# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for ExtractionService._build_shard_payloads (input sharding).

These exercise the service-level sharding/prompt-rendering path without Bedrock
or Strands (pure prompt construction), so they run as plain unit tests.
"""

import pytest

from idp_common.extraction.service import ExtractionService, SectionInfo

pytestmark = pytest.mark.unit

PROMPT = "Extract from:\n{DOCUMENT_TEXT}\nEnd."


def _service(max_batches: int = 4, budget: int = 5000) -> ExtractionService:
    cfg = {
        "extraction": {
            "task_prompt": PROMPT,
            "agentic": {
                "enabled": True,
                "max_concurrent_batches": max_batches,
                "shard_token_budget": budget,
            },
        },
        "classes": [
            {"$id": "Doc", "type": "object", "properties": {"x": {"type": "string"}}}
        ],
    }
    svc = ExtractionService(region="us-west-2", config=cfg)
    svc._class_label = "Doc"
    svc._class_schema = cfg["classes"][0]
    svc._attribute_descriptions = "x: a field"
    return svc


def _set_pages(svc: ExtractionService, page_texts: list[str]) -> None:
    svc._page_texts = page_texts
    svc._document_text = "\n".join(page_texts)
    svc._page_images = []


def _shard_text(payload) -> str:
    return "".join(c.get("text", "") for c in payload["content"])


def _png_bytes() -> bytes:
    """A 1x1 PNG — the image-attach path decodes page images with PIL."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buf, format="PNG")
    return buf.getvalue()


class TestBuildShardPayloads:
    def test_dense_pages_split_and_cover_all(self):
        svc = _service(max_batches=4, budget=5000)
        _set_pages(svc, [f"PAGE{i} " + ("w" * 12000) for i in range(6)])
        payloads = svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        assert len(payloads) == 4  # cap binds
        # contiguous full coverage
        prev = 0
        for p in payloads:
            assert p["page_start"] == prev
            prev = p["page_end"]
        assert prev == 6

    def test_header_context_only_on_later_shards(self):
        svc = _service(max_batches=4, budget=5000)
        _set_pages(svc, [f"PAGE{i} " + ("w" * 12000) for i in range(6)])
        payloads = svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        assert "DOCUMENT HEADER" not in _shard_text(payloads[0])
        assert all("DOCUMENT HEADER" in _shard_text(p) for p in payloads[1:])

    def test_restores_instance_state(self):
        svc = _service()
        pages = [f"PAGE{i} " + ("w" * 12000) for i in range(6)]
        _set_pages(svc, pages)
        svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        # _document_text / _page_images must be restored to the full section.
        assert svc._document_text == "\n".join(pages)
        assert svc._page_images == []

    def test_small_doc_returns_no_shards(self):
        # Light content that fits one budget -> single shard -> caller uses single pass.
        svc = _service(max_batches=4, budget=40000)
        _set_pages(svc, ["short page a", "short page b", "short page c"])
        payloads = svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        assert payloads == []

    def test_single_page_returns_no_shards(self):
        svc = _service()
        _set_pages(svc, ["only one page " + "w" * 100000])
        payloads = svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        assert payloads == []

    def test_page_markers_present_in_shard_text(self):
        svc = _service(max_batches=4, budget=5000)
        _set_pages(svc, [f"content{i} " + ("w" * 12000) for i in range(6)])
        payloads = svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=4
        )
        # Each shard's text uses 1-based PAGE markers for its own pages.
        first = _shard_text(payloads[0])
        assert "--- PAGE 1 ---" in first


class TestTableHeaderContext:
    """Header context prepended to later shards must include the table column
    header but DROP page-1 data rows (else the parser re-emits them -> dup)."""

    def test_truncates_at_markdown_separator(self):
        txt = (
            "# Statement\n\nAccount: X\n\n"
            "| RowID | Symbol |\n|-------|--------|\n"
            "| 1 | A |\n| 2 | B |\n| 3 | C |"
        )
        out = ExtractionService._table_header_context(txt)
        assert "| RowID | Symbol |" in out  # column header kept
        assert "|-------|--------|" in out  # separator kept
        assert "| 1 | A |" not in out  # data rows dropped
        assert "| 2 | B |" not in out

    def test_non_table_falls_back_to_line_cap(self):
        txt = "\n".join(f"line{i}" for i in range(50))
        out = ExtractionService._table_header_context(txt, max_lines=10)
        assert out.count("\n") == 9  # 10 lines
        assert "line0" in out and "line49" not in out

    def test_empty(self):
        assert ExtractionService._table_header_context("") == ""


PROMPT_WITH_IMAGE = "Extract from:\n{DOCUMENT_TEXT}\n{DOCUMENT_IMAGE}\nEnd."


def _table_page(page_index: int) -> str:
    """A page holding a parseable Markdown table with 40 data rows.

    Two such pages clear the pre-flight gate (>= 50 estimated table rows) and are
    dense enough to split into more than one shard.
    """
    rows = "\n".join(
        f"| {page_index}-{i} | Row {i} | {i * 10}.00 | {'w' * 200} |" for i in range(40)
    )
    return (
        "| RowID | Description | Amount | Notes |\n"
        "|-------|-------------|--------|-------|\n" + rows
    )


def _table_doc_service(lazy_images: bool = True) -> ExtractionService:
    """A service whose section is a 6-page Markdown-table document.

    Shared by the two shard-plan test classes below: this is the section that
    both makes `_build_agentic_shard_plan` shard (more than one payload) and
    makes its pre-flight table parse succeed, which is what the lazy_images
    decision and the pre-parsed guidance block both hang off.
    """
    cfg = {
        "extraction": {
            "task_prompt": PROMPT_WITH_IMAGE,
            "agentic": {
                "enabled": True,
                "max_concurrent_batches": 4,
                # A per-shard token budget, not a credential — Bandit's B105
                # matches on the "token" in the key name.
                "shard_token_budget": 5000,  # nosec B105
                "table_parsing": {
                    "enabled": True,
                    "lazy_images": lazy_images,
                },
            },
        },
        "classes": [
            {
                "$id": "Doc",
                "type": "object",
                "properties": {"x": {"type": "string"}},
            }
        ],
    }
    svc = ExtractionService(region="us-west-2", config=cfg)
    svc._class_label = "Doc"
    svc._class_schema = cfg["classes"][0]
    svc._attribute_descriptions = "x: a field"
    pages = [_table_page(p) for p in range(6)]
    svc._page_texts = pages
    svc._document_text = "\n".join(pages)
    # Real PNG bytes: the attach path decodes each page image with PIL.
    svc._page_images = [_png_bytes() for _ in range(6)]
    return svc


def _shard_plan(svc: ExtractionService) -> tuple[list, str | None]:
    """Build the shard plan for the 6-page table section; return payloads + CI."""
    section_info = SectionInfo(
        class_label="Doc",
        sorted_page_ids=[str(p + 1) for p in range(6)],
        page_indices=list(range(6)),
        output_bucket="b",
        output_key="k",
        output_uri="s3://b/k",
        start_page=1,
        end_page=6,
    )
    _, _, payloads, custom_instruction = svc._build_agentic_shard_plan(section_info)
    assert len(payloads) > 1, "test needs a genuinely sharded section"
    return payloads, custom_instruction


def _sent_shard_instruction(base_instruction: str | None) -> str:
    """Run `_run_shard_agent` for shard 2 of 3 (pages 3-5 of 6), Bedrock stubbed,
    and return the `custom_instruction` it actually sent.

    The plan hands every shard the SAME instruction; this is where each shard's
    own page range gets appended, so it is the only place the two halves of the
    wording can be checked together.
    """
    import asyncio
    from unittest.mock import AsyncMock, patch

    from pydantic import BaseModel

    from idp_common.extraction import agentic_idp

    class M(BaseModel):
        a: str | None = None

    fake = AsyncMock(return_value=(M(), {}))
    with patch.object(agentic_idp, "structured_output_async", fake):
        asyncio.run(
            agentic_idp._run_shard_agent(
                shard_index=1,
                total_shards=3,
                page_start=2,
                page_end=5,
                total_pages=6,
                model_id="m",
                data_format=M,
                shard_prompt="p",
                config=None,  # type: ignore[arg-type]
                context="Extraction",
                max_retries=1,
                connect_timeout=1.0,
                read_timeout=1.0,
                max_tokens=None,
                checkpoint_callback=None,
                base_custom_instruction=base_instruction,
            )
        )
    return fake.await_args.kwargs["custom_instruction"]


class TestShardPlanLazyImages:
    """The SHARDED agentic path must make the same lazy_images decision the
    single-pass path makes.

    It did not: `_build_agentic_shard_plan` never ran the pre-flight table parse
    and never consulted `table_parsing.lazy_images`, so every shard carried its
    page images on every agent turn. Sharding is the default for multi-page table
    documents, which is exactly where the shipped `lazy_images: true` default was
    supposed to save the tokens — so the optimization was dead where it mattered
    most, and no test noticed because the config-level tests only cover the knob's
    value (see TestLazyImagesConfig in test_tool_writeback.py).
    """

    @staticmethod
    def _plan(lazy_images: bool):
        return _shard_plan(_table_doc_service(lazy_images))[0]

    @staticmethod
    def _image_blocks(payload) -> int:
        return sum(1 for c in payload["content"] if "image" in c)

    def test_preflight_parse_suppresses_shard_images(self):
        payloads = self._plan(lazy_images=True)
        assert all(self._image_blocks(p) == 0 for p in payloads)

    def test_lazy_images_off_still_attaches_shard_images(self):
        payloads = self._plan(lazy_images=False)
        assert all(self._image_blocks(p) > 0 for p in payloads)

    def test_assessment_images_survive_suppression(self):
        # lazy_images governs the EXTRACTION prompt only. The in-shard assessment
        # pass reuses the page bytes regardless, so suppressing them for the agent
        # must not blind assessment.
        payloads = self._plan(lazy_images=True)
        assert all(p["assess_page_images"] for p in payloads)


class TestPreflightTableGuidanceBlock:
    """`_append_preflight_table_guidance` is the ONE home of the PRE-PARSED TABLE
    DATA block, shared by the single-pass and sharded agentic paths (#900).

    The literal below pins the block's exact wording, so a change to the
    instruction every table-parsing agent reads is a deliberate edit here rather
    than a side effect of a refactor: an A/B against the advanced-extraction
    study's numbers has to know which instruction it is measuring. It tells the
    agent to call parse_table with no table_text, because the tool parses the
    section text it was built with (create_parse_table_tool's source_text).
    """

    EXPECTED = (
        "\n\n**PRE-PARSED TABLE DATA AVAILABLE**:\n"
        "Found 2 table(s) with 30 total rows.\n"
        "Table columns: ['Date', 'Amount']\n\n"
        "PAGE MARKERS: The document text contains '--- PAGE N ---' "
        "markers between pages. When you are assigned a page range, "
        "extract ONLY your pages' values.\n\n"
        "EFFICIENT EXTRACTION WORKFLOW:\n"
        "1. Extract scalar fields from your pages' text\n"
        "2. Call parse_table with no table_text: it parses the document "
        "text you were given itself\n"
        "   Several tables were found: its result lists each one (index, "
        "columns, row_count). If only some belong in the array field, pass "
        "table_indices to name them.\n"
        "3. Call map_table_to_schema with column_mapping + static_fields\n"
        "   (merged rows are auto-split — no manual handling needed)\n"
        "4. Call finalize_table_extraction with table_array_field + "
        "scalar_fields\n\n"
        "finalize reads mapped rows from state — no JSON generation needed."
    )

    PREFLIGHT = {
        "status": "success",
        "table_count": 2,
        "tables": [{"row_count": 18}, {"row_count": 12}],
        "columns": ["Date", "Amount"],
    }

    def test_block_is_byte_identical_to_the_pinned_text(self):
        out = ExtractionService._append_preflight_table_guidance(None, self.PREFLIGHT)
        assert out == self.EXPECTED

    def test_appends_to_an_existing_instruction(self):
        # The single-pass path did `custom_instruction += block`; the shared
        # helper must keep that, leading blank line included.
        base = "**IMPORTANT - USE TABLE PARSING TOOL**"
        out = ExtractionService._append_preflight_table_guidance(base, self.PREFLIGHT)
        assert out == base + self.EXPECTED

    def test_reports_table_count_row_total_and_columns(self):
        out = ExtractionService._append_preflight_table_guidance(None, self.PREFLIGHT)
        assert out is not None
        assert "Found 2 table(s) with 30 total rows." in out
        assert "Table columns: ['Date', 'Amount']" in out

    def test_no_block_when_preflight_did_not_run(self):
        assert ExtractionService._append_preflight_table_guidance(None, None) is None
        assert (
            ExtractionService._append_preflight_table_guidance("base", None) == "base"
        )

    def test_no_block_when_preflight_failed(self):
        failed = {"status": "no_tables_found", "table_count": 0, "tables": []}
        assert ExtractionService._append_preflight_table_guidance(None, failed) is None
        assert (
            ExtractionService._append_preflight_table_guidance("base", failed) == "base"
        )

    def test_single_pass_gets_no_scope_note(self):
        # The scope note is for shard agents only. Its absence here is what the
        # byte-identity assertion above depends on; asserted separately so a
        # future default value for `scope_note=` fails on its own terms.
        out = ExtractionService._append_preflight_table_guidance(None, self.PREFLIGHT)
        assert out is not None
        assert "YOUR SCOPE" not in out

    def test_scope_note_sits_between_the_marker_rule_and_the_workflow(self):
        # The note qualifies the page-marker rule ("extract ONLY text between
        # markers for your pages"), so it has to follow that rule and precede the
        # workflow steps that tell the agent what to hand parse_table.
        out = ExtractionService._append_preflight_table_guidance(
            None, self.PREFLIGHT, scope_note="SCOPE-NOTE-MARKER"
        )
        assert out is not None
        assert (
            out.index("markers between pages")
            < out.index("SCOPE-NOTE-MARKER")
            < out.index("EFFICIENT EXTRACTION WORKFLOW")
        )
        # Everything else is untouched: the block with the note removed is the
        # single-pass block.
        assert out.replace("SCOPE-NOTE-MARKER\n\n", "") == self.EXPECTED


class TestShardPlanPreflightGuidance:
    """The SHARDED path's shard agents must receive the PRE-PARSED TABLE DATA
    block too (#900).

    They did not. `_build_agentic_shard_plan` built `custom_instruction` from
    `_build_table_parsing_guidance` alone, so shard agents got no row/column
    summary and no "finalize reads the rows from state" workflow — the guidance
    that stops an agent re-emitting every parsed row as output tokens. Sharding
    is the default for any multi-page table document, so the agents that most
    needed the block were the only ones not getting it. Uses the same
    table-document fixture as `TestShardPlanLazyImages` (the section that clears
    the pre-flight gate).
    """

    @staticmethod
    def _instruction() -> str | None:
        return _shard_plan(_table_doc_service())[1]

    def test_shard_instruction_carries_the_preflight_block(self):
        ci = self._instruction()
        assert ci and "**PRE-PARSED TABLE DATA AVAILABLE**" in ci
        # The four-step workflow, i.e. the part that keeps rows out of the output.
        assert "finalize reads mapped rows from state" in ci
        assert "--- PAGE N ---" in ci

    def test_block_reports_the_real_parse_result(self):
        import re

        ci = self._instruction()
        assert ci is not None
        m = re.search(r"Found (\d+) table\(s\) with (\d+) total rows\.", ci)
        assert m, ci
        # Real numbers from the deterministic parser, not placeholders. The gate
        # for pre-flight is >= 50 estimated rows, so the section must clear it.
        assert int(m.group(1)) >= 1
        assert int(m.group(2)) >= 50
        assert "Table columns: ['RowID', 'Description', 'Amount', 'Notes']" in ci

    def test_shard_instruction_carries_the_scope_note(self):
        # Two sentences of the shared block are wrong when a SHARD agent reads
        # them, so the sharded call site passes a scope note that corrects both.
        ci = self._instruction()
        assert ci is not None
        assert "YOUR SCOPE" in ci
        # (1) A shard's text is already only its pages, and parse_table parses
        # exactly that text -- header block included -- so the note tells the
        # agent not to supply any text of its own.
        assert "ALREADY contains only your assigned pages" in ci
        assert "parse_table parses exactly that text" in ci
        assert "Call it with no table_text" in ci
        # (2) The row/table totals are section-wide, not the shard's target.
        assert "for the WHOLE section" in ci
        assert "legitimately return fewer rows" in ci

    def test_scope_note_names_the_header_block_the_shards_actually_carry(self):
        # The note tells the agent to keep a specific marker; if
        # `_build_shard_payloads` ever renames it, the instruction would be
        # pointing at a string that no longer appears in the text. Pin both ends
        # against the same literal, taken from a real later shard.
        payloads, ci = _shard_plan(_table_doc_service())
        assert ci is not None
        header_marker = "--- DOCUMENT HEADER (page 1, for context only) ---"
        assert header_marker in _shard_text(payloads[1])
        assert header_marker in ci
        # ...and that block sits OUTSIDE the page markers, which is why an agent
        # obeying the unqualified marker rule would have discarded it.
        shard_text = _shard_text(payloads[1])
        assert shard_text.index(header_marker) < shard_text.index("--- PAGE ")

    def test_shard_agent_gets_the_scope_note_before_its_page_range(self):
        # Same division of labour as the block itself: the generic scope note
        # comes from the plan, the concrete "covering pages A-B of T" from
        # `_run_shard_agent` right after it.
        sent = _sent_shard_instruction(self._instruction())
        assert "YOUR SCOPE" in sent
        assert sent.index("YOUR SCOPE") < sent.index("covering pages 3-5 of 6")

    def test_no_block_when_table_parsing_is_disabled(self):
        # table_parsing.enabled: false -> no pre-flight parse -> nothing to
        # describe. The instruction must fall back to whatever
        # _build_table_parsing_guidance produced on its own.
        svc = _table_doc_service()
        svc.config.extraction.agentic.table_parsing.enabled = False
        _payloads, ci = _shard_plan(svc)
        assert "PRE-PARSED TABLE DATA AVAILABLE" not in (ci or "")

    def test_shard_agent_gets_the_block_and_its_own_page_range(self):
        # The plan returns ONE instruction for ALL shards, so the block's page
        # wording stays generic ("when you are assigned a page range"); the
        # concrete range is appended per shard downstream by
        # agentic_idp._run_shard_agent. Pin that division of labour end to end —
        # the block is only coherent because the assignment follows it.
        sent = _sent_shard_instruction(self._instruction())
        assert "**PRE-PARSED TABLE DATA AVAILABLE**" in sent
        assert "covering pages 3-5 of 6" in sent
        # Block first, page assignment after it.
        assert sent.index("PRE-PARSED TABLE DATA") < sent.index("covering pages 3-5")


class TestInProcessShardedScopeNote:
    """The OTHER sharded route needs the scope note too.

    There are two ways shard agents get built. `_build_agentic_shard_plan` serves
    the Step Functions runtime (`runtime: step_functions`, the shipped default);
    the in-process runtime instead shards inside `_invoke_extraction_model` and
    hands `concurrent_structured_output_async` the instruction that method already
    built — which is why in-process shard agents were the ones already receiving
    the PRE-PARSED TABLE DATA block before #900. They read the same two sentences
    from inside a shard, so they get the same correction.

    The single-agent path must NOT: it holds the whole section, and so does the
    escalation retry in `_validate_and_maybe_escalate`, which reuses the
    unmodified instruction.
    """

    @staticmethod
    def _captured(svc: ExtractionService) -> dict:
        from unittest.mock import patch

        from pydantic import BaseModel

        class M(BaseModel):
            x: str | None = None

        section_info = SectionInfo(
            class_label="Doc",
            sorted_page_ids=[str(p + 1) for p in range(6)],
            page_indices=list(range(6)),
            output_bucket="b",
            output_key="k",
            output_uri="s3://b/k",
            start_page=1,
            end_page=6,
        )
        content = svc._build_prompt_content(PROMPT_WITH_IMAGE, svc._page_images)
        captured: dict = {}

        def fake_concurrent(**kwargs):
            captured.update(kwargs)
            return M(x="a"), {"metering": {}}

        with patch(
            "idp_common.extraction.service.concurrent_structured_output_async",
            side_effect=fake_concurrent,
        ):
            svc._invoke_extraction_model(content, "system", section_info)
        assert captured, "the sharded in-process branch was never reached"
        return captured

    def test_in_process_shard_agents_get_the_scope_note(self):
        ci = self._captured(_table_doc_service())["custom_instruction"]
        assert "**PRE-PARSED TABLE DATA AVAILABLE**" in ci
        assert "YOUR SCOPE" in ci
        assert "for the WHOLE section" in ci

    def test_single_agent_path_keeps_the_unqualified_block(self):
        # max_concurrent_batches = 1 -> no sharding -> single agent over the whole
        # section, which gets the block WITHOUT the sharded scope note: its text
        # is the whole section, so the "your pages" qualification does not apply.
        from unittest.mock import patch

        from pydantic import BaseModel

        class M(BaseModel):
            x: str | None = None

        svc = _table_doc_service()
        svc.config.extraction.agentic.max_concurrent_batches = 1
        section_info = SectionInfo(
            class_label="Doc",
            sorted_page_ids=[str(p + 1) for p in range(6)],
            page_indices=list(range(6)),
            output_bucket="b",
            output_key="k",
            output_uri="s3://b/k",
            start_page=1,
            end_page=6,
        )
        content = svc._build_prompt_content(PROMPT_WITH_IMAGE, svc._page_images)
        captured: dict = {}

        def fake_single(**kwargs):
            captured.update(kwargs)
            return M(x="a"), {"metering": {}}

        with patch(
            "idp_common.extraction.service.structured_output",
            side_effect=fake_single,
        ):
            svc._invoke_extraction_model(content, "system", section_info)
        assert captured, "the single-agent branch was never reached"
        ci = captured["custom_instruction"]
        assert "**PRE-PARSED TABLE DATA AVAILABLE**" in ci
        assert "YOUR SCOPE" not in ci


CLASS_PROMPT_TEXT_ONLY = "CLASS-ONLY PROMPT, text only:\n{DOCUMENT_TEXT}\nEnd."
CLASS_PROMPT_WITH_IMAGE = "CLASS-ONLY PROMPT:\n{DOCUMENT_TEXT}\n{DOCUMENT_IMAGE}\nEnd."


def _with_class_prompt(svc: ExtractionService, prompt: str) -> ExtractionService:
    svc._class_schema = {
        **svc._class_schema,
        "x-aws-idp-extraction-task-prompt": prompt,
    }
    return svc


def _section_6p() -> SectionInfo:
    return SectionInfo(
        class_label="Doc",
        sorted_page_ids=[str(p + 1) for p in range(6)],
        page_indices=list(range(6)),
        output_bucket="b",
        output_key="k",
        output_uri="s3://b/k",
        start_page=1,
        end_page=6,
    )


def _image_blocks(payload) -> int:
    return sum(1 for c in payload["content"] if "image" in c)


class TestClassTaskPromptOnAgenticPaths:
    """A class's ``x-aws-idp-extraction-task-prompt`` must reach every agentic
    request, not only the single-pass content (#2301).

    Both sharded routes built each shard from the CONFIGURED prompt, so on the
    large sections that shard the class prompt was ignored entirely — including
    a prompt that leaves out ``{DOCUMENT_IMAGE}`` to keep a class text-only, whose
    shards still carried page images because the configured prompt asked for
    them. The single-pass branch had the smaller half of the same split: its
    content came from the class prompt, but the ``view_image`` page pool was
    decided from the configured one.

    ``lazy_images`` is off throughout so that an image-free shard can only be the
    class prompt's doing, not the pre-flight table parse's
    (``TestShardPlanLazyImages`` covers that knob).
    """

    def test_step_functions_shards_use_the_class_prompt(self):
        svc = _with_class_prompt(
            _table_doc_service(lazy_images=False), CLASS_PROMPT_TEXT_ONLY
        )
        payloads, _ = _shard_plan(svc)
        assert all("CLASS-ONLY PROMPT" in _shard_text(p) for p in payloads)
        assert all(_image_blocks(p) == 0 for p in payloads)

    def test_step_functions_shards_without_override_keep_configured_prompt(self):
        # Control: the same fixture with no override attaches images, so the
        # assertion above is about the override and not about the fixture.
        payloads, _ = _shard_plan(_table_doc_service(lazy_images=False))
        assert not any("CLASS-ONLY PROMPT" in _shard_text(p) for p in payloads)
        assert all(_image_blocks(p) > 0 for p in payloads)

    def test_in_process_shards_use_the_class_prompt(self):
        from unittest.mock import patch

        from pydantic import BaseModel

        class M(BaseModel):
            x: str | None = None

        svc = _with_class_prompt(
            _table_doc_service(lazy_images=False), CLASS_PROMPT_TEXT_ONLY
        )
        content = svc._build_prompt_content(CLASS_PROMPT_TEXT_ONLY, svc._page_images)
        captured: dict = {}

        def fake_concurrent(**kwargs):
            captured.update(kwargs)
            return M(x="a"), {"metering": {}}

        with patch(
            "idp_common.extraction.service.concurrent_structured_output_async",
            side_effect=fake_concurrent,
        ):
            svc._invoke_extraction_model(content, "system", _section_6p())
        payloads = captured.get("shard_payloads")
        assert payloads, "the sharded in-process branch was never reached"
        assert all("CLASS-ONLY PROMPT" in _shard_text(p) for p in payloads)
        assert all(_image_blocks(p) == 0 for p in payloads)

    @staticmethod
    def _single_pass_pool(svc: ExtractionService, prompt: str) -> list:
        from unittest.mock import patch

        from pydantic import BaseModel

        class M(BaseModel):
            x: str | None = None

        svc.config.extraction.agentic.max_concurrent_batches = 1
        content = svc._build_prompt_content(prompt, svc._page_images)
        captured: dict = {}

        def fake_single(**kwargs):
            captured.update(kwargs)
            return M(x="a"), {"metering": {}}

        with patch(
            "idp_common.extraction.service.structured_output",
            side_effect=fake_single,
        ):
            svc._invoke_extraction_model(content, "system", _section_6p())
        assert captured, "the single-agent branch was never reached"
        return captured["page_images"]

    def test_single_pass_text_only_class_gets_no_view_image_pool(self):
        svc = _with_class_prompt(
            _table_doc_service(lazy_images=False), CLASS_PROMPT_TEXT_ONLY
        )
        assert self._single_pass_pool(svc, CLASS_PROMPT_TEXT_ONLY) == []

    def test_single_pass_image_class_gets_a_pool_under_a_text_only_config(self):
        svc = _with_class_prompt(
            _table_doc_service(lazy_images=False), CLASS_PROMPT_WITH_IMAGE
        )
        svc.config.extraction.task_prompt = PROMPT  # configured prompt: no image
        assert self._single_pass_pool(svc, CLASS_PROMPT_WITH_IMAGE)


class TestClassPromptUnderIntegratedConfidence:
    """Under ``confidence.mode: integrated`` a class prompt replaces the
    confidence-bearing prompt, so one with no confidence instruction asks the
    agent for none, and unless the agent reports confidence anyway, the
    standalone Assessment step scores the class instead.
    That is logged as a warning naming the class, and only then: a class prompt
    that carries the instruction, or a class under ``separate`` mode, is silent.
    Without a class prompt, integrated mode keeps its confidence-bearing prompt.
    """

    WARNING = "carries no confidence-reporting instruction"

    @staticmethod
    def _svc(prompt: str, mode: str = "integrated") -> ExtractionService:
        svc = _with_class_prompt(_table_doc_service(lazy_images=False), prompt)
        svc.config.extraction.confidence.mode = mode
        return svc

    def test_warns_when_the_class_prompt_has_no_confidence_instruction(self, caplog):
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            _shard_plan(self._svc(CLASS_PROMPT_TEXT_ONLY))
        hits = [r for r in caplog.records if self.WARNING in r.getMessage()]
        assert hits and "'Doc'" in hits[0].getMessage()

    def test_silent_when_the_class_prompt_asks_for_confidence(self, caplog):
        prompt = (
            CLASS_PROMPT_TEXT_ONLY
            + "\n<confidence-assessment>...</confidence-assessment>"
        )
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            _shard_plan(self._svc(prompt))
        assert not any(self.WARNING in r.getMessage() for r in caplog.records)

    def test_no_class_prompt_keeps_the_integrated_prompt(self):
        svc = _table_doc_service(lazy_images=False)
        svc.config.extraction.confidence.mode = "integrated"
        svc.config.extraction.task_prompt_extraction_with_confidence = (
            "INTEGRATED PROMPT\n{DOCUMENT_TEXT}\n{DOCUMENT_IMAGE}"
        )
        assert svc._agentic_task_prompt().startswith("INTEGRATED PROMPT")

    def test_silent_under_a_strategy_whose_tool_carries_confidence(self, caplog):
        # single_shot / topk put the confidence fields in the primary tool's own
        # schema, so the class is scored inline whatever its prompt says.
        svc = self._svc(CLASS_PROMPT_TEXT_ONLY)
        svc.config.extraction.agentic.integrated_confidence_strategy = "single_shot"
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            _shard_plan(svc)
        assert not any(self.WARNING in r.getMessage() for r in caplog.records)

    @staticmethod
    def _confidence_stage(svc: ExtractionService) -> str:
        flow = svc._build_processing_flow({}, "agentic", False)
        return next(s["detail"] for s in flow["stages"] if s["key"] == "confidence")

    def test_no_inline_assessment_is_reported_as_a_separate_pass(self):
        svc = self._svc(CLASS_PROMPT_TEXT_ONLY)
        _shard_plan(svc)
        svc._record_class_prompt_confidence_fallback(None)
        assert "separate pass (downgraded: class prompt)" in self._confidence_stage(svc)
        md: dict = {}
        svc._build_extraction_issues(
            extracted_fields={"x": "a"}, metadata=md, section_id="s1"
        )
        assert md["confidence_mode_effective"] == "separate"
        assert "'Doc'" in md["confidence_mode_downgraded_reason"]

    def test_an_inline_assessment_keeps_the_integrated_report(self):
        # The agent can still call the offered tool unprompted; then confidence
        # WAS inline and the flow must say so.
        svc = self._svc(CLASS_PROMPT_TEXT_ONLY)
        _shard_plan(svc)
        svc._record_class_prompt_confidence_fallback({"x": {"confidence": 0.9}})
        assert self._confidence_stage(svc) == "integrated (inline with extraction)"

    def test_save_results_records_the_fallback(self):
        # A source assertion, because driving _save_results needs a full document
        # and S3 fixture: the recorder above is only reached through this call,
        # and the merged assessment it is given is the one explainability_info
        # is written from.
        import inspect

        src = inspect.getsource(ExtractionService._save_results)
        call = "self._record_class_prompt_confidence_fallback(merged_assessment)"
        assert call in src
        # The recorder's write flips _integrated_assessment_enabled() to False
        # for the rest of the section (the downgrade check memoizes), so it must
        # come after the method's last read of it. This pins the direct read in
        # _save_results only, not reads reached through the methods it calls.
        last_read = src.rfind("self._integrated_assessment_enabled()")
        assert last_read != -1, "the read this ordering is about has moved"
        assert src.index(call) > last_read

    def test_silent_under_separate_confidence(self, caplog):
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            _shard_plan(self._svc(CLASS_PROMPT_TEXT_ONLY, mode="separate"))
        assert not any(self.WARNING in r.getMessage() for r in caplog.records)


class TestAnalyzeSchemaMinItems:
    """minItems can arrive as a string after a config round-trip; the schema
    analysis must coerce it instead of raising TypeError on `min_items > 50`."""

    def test_string_min_items_does_not_raise(self):
        svc = _service()
        schema = {
            "properties": {
                "rows": {"type": "array", "minItems": "100", "description": "t"}
            }
        }
        result = svc._analyze_schema_for_table_requirements(schema)
        assert result["tool_usage_recommended"] is True

    def test_string_min_items_below_threshold(self):
        svc = _service()
        schema = {"properties": {"rows": {"type": "array", "minItems": "5"}}}
        result = svc._analyze_schema_for_table_requirements(schema)
        assert result["tool_usage_recommended"] is False

    def test_invalid_min_items_treated_as_zero(self):
        svc = _service()
        schema = {"properties": {"rows": {"type": "array", "minItems": "abc"}}}
        result = svc._analyze_schema_for_table_requirements(schema)
        assert result["tool_usage_recommended"] is False


LAMBDA_ARN = "arn:aws:lambda:us-west-2:111122223333:function:custom-prompt"
LAMBDA_WARNING = "custom prompt Lambda is not applied to sharded Advanced sections"


def _lambda_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING" and LAMBDA_WARNING in r.getMessage()
    ]


class TestCustomPromptLambdaOnShardedSections:
    """``extraction.custom_prompt_lambda_arn`` returns content for the whole
    section, so it cannot shape a sharded Advanced section, whose shards are each
    built from ``_agentic_task_prompt`` and their own pages. The Lambda is not
    called per shard (its contract is the whole document), so each sharded route
    warns once per section, naming it (#2311).

    The Step Functions route warns at plan time: ``_build_agentic_shard_plan`` is
    rebuilt by every shard Lambda and by the merge step, so a warning there would
    repeat once per shard.
    """

    @staticmethod
    def _sfn_service(monkeypatch, arn: str | None) -> ExtractionService:
        cfg = {
            "extraction": {
                "task_prompt": PROMPT,
                "custom_prompt_lambda_arn": arn,
                "agentic": {
                    "enabled": True,
                    "runtime": "step_functions",
                    "max_concurrent_batches": 4,
                    "shard_token_budget": 5000,  # nosec B105 - a token budget
                },
            },
            "classes": [
                {
                    "$id": "statement",
                    "type": "object",
                    "properties": {"Total": {"type": "string"}},
                }
            ],
        }
        svc = ExtractionService(region="us-west-2", config=cfg)
        # The I/O edges: page text and images would be read from S3, and the
        # custom prompt Lambda would be invoked. Count the Lambda calls.
        monkeypatch.setattr(
            svc,
            "_load_page_texts",
            lambda document, page_ids: {
                pid: f"PAGE{pid} " + "w" * 12000 for pid in page_ids
            },
        )
        monkeypatch.setattr(svc, "_load_document_images", lambda *a, **kw: [])
        svc.lambda_calls = []  # type: ignore[attr-defined]
        monkeypatch.setattr(
            svc,
            "_invoke_custom_prompt_lambda",
            lambda arn, payload: svc.lambda_calls.append(arn) or {},  # type: ignore[attr-defined]
        )
        return svc

    @staticmethod
    def _document():
        from idp_common.models import Document, Page, Section

        page_ids = [str(i) for i in range(1, 7)]
        return Document(
            id="doc.pdf",
            input_bucket="in",
            input_key="doc.pdf",
            output_bucket="out",
            num_pages=len(page_ids),
            pages={pid: Page(page_id=pid) for pid in page_ids},
            sections=[
                Section(section_id="7", classification="statement", page_ids=page_ids)
            ],
        )

    def test_step_functions_plan_warns_once_naming_the_section(
        self, monkeypatch, caplog
    ):
        svc = self._sfn_service(monkeypatch, LAMBDA_ARN)
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            plan = svc.plan_section_shards(self._document(), "7")
        assert plan["shard_mode"] is True and plan["num_shards"] > 1
        warnings = _lambda_warnings(caplog)
        assert len(warnings) == 1, warnings
        assert "section 7 (pages 1-6)" in warnings[0]
        assert "class 'statement'" in warnings[0]
        assert f"in {plan['num_shards']} shards" in warnings[0]
        # The plan step still invokes the Lambda once, while preparing the
        # section, and discards the result; the documentation says so.
        assert svc.lambda_calls == [LAMBDA_ARN]  # type: ignore[attr-defined]

    def test_step_functions_plan_is_silent_without_a_lambda(self, monkeypatch, caplog):
        svc = self._sfn_service(monkeypatch, None)
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            plan = svc.plan_section_shards(self._document(), "7")
        assert plan["shard_mode"] is True
        assert _lambda_warnings(caplog) == []

    def test_the_per_shard_plan_rebuild_does_not_warn(self, caplog):
        # What every shard Lambda and the merge step call; the warning belongs
        # to the plan step only, so it is logged once per section.
        svc = _table_doc_service(lazy_images=False)
        svc.config.extraction.custom_prompt_lambda_arn = LAMBDA_ARN
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            _shard_plan(svc)
        assert _lambda_warnings(caplog) == []

    @staticmethod
    def _run_in_process(svc: ExtractionService, *, sharded: bool) -> dict:
        from unittest.mock import patch

        from pydantic import BaseModel

        class M(BaseModel):
            x: str | None = None

        if not sharded:
            svc.config.extraction.agentic.max_concurrent_batches = 1
        content = svc._build_prompt_content(PROMPT_WITH_IMAGE, svc._page_images)
        captured: dict = {}

        def fake(**kwargs):
            captured.update(kwargs)
            return M(x="a"), {"metering": {}}

        target = (
            "concurrent_structured_output_async" if sharded else "structured_output"
        )
        with patch(f"idp_common.extraction.service.{target}", side_effect=fake):
            svc._invoke_extraction_model(content, "system", _section_6p())
        assert captured, f"the {target} branch was never reached"
        return captured

    def test_in_process_sharded_section_warns_once(self, caplog):
        svc = _table_doc_service(lazy_images=False)
        svc.config.extraction.custom_prompt_lambda_arn = LAMBDA_ARN
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            captured = self._run_in_process(svc, sharded=True)
        warnings = _lambda_warnings(caplog)
        assert len(warnings) == 1, warnings
        assert "pages 1-6" in warnings[0]
        assert "class 'Doc'" in warnings[0]
        assert f"in {len(captured['shard_payloads'])} shards" in warnings[0]

    def test_in_process_sharded_section_is_silent_without_a_lambda(self, caplog):
        svc = _table_doc_service(lazy_images=False)
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            self._run_in_process(svc, sharded=True)
        assert _lambda_warnings(caplog) == []

    def test_single_pass_section_does_not_warn(self, caplog):
        # Single-pass content is built by _build_extraction_content, which does
        # apply the Lambda.
        svc = _table_doc_service(lazy_images=False)
        svc.config.extraction.custom_prompt_lambda_arn = LAMBDA_ARN
        with caplog.at_level("WARNING", logger="idp_common.extraction.service"):
            self._run_in_process(svc, sharded=False)
        assert _lambda_warnings(caplog) == []
