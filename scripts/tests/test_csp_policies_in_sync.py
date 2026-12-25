# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The two hosting modes ship the SAME Content-Security-Policy.

The SPA is served either by CloudFront (``WebUIHosting=CloudFront``) or straight
off the REST API as an S3 proxy (``WebUIHosting=APIGateway`` — mandatory for
GovCloud, usual for private-network deployments). Only the CloudFront path can
carry a ``ResponseHeadersPolicy``, so the API Gateway path sets the same header
per-method instead, which means the policy exists **twice** in two different
templates:

* ``template.yaml`` -> ``SecurityHeadersPolicy`` (CloudFront)
* ``nested/api-resolvers/template.yaml`` -> ``Mappings.WebUiSecurity`` (consumed by
  ``WebUIRootMethod`` and ``WebUIProxyMethod``)

Both copies carry a comment telling the next editor to update the other one, and a
comment is not a mechanism: the whole reason APIGateway mode ran with *no* CSP for
several releases (threat UI.T07) is that a security control attached to one hosting
mode is invisible from the other. Divergence here does not fail a build, does not
fail cfn-lint, and does not show up in any deploy test that only exercises the
default (CloudFront) mode — it shows up as a GovCloud deployment quietly missing a
directive the commercial one has.

``frame-ancestors`` is the one directive allowed to differ, and it is asserted
rather than skipped: CloudFront sends ``X-Frame-Options: SAMEORIGIN`` and the API
Gateway methods send ``DENY``, so the CSPs say ``'self'`` and ``'none'``
respectively. A CSP ``frame-ancestors`` *overrides* ``X-Frame-Options`` wherever
both are understood, so copying one mode's value into the other would silently
change that mode's framing rule.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT_TEMPLATE = REPO_ROOT / "template.yaml"
API_TEMPLATE = REPO_ROOT / "nested/api-resolvers/template.yaml"

#: Directive -> (CloudFront value, APIGateway value) for every directive the two
#: policies are allowed to disagree on. See the module docstring.
PERMITTED_DIFFERENCES = {"frame-ancestors": ("'self'", "'none'")}


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag_to_python(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{tag_suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{tag_suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag_to_python)


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(), Loader=_CfnLoader) or {}


def _cloudfront_policy() -> str:
    resources = _load(ROOT_TEMPLATE)["Resources"]
    config = resources["SecurityHeadersPolicy"]["Properties"][
        "ResponseHeadersPolicyConfig"
    ]
    return config["SecurityHeadersConfig"]["ContentSecurityPolicy"][
        "ContentSecurityPolicy"
    ]


def _api_gateway_policy() -> str:
    """The mapping value, with the API Gateway static-value quotes stripped.

    An API Gateway response-parameter static value is wrapped in a pair of single
    quotes, which the service strips before emitting the header. The CSP keywords
    inside it carry their own single quotes, so only the outer pair comes off.
    """
    raw = _load(API_TEMPLATE)["Mappings"]["WebUiSecurity"]["ContentSecurityPolicy"][
        "Value"
    ]
    assert raw.startswith("'") and raw.endswith("'"), (
        "the WebUiSecurity mapping value must keep the outer single quotes that make "
        f"it an API Gateway *static* value, not a mapping expression; got: {raw[:40]}"
    )
    return raw[1:-1]


def _directive_list(policy: str) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for chunk in policy.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        # Directive names are case-insensitive and end at any ASCII whitespace,
        # which is how browsers read them.
        name, *rest = re.split(r"[\t\n\f\r ]+", chunk, maxsplit=1)
        sources = rest[0] if rest else ""
        parsed.append((name.lower(), re.sub(r"\s+", " ", sources).strip()))
    return parsed


def _directives(policy: str) -> dict[str, str]:
    """Directive -> sources, keeping the FIRST occurrence.

    Browsers enforce the first occurrence of a directive and ignore later ones, so
    a dict built by overwriting would validate a value the browser never applies —
    an append-style edit that left a blanket `script-src ... https:` earlier in the
    string would pass every assertion below.
    ``test_neither_policy_repeats_a_directive`` rejects that shape outright; this
    ordering makes the rest of the suite honest if it is ever relaxed.
    """
    out: dict[str, str] = {}
    for name, sources in _directive_list(policy):
        out.setdefault(name, sources)
    return out


def test_neither_policy_repeats_a_directive():
    """A repeated directive is dead text that reads as if it were enforced."""
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        names = [name for name, _ in _directive_list(policy)]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        assert not duplicates, (
            f"{mode} CSP declares {duplicates} more than once; browsers enforce the "
            "first occurrence and ignore the rest, so the later copy is misleading"
        )


def test_both_hosting_modes_declare_the_same_directives():
    cloudfront = _directives(_cloudfront_policy())
    apigateway = _directives(_api_gateway_policy())
    assert sorted(cloudfront) == sorted(apigateway), (
        "the CloudFront and APIGateway CSPs no longer cover the same directives — "
        "a directive added to one mode is missing from the other:\n"
        f"  CloudFront only: {sorted(set(cloudfront) - set(apigateway))}\n"
        f"  APIGateway only: {sorted(set(apigateway) - set(cloudfront))}"
    )


def test_every_directive_matches_except_the_documented_differences():
    cloudfront = _directives(_cloudfront_policy())
    apigateway = _directives(_api_gateway_policy())
    drifted = {
        name: (value, apigateway.get(name))
        for name, value in cloudfront.items()
        if apigateway.get(name) != value and name not in PERMITTED_DIFFERENCES
    }
    assert not drifted, (
        "these CSP directives differ between hosting modes; update both copies "
        "(template.yaml SecurityHeadersPolicy and the api-resolvers WebUiSecurity "
        f"mapping) or record the difference in PERMITTED_DIFFERENCES: {drifted}"
    )


def test_the_documented_differences_are_still_what_they_claim_to_be():
    """A permitted difference is an assertion, not an exemption.

    If ``frame-ancestors`` stops being ``'self'``/``'none'``, either the framing
    posture changed on purpose (update this test and the X-Frame-Options headers
    together) or one copy was edited from the other without noticing that CSP wins
    over ``X-Frame-Options``.
    """
    cloudfront = _directives(_cloudfront_policy())
    apigateway = _directives(_api_gateway_policy())
    for name, (expected_cf, expected_api) in PERMITTED_DIFFERENCES.items():
        assert cloudfront[name] == expected_cf
        assert apigateway[name] == expected_api


#: A ``script-src`` source is acceptable only if it names a specific origin or is
#: one of the keywords already reviewed and accepted. Written as an allowlist
#: rather than a denylist of known-bad spellings: ``https:``, ``https://*``,
#: ``*``, ``data:`` and ``blob:`` all re-permit script from anywhere, and so does
#: the next spelling nobody thought to enumerate.
_SCRIPT_SRC_KEYWORDS = frozenset(
    {"'self'", "'none'", "'unsafe-inline'", "'unsafe-eval'", "'strict-dynamic'"}
)
#: ``https://host[:port][/path]``, optionally with a leftmost-label wildcard.
#:
#: Two or more labels are required after a ``*.``, so ``https://*.amazonaws.com``
#: passes but ``https://*.com`` — every host on a whole TLD — does not. That is a
#: heuristic, not a public-suffix check (``https://*.co.uk`` would still pass); it
#: catches the plausible mistake rather than pretending to be exhaustive.
#: A path only ever narrows a source, so it is allowed.
_HOST_SOURCE = re.compile(
    r"^https://(?:\*\.)?"
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
    r"(?::\d+)?(?:/\S*)?$"
)


def test_script_src_names_specific_origins_only():
    """The v0.6.x AppSec finding, pinned so it cannot regress in either mode.

    ``https:`` as a ``script-src`` source permits script from ANY HTTPS origin,
    which makes the directive close to decorative — that is the finding this branch
    fixed. Nonces and hashes are deliberately *not* in the keyword set: if the app
    moves to them, this test should be updated by whoever does that work rather
    than silently accepting them.
    """
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        sources = _directives(policy)["script-src"].split()
        assert sources, f"{mode} has no script-src sources at all"
        bad = [
            s
            for s in sources
            if s not in _SCRIPT_SRC_KEYWORDS and not _HOST_SOURCE.match(s)
        ]
        assert not bad, (
            f"{mode} script-src carries {bad}, which does not name a specific "
            "origin (a bare scheme, a wildcard host, or data:/blob: lets script "
            "load from anywhere). List the exact hosts instead."
        )


#: ``script-src`` keywords that re-admit inline or string-evaluated script. The
#: built SPA needs neither (no inline script in ``index.html``; no first-party or
#: runtime path that requires ``eval``/``new Function``), so either one returning
#: turns the policy back into no protection against injected script.
_SCRIPT_SRC_FORBIDDEN = ("'unsafe-inline'", "'unsafe-eval'", "'unsafe-hashes'")


def test_script_src_admits_no_inline_or_evaluated_script():
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        directives = _directives(policy)
        script_directives = [d for d in directives if d.startswith("script-src")]
        assert "script-src" in script_directives, f"{mode} has no script-src"
        for name in script_directives:
            # Keywords are case-insensitive in CSP, so compare lowercased.
            sources = [s.lower() for s in directives[name].split()]
            present = [k for k in _SCRIPT_SRC_FORBIDDEN if k in sources]
            assert not present, (
                f"{mode} CSP {name} carries {present}; the Web UI runs no inline "
                "or string-evaluated script, so these only re-admit injected script"
            )


#: The two methods that serve the SPA in APIGateway hosting mode. Both must send
#: the CSP: the document is what the policy protects, and an asset response that
#: omits it is a same-origin script/style delivered with no policy at all.
WEB_UI_METHODS = ("WebUIRootMethod", "WebUIProxyMethod")
CSP_HEADER = "method.response.header.Content-Security-Policy"
#: The status codes each method answers with. The root is a MOCK that only
#: redirects to ``index.html``; the proxy serves every file from S3, so its error
#: responses are reachable by any URL and must carry the policy too.
WEB_UI_STATUSES = {
    "WebUIRootMethod": {"302"},
    "WebUIProxyMethod": {"200", "404", "500"},
}


def _responses(logical_id: str) -> tuple[list[dict], list[dict]]:
    props = _load(API_TEMPLATE)["Resources"][logical_id]["Properties"]
    return props["Integration"]["IntegrationResponses"], props["MethodResponses"]


def test_every_web_ui_response_actually_sends_the_policy():
    """Otherwise the mapping is dead config and the tests above are decoration.

    Checking only the ``WebUiSecurity`` mapping would let someone delete the header
    from a method while every sync assertion stayed green — re-opening UI.T07
    exactly as it was, with a test suite reporting success.

    Every status code is covered, not just the 200: a 404 from a missing asset key
    is still a response from the SPA's own origin, and that is the response most
    easily reached by an attacker-chosen URL. Both halves are required by API
    Gateway — the integration response supplies the value, and the method response
    must *declare* the header or the service drops it silently rather than erroring.
    """
    expected = {"Fn::FindInMap": ["WebUiSecurity", "ContentSecurityPolicy", "Value"]}
    for logical_id in WEB_UI_METHODS:
        integration_responses, method_responses = _responses(logical_id)
        statuses = {r["StatusCode"] for r in integration_responses}
        assert statuses == WEB_UI_STATUSES[logical_id], (
            f"{logical_id} answers with {sorted(statuses)}; this test scopes over "
            f"{sorted(WEB_UI_STATUSES[logical_id])}, so update WEB_UI_STATUSES with "
            "the new response and keep it carrying the policy"
        )
        for response in integration_responses:
            status = response["StatusCode"]
            value = response.get("ResponseParameters", {}).get(CSP_HEADER)
            assert value == expected, (
                f"{logical_id} {status} must map Content-Security-Policy from the "
                "WebUiSecurity mapping (an inline copy would drift from the "
                f"CloudFront policy); got {value!r}"
            )
        declared = {
            r["StatusCode"]
            for r in method_responses
            if r.get("ResponseParameters", {}).get(CSP_HEADER) is True
        }
        mapped = {r["StatusCode"] for r in integration_responses}
        assert mapped <= declared, (
            f"{logical_id} maps the CSP for {sorted(mapped - declared)} but those "
            "MethodResponses do not declare Content-Security-Policy, so API Gateway "
            "drops the header without failing the deployment"
        )


def test_the_guard_can_actually_see_both_policies():
    """A key or path mistake would make every test above vacuously pass."""
    for policy in (_cloudfront_policy(), _api_gateway_policy()):
        directives = _directives(policy)
        assert "script-src" in directives
        assert "connect-src" in directives
        assert len(directives) >= 8, directives


#: Fetch directives: the ones that decide where the page may load a resource from.
#: ``default-src`` is the fallback for every fetch directive the policy omits. The
#: listed ones must be checked even when absent from a policy; beyond them, every
#: directive whose name ends in ``-src``, ``-src-elem`` or ``-src-attr`` is checked
#: too (``style-src-elem`` overrides ``style-src``, so a fixed list could miss it).
FETCH_DIRECTIVES = (
    "default-src",
    "script-src",
    "style-src",
    "img-src",
    "font-src",
    "connect-src",
    "media-src",
    "object-src",
    "frame-src",
    "child-src",
    "worker-src",
    "manifest-src",
)
_FETCH_DIRECTIVE_NAME = re.compile(r"-src(?:-elem|-attr)?$")


def _fetch_directives_in(directives: dict[str, str]) -> list[str]:
    return [
        d
        for d in directives
        if d in FETCH_DIRECTIVES or _FETCH_DIRECTIVE_NAME.search(d)
    ]


#: Keywords a fetch directive may use. Nonces and hashes are absent for the reason
#: given at ``_SCRIPT_SRC_KEYWORDS``.
_FETCH_KEYWORDS = _SCRIPT_SRC_KEYWORDS
#: Schemes that name content the page already holds rather than a network origin.
#: Allowed outside ``script-src`` only; ``test_script_src_names_specific_origins_only``
#: keeps them out of that one.
_LOCAL_SCHEMES = frozenset({"data:", "blob:"})
#: A network source must name a host: ``https://`` or ``wss://`` with at most a
#: leftmost-label wildcard over two or more labels (as ``_HOST_SOURCE``), or the
#: development server on ``localhost``.
_NETWORK_SOURCE = re.compile(
    r"^(?:https|wss)://(?:\*\.)?"
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
    r"(?::\d+)?(?:/\S*)?$"
    r"|^wss?://localhost(?::(?:\d+|\*))?$"
)


def _bad_fetch_sources(directive: str, sources: list[str]) -> list[str]:
    return [
        s
        for s in sources
        if s not in _FETCH_KEYWORDS
        and not (s in _LOCAL_SCHEMES and not directive.startswith("script-src"))
        and not _NETWORK_SOURCE.match(s)
    ]


def test_every_fetch_directive_names_specific_sources():
    """No bare network scheme (``https:``, ``http:``, ``wss:``) and no ``*``.

    What is checked is the shape of each source: a host is named, with at most a
    leftmost wildcard over two or more labels. That does not make a source narrow
    -- ``https://*.amazonaws.com`` passes and covers every S3 bucket -- so a
    wildcard over a shared hosting domain is still a reviewer's call.

    A bare scheme or ``*`` lets the page load that kind of resource from any host,
    which is what ``img-src https:`` and ``style-src https:`` did. Written as an
    allowlist of source shapes, so a spelling nobody enumerated (``https://*``,
    ``*.com``, ``http:``, ``filesystem:``) fails too.
    """
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        directives = _directives(policy)
        present = _fetch_directives_in(directives)
        assert len(present) >= 8, (
            f"{mode}: expected the fetch directives, got {present}"
        )
        bad = {
            name: _bad_fetch_sources(name, directives[name].split())
            for name in present
            if _bad_fetch_sources(name, directives[name].split())
        }
        assert not bad, (
            f"{mode} CSP fetch directives carry sources that do not name a specific "
            f"origin: {bad}. List the exact hosts (a leftmost-label wildcard is "
            "allowed) instead of a bare scheme or '*'."
        )


def test_default_src_is_self():
    """Every fetch directive the policy does not list falls back to ``default-src``.

    Without it an omitted directive (``manifest-src``, a future one) is unrestricted,
    so the narrowing above would cover only what someone remembered to write down.
    """
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        assert _directives(policy).get("default-src") == "'self'", (
            f"{mode} CSP must declare default-src 'self'"
        )


def test_frames_and_images_are_allowed_where_the_ui_needs_them():
    """``default-src 'self'`` would otherwise blank the file viewer and page images.

    The file viewer frames presigned S3 URLs and ``data:`` URLs, and every ``<img>``
    the UI renders is a presigned S3 URL, ``data:`` or ``blob:``. The S3 hosts the
    presigners sign are all under ``amazonaws.com`` in the commercial and GovCloud
    partitions. Monaco's fonts are ``data:`` URLs inside its stylesheet.
    """
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        d = {k: v.split() for k, v in _directives(policy).items()}
        for needed in ("'self'", "data:", "https://*.amazonaws.com"):
            assert needed in d.get("frame-src", []), f"{mode} frame-src lacks {needed}"
        for needed in ("'self'", "data:", "blob:", "https://*.amazonaws.com"):
            assert needed in d.get("img-src", []), f"{mode} img-src lacks {needed}"
        assert "data:" in d.get("font-src", [])


#: The only sources ``script-src`` and ``style-src`` may name. Every script and
#: stylesheet the UI loads, the Monaco editor's included, is served from the web UI's
#: own origin (src/ui/scripts/vite-plugin-monaco-assets.mjs copies the editor into the
#: build), so a host source here would admit code the UI does not ship.
_SCRIPT_AND_STYLE_SOURCES = {
    "script-src": frozenset({"'self'"}),
    "style-src": frozenset({"'self'", "'unsafe-inline'"}),
}


def test_scripts_and_styles_load_only_from_the_ui_origin():
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        d = {k: v.split() for k, v in _directives(policy).items()}
        for directive, allowed in _SCRIPT_AND_STYLE_SOURCES.items():
            sources = d.get(directive, [])
            assert "'self'" in sources, f"{mode} {directive} lacks 'self'"
            extra = sorted(set(sources) - allowed)
            assert not extra, (
                f"{mode} {directive} names {extra}; the UI's scripts and styles, "
                "Monaco's included, are served from its own origin"
            )
        for directive in ("script-src-elem", "style-src-elem"):
            assert directive not in d, f"{mode} CSP sets {directive}"


def test_the_ui_loads_monaco_from_its_own_origin():
    """The CSP above holds only while the editor is self-hosted: the loader must be
    pointed at the copy the build makes, and the build must make it."""
    ui = REPO_ROOT / "src" / "ui"
    config = (ui / "src" / "monaco-loader-config.ts").read_text()
    assert "loader.config({ paths: { vs: monacoVsUrl() } })" in config
    assert "`../monaco/${MONACO_VERSION}/vs`" in config
    assert "__IDP_MONACO_VERSION__" in config
    main = (ui / "src" / "main.tsx").read_text()
    assert "import './monaco-loader-config';" in main
    vite = (ui / "vite.config.js").read_text()
    assert "monacoAssets()" in vite
    plugin = (ui / "scripts" / "vite-plugin-monaco-assets.mjs").read_text()
    assert "export const MONACO_OUTPUT_ROOT = 'monaco';" in plugin
    assert "__IDP_MONACO_VERSION__" in plugin


def test_the_fetch_source_rule_rejects_what_it_claims_to():
    """The shape check is only as good as what it refuses; probe it directly."""
    for source in (
        "https:",
        "http:",
        "wss:",
        "*",
        "https://*",
        "https://*.com",
        "http://x.example",
    ):
        assert _bad_fetch_sources("img-src", [source]) == [source], source
    assert _bad_fetch_sources("script-src", ["data:"]) == ["data:"]
    assert _bad_fetch_sources("script-src-elem", ["blob:"]) == ["blob:"]
    assert _fetch_directives_in(
        {"style-src-elem": "https:", "script-src-attr": "*", "base-uri": "'none'"}
    ) == ["style-src-elem", "script-src-attr"]
    parsed = _directives("default-src 'self'; STYLE-SRC-ELEM https:; img-src\thttps:")
    assert _fetch_directives_in(parsed) == ["default-src", "style-src-elem", "img-src"]
    assert parsed["img-src"] == "https:"
    # A non-ASCII space is part of the name, as browsers read it: one unknown directive.
    assert "img-src" not in _directives("img-src\u00a0https:")
    for source in (
        "'self'",
        "data:",
        "blob:",
        "https://*.amazonaws.com",
        "https://cdn.jsdelivr.net/npm/",
        "wss://*.amazonaws.com",
        "ws://localhost:*",
    ):
        assert _bad_fetch_sources("img-src", [source]) == [], source


#: ``worker-src`` names exactly these sources. A dedicated worker's script must be
#: same-origin, so ``'self'`` and ``blob:`` are the only sources that can ever name
#: one: a host source would admit nothing the browser would start, and a bare
#: scheme or ``*`` would read as permission it does not grant.
_WORKER_SRC_SOURCES = frozenset({"'self'", "blob:"})


def _bad_worker_sources(sources: list[str]) -> list[str]:
    return [s for s in sources if s not in _WORKER_SRC_SOURCES]


def test_worker_src_allows_the_editor_and_pdf_workers_and_nothing_else():
    """The configuration editor's code views need ``blob:`` workers.

    Monaco's AMD entry, ``monaco/<version>/vs/editor/editor.main.js``, defines
    ``MonacoEnvironment.getWorker`` to wrap each language worker's URL in
    ``URL.createObjectURL(new Blob(["importScripts(<url>)"]))`` and start the worker
    from that same-origin ``blob:`` URL. With no ``worker-src`` the browser falls
    back to ``script-src``, which carries no ``blob:``, so each worker was refused
    and Monaco ran its JSON and YAML services on the main thread. ``'self'`` is the
    pdf.js worker, a bundled asset (``new URL('pdfjs-dist/build/pdf.worker.mjs',
    import.meta.url)``) that ``script-src 'self'`` admitted before this directive
    existed and that a ``worker-src`` without ``'self'`` would refuse.
    """
    for mode, policy in (
        ("CloudFront", _cloudfront_policy()),
        ("APIGateway", _api_gateway_policy()),
    ):
        sources = _directives(policy).get("worker-src", "").split()
        missing = sorted(_WORKER_SRC_SOURCES - set(sources))
        assert not missing, (
            f"{mode} CSP worker-src lacks {missing}; the configuration editor's "
            "workers start from same-origin blob: URLs and pdf.js's from 'self'"
        )
        assert not _bad_worker_sources(sources), (
            f"{mode} CSP worker-src carries {_bad_worker_sources(sources)}; it "
            f"names only {sorted(_WORKER_SRC_SOURCES)} (no bare scheme, no '*')"
        )


def test_the_worker_source_rule_rejects_what_it_claims_to():
    for source in (
        "*",
        "https:",
        "http:",
        "data:",
        "blob:*",
        "https://cdn.jsdelivr.net/npm/",
    ):
        assert _bad_worker_sources([source]) == [source], source
    assert _bad_worker_sources(["'self'", "blob:"]) == []
