# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the Seller Entitlement Service preflight + deploy helpers.

The preflight is a safety guard, and its whole justification is that the failure
it prevents is SILENT: a service deployed into the wrong account comes up healthy
and then refuses every activation, because SearchAgreements(PartyType=Proposer)
returns an empty list rather than an error for a product the caller doesn't own.
So the tests here are mostly about refusing, not about succeeding.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from idp_feature_sdk.seller_service import (
    DEFAULT_MARKETPLACE_REGION,
    SellerServiceError,
    activation_pointer_key,
    build_activation_pointer,
    build_sam_deploy_command,
    build_trust_bundle,
    der_to_pem,
    fetch_activations,
    fetch_signing_public_key,
    find_seller_service_dir,
    parse_product_registry,
    preflight,
    publish_activation_pointer,
    read_service_version,
    resolve_stack_output,
    template_parameter_names,
    validate_parameter_overrides,
    verify_deployed_registry,
)

_PRODUCT = "prod-a5ee62vs2xa72"
_REGISTRY = json.dumps({_PRODUCT: {"productCode": "abc", "allowFreeTier": True}})

_SERVICE_RELATIVE_DIR = "feature-platform/seller-entitlement-service"


def _repo_root() -> Path:
    """The repository root, resolved from this file rather than the cwd.

    Deriving it from ``__file__`` rather than ``Path.cwd()`` matters: these tests
    run from ``lib/idp_feature_sdk`` under ``make test-feature-sdk`` and from the
    repository root under ``pytest``, and a cwd-relative lookup silently finds
    nothing in one of those.
    """
    return Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def service_dir() -> Path:
    """The REAL ``feature-platform/seller-entitlement-service`` directory.

    The deploy-argv tests below use this rather than a ``tmp_path`` stub so that
    every one of them validates its overrides against the template that actually
    ships. A stub directory would let a misspelled override name pass every test
    in this file, which is how the ``MarketplaceAgreementRegion`` /
    ``AgreementRegion`` mismatch survived: the old assertions checked the flag was
    *built*, never that it was *valid*.

    Resolved through ``git ls-files`` so the fixture cannot be satisfied by an
    untracked stray file, and it FAILS rather than skips when the template is not
    found — a skipped guard reads as a pass on the summary line.
    """
    root = _repo_root()
    relative = f"{_SERVICE_RELATIVE_DIR}/template.yaml"
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", relative],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == relative, (
        f"{relative} is not a git-tracked file under {root}. This fixture must "
        f"resolve the real template; it deliberately does not fall back to a stub "
        f"or skip.\n  git said: {result.stdout.strip()!r} {result.stderr.strip()!r}"
    )
    return root / _SERVICE_RELATIVE_DIR


class _Sts:
    # Every account id in this module is a documentation placeholder, and the four in
    # use are kept distinct on purpose: the mismatch tests below assert that preflight
    # refuses when the caller's account differs from the asserted one, so collapsing
    # any two of them would make those tests pass for the wrong reason.
    def __init__(self, account="123456789012", arn=None, error=None):
        self._account = account
        self._arn = arn or f"arn:aws:sts::{account}:assumed-role/Admin/x"
        self._error = error

    def get_caller_identity(self):
        if self._error:
            raise self._error
        return {"Account": self._account, "Arn": self._arn}


class _Catalog:
    def __init__(self, entities=None, error=None):
        self._entities = entities if entities is not None else []
        self._error = error

    def list_entities(self, **kwargs):
        assert kwargs["Catalog"] == "AWSMarketplace"
        assert kwargs["EntityType"] == "SaaSProduct"
        if self._error:
            raise self._error
        return {"EntitySummaryList": self._entities}


def _owned(entity_id=_PRODUCT, name="Auto Optimizer", visibility="Limited"):
    return {"EntityId": entity_id, "Name": name, "Visibility": visibility}


# ---------------------------------------------------------------------------
# parse_product_registry — catches the most likely operator mistake.
# ---------------------------------------------------------------------------


def test_parses_product_ids():
    assert parse_product_registry(_REGISTRY) == [_PRODUCT]


def test_rejects_product_code_used_as_product_id():
    """The product CODE and the entity ID are different values for one product.

    Only the entity id works as a `ResourceIdentifier` filter, so passing the
    code would deploy a service that silently matches nothing.
    """
    with pytest.raises(SellerServiceError, match="ENTITY ids"):
        parse_product_registry('{"q0k0s3zuuga46hle6fecx547": {}}')


def test_rejects_malformed_json():
    with pytest.raises(SellerServiceError, match="not valid JSON"):
        parse_product_registry("not json")


def test_rejects_empty_registry():
    with pytest.raises(SellerServiceError, match="non-empty"):
        parse_product_registry("{}")


def test_rejects_non_object_registry():
    with pytest.raises(SellerServiceError, match="non-empty"):
        parse_product_registry('["prod-abc"]')


# ---------------------------------------------------------------------------
# preflight — refusing is the point.
# ---------------------------------------------------------------------------


def test_passes_when_account_owns_the_product():
    result = preflight(
        product_ids=[_PRODUCT],
        sts_client=_Sts(),
        catalog_client=_Catalog([_owned()]),
    )
    assert result.account_id == "123456789012"
    assert result.ownership_verified is True
    assert [p.entity_id for p in result.owned] == [_PRODUCT]


def test_refuses_account_that_owns_no_saas_products():
    """The common mistake: running with buyer/dev credentials."""
    with pytest.raises(SellerServiceError, match="owns no AWS Marketplace SaaS"):
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(account="210987654321"),
            catalog_client=_Catalog([]),
        )


def test_refuses_seller_that_does_not_own_THIS_product():
    """A different seller account is still the wrong account.

    This is why the check is ownership-based rather than "is it a seller account"
    — an id comparison would pass here.
    """
    with pytest.raises(SellerServiceError) as exc:
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(),
            catalog_client=_Catalog([_owned(entity_id="prod-somethingelse")]),
        )
    message = str(exc.value)
    assert "NOT owned" in message
    # Lists what it DOES own, so the operator can see which account they're in.
    assert "prod-somethingelse" in message


def test_refuses_when_only_some_products_are_owned():
    with pytest.raises(SellerServiceError, match="prod-other"):
        preflight(
            product_ids=[_PRODUCT, "prod-other"],
            sts_client=_Sts(),
            catalog_client=_Catalog([_owned()]),
        )


def test_account_assertion_mismatch_refuses():
    with pytest.raises(SellerServiceError, match="Account mismatch"):
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(account="123456789012"),
            catalog_client=_Catalog([_owned()]),
            expected_account_id="111122223333",
        )


def test_account_assertion_match_passes():
    result = preflight(
        product_ids=[_PRODUCT],
        sts_client=_Sts(account="123456789012"),
        catalog_client=_Catalog([_owned()]),
        expected_account_id="123456789012",
    )
    assert result.account_id == "123456789012"


def test_missing_credentials_gives_an_actionable_error():
    with pytest.raises(SellerServiceError, match="Could not resolve AWS credentials"):
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(error=RuntimeError("Unable to locate credentials")),
            catalog_client=_Catalog([_owned()]),
        )


def test_access_denied_on_list_entities_refuses_and_names_the_escape_hatch():
    """AccessDenied almost always means "not a seller account" — the exact mistake
    being guarded against — so it must fail, not warn."""
    with pytest.raises(SellerServiceError) as exc:
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(),
            catalog_client=_Catalog(
                error=RuntimeError("AccessDeniedException: not authorized")
            ),
        )
    message = str(exc.value)
    assert "--skip-ownership-check" in message
    assert "NOT seller-account credentials" in message


def test_other_list_entities_error_is_surfaced():
    with pytest.raises(SellerServiceError, match="Could not list"):
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(),
            catalog_client=_Catalog(error=RuntimeError("Throttling")),
        )


def test_skip_ownership_check_bypasses_the_catalog_entirely():
    """The escape hatch must not call the API it exists to avoid."""

    class _Exploding:
        def list_entities(self, **kwargs):
            raise AssertionError("must not be called when the check is skipped")

    result = preflight(
        product_ids=[_PRODUCT],
        sts_client=_Sts(),
        catalog_client=_Exploding(),
        skip_ownership_check=True,
    )
    assert result.ownership_verified is False


def test_skip_ownership_check_still_honours_the_account_assertion():
    """Skipping ownership must not also skip an explicit account assertion."""
    with pytest.raises(SellerServiceError, match="Account mismatch"):
        preflight(
            product_ids=[_PRODUCT],
            sts_client=_Sts(account="123456789012"),
            catalog_client=_Catalog([]),
            expected_account_id="999988887777",
            skip_ownership_check=True,
        )


# ---------------------------------------------------------------------------
# sam deploy argv
# ---------------------------------------------------------------------------


def test_deploy_command_passes_registry_and_region(service_dir):
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="idp-seller-entitlement",
        region="us-east-1",
        product_registry_json=_REGISTRY,
    )
    assert cmd[:2] == ["sam", "deploy"]
    assert "--capabilities" in cmd and "CAPABILITY_IAM" in cmd
    # Don't fail a no-op redeploy — re-running deploy must be safe.
    assert "--no-fail-on-empty-changeset" in cmd
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    # Single-quoted, NOT bare. SAM re-tokenizes overrides with its own quote-aware
    # parser and truncates an unquoted value at the first double quote, so a bare
    # registry arrives as `{`. See _sam_override().
    registry_override = next(
        o for o in overrides if o.startswith("ProductRegistryJson=")
    )
    value = registry_override[len("ProductRegistryJson=") :]
    assert value.startswith("'") and value.endswith("'"), (
        f"registry override is not quoted: {registry_override!r} — SAM would "
        "truncate it at the first double quote"
    )
    assert json.loads(value[1:-1]) == json.loads(_REGISTRY)
    assert "AgreementRegion='us-east-1'" in overrides
    # Omitted options must not appear as empty overrides.
    assert not any(o.startswith("AllowedAccounts=") for o in overrides)
    assert not any(o.startswith("TokenTtlSeconds=") for o in overrides)


def test_deploy_command_survives_sams_override_parser(service_dir):
    """Round-trip the override through SAM's actual parsing rules.

    This is the regression guard for a live defect: the registry was passed bare,
    SAM delivered `{` as the whole value, and the deployed service refused every
    activation as an unknown product — indistinguishable from "not subscribed",
    so nothing caught it. Reimplements the one rule that matters (an unquoted
    value stops at the first `"`; a single-quoted one is taken verbatim).
    """
    import re

    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-east-1",
        product_registry_json=_REGISTRY,
    )
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    parsed = {}
    for override in overrides:
        key, _, raw = override.partition("=")
        match = re.match(r"^'([^']*)'$", raw)
        # Unquoted values are truncated by SAM at the first double quote.
        parsed[key] = match.group(1) if match else raw.split('"')[0]

    assert json.loads(parsed["ProductRegistryJson"]) == json.loads(_REGISTRY), (
        f"registry did not survive SAM's parser: {parsed['ProductRegistryJson']!r}"
    )


def test_deploy_command_compacts_pretty_printed_registry(service_dir):
    """A multi-line registry is the natural thing to paste when adding a second
    product; SAM splits overrides on whitespace, so it must be compacted first."""
    pretty = """{
      "prod-aaaaaaaaaaaaaa": {"productCode": "c1", "allowFreeTier": false},
      "prod-bbbbbbbbbbbbbb": {"productCode": "c2", "allowFreeTier": true}
    }"""
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-east-1",
        product_registry_json=pretty,
    )
    override = next(o for o in cmd if o.startswith("ProductRegistryJson="))
    value = override[len("ProductRegistryJson=") :]
    assert "\n" not in value and " " not in value, (
        f"registry still contains whitespace, SAM will split it: {value!r}"
    )
    assert json.loads(value[1:-1]) == json.loads(pretty)


def test_deploy_command_rejects_a_single_quote_rather_than_mangling_it(service_dir):
    with pytest.raises(SellerServiceError, match="single quote"):
        build_sam_deploy_command(
            service_dir=service_dir,
            stack_name="s",
            region="us-east-1",
            product_registry_json=_REGISTRY,
            allowed_accounts="111122223333'",
        )


def test_deploy_command_includes_optional_overrides(service_dir):
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-east-1",
        product_registry_json=_REGISTRY,
        allowed_accounts="111122223333",
        token_ttl_seconds=900,
        guided=True,
    )
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    # Quoted, for the same reason as the registry: SAM re-tokenizes these.
    assert "AllowedAccounts='111122223333'" in overrides
    assert "TokenTtlSeconds='900'" in overrides
    assert "--guided" in cmd


# ---------------------------------------------------------------------------
# Override names vs the template's declared Parameters (#1043)
# ---------------------------------------------------------------------------
#
# The gap #1043 records is not the misspelled name, it is that an argv assertion
# proves a flag was BUILT, not that it is VALID. `sam deploy` discards an override
# naming an undeclared parameter silently — no error, and the banner still prints
# it — so the deploy succeeds with the parameter at its template default and there
# is no downstream signal at all. These tests are the only place the mismatch can
# surface, so they derive the expectation from the template rather than restating
# a list of names.


def test_the_deploy_region_never_becomes_the_agreement_region(service_dir):
    """`--region` chooses where the STACK goes; it must not set AGREEMENT_REGION.

    The two are independent, and only one has a correct value: both
    ``agreement-marketplace`` and ``catalog.marketplace`` resolve in ``us-east-1``
    and nowhere else. Deriving the agreement region from the deploy region was
    harmless only while the override was being silently discarded — correcting the
    name would have turned `--region us-west-2` into
    ``AGREEMENT_REGION=us-west-2``, a host that does not exist, and the failure
    surfaces at activation in a buyer's account rather than at deploy.

    That invocation is reachable, which is why this is a test and not a comment:
    ``--skip-ownership-check`` returns from ``preflight`` before the Catalog client
    is touched, so nothing else in the path objects to a non-us-east-1 region.
    """
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-west-2",
        product_registry_json=_REGISTRY,
    )
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    assert f"AgreementRegion='{DEFAULT_MARKETPLACE_REGION}'" in overrides, (
        f"the agreement region followed the deploy region: {overrides}"
    )
    # The stack itself still goes where it was asked to go.
    assert cmd[cmd.index("--region") + 1] == "us-west-2"


def test_the_agreement_region_is_settable_on_its_own(service_dir):
    """Separate knob, so an operator is never forced to move the stack to move the
    API region (or vice versa) — and so the value can change if AWS adds a region."""
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-west-2",
        product_registry_json=_REGISTRY,
        agreement_region="eu-west-1",
    )
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    assert "AgreementRegion='eu-west-1'" in overrides
    assert cmd[cmd.index("--region") + 1] == "us-west-2"


def test_template_parameter_names_reads_the_real_template(service_dir):
    """Non-vacuity guard for the check below.

    If the parser silently returned an empty set — a short-tag parse failure
    swallowed, a renamed ``Parameters`` block — then "no override is undeclared"
    would be trivially true and the gate would pass on any name at all.
    """
    declared = template_parameter_names(service_dir / "template.yaml")
    # Every override the builder can emit corresponds to one of these, and the
    # registry is the one parameter the service cannot function without.
    assert "ProductRegistryJson" in declared
    assert len(declared) >= 5, f"suspiciously few parameters parsed: {declared}"


def test_every_override_names_a_parameter_the_template_declares(service_dir):
    """Cross-check EVERY override the builder emits against the template.

    Supplies every optional argument so no branch of the builder is left
    unexercised — an override only emitted for, say, ``--token-ttl-seconds`` would
    otherwise be unchecked.
    """
    declared = template_parameter_names(service_dir / "template.yaml")
    cmd = build_sam_deploy_command(
        service_dir=service_dir,
        stack_name="s",
        region="us-east-1",
        product_registry_json=_REGISTRY,
        allowed_accounts="111122223333",
        token_ttl_seconds=900,
    )
    overrides = cmd[cmd.index("--parameter-overrides") + 1 :]
    names = {o.partition("=")[0] for o in overrides}
    assert names, "the builder emitted no overrides, so this check is vacuous"
    undeclared = sorted(names - declared)
    assert not undeclared, (
        f"these overrides name parameters the seller template does not declare: "
        f"{undeclared}. `sam deploy` would DISCARD them silently, so the deploy "
        f"would succeed with the parameter left at its template default.\n"
        f"  template declares: {sorted(declared)}"
    )


def test_validate_parameter_overrides_names_the_offender(service_dir):
    template = service_dir / "template.yaml"
    validate_parameter_overrides(["ProductRegistryJson='{}'"], template)
    with pytest.raises(SellerServiceError) as exc:
        validate_parameter_overrides(
            ["ProductRegistryJson='{}'", "MarketplaceAgreementRegion='us-east-1'"],
            template,
        )
    message = str(exc.value)
    assert "MarketplaceAgreementRegion" in message
    # It must not blame the override that IS declared.
    assert "does not declare: MarketplaceAgreementRegion" in message
    assert "DISCARD" in message


def test_template_parameter_names_refuses_to_guess_when_it_cannot_parse(tmp_path):
    """An unreadable or non-template file must raise, not return an empty set —
    an empty set would make every override look declared."""
    with pytest.raises(SellerServiceError, match="Could not read the parameters"):
        template_parameter_names(tmp_path / "absent.yaml")

    not_a_template = tmp_path / "scalar.yaml"
    not_a_template.write_text("just a string\n", encoding="utf-8")
    with pytest.raises(SellerServiceError, match="not a CloudFormation template"):
        template_parameter_names(not_a_template)

    bad_params = tmp_path / "bad.yaml"
    bad_params.write_text("Parameters:\n  - AgreementRegion\n", encoding="utf-8")
    with pytest.raises(SellerServiceError, match="not a mapping"):
        template_parameter_names(bad_params)


def test_template_parameter_names_tolerates_cloudformation_short_tags(tmp_path):
    """`!Ref`/`!Sub` are not valid YAML; a plain safe_load raises on every template
    in this repository, which would turn the check into an unconditional error."""
    template = tmp_path / "template.yaml"
    template.write_text(
        "Parameters:\n"
        "  AgreementRegion:\n"
        "    Type: String\n"
        "Resources:\n"
        "  Fn:\n"
        "    Type: AWS::Serverless::Function\n"
        "    Properties:\n"
        "      Environment:\n"
        "        Variables:\n"
        "          R: !Ref AgreementRegion\n"
        "          N: !Sub '${AWS::StackName}-x'\n"
        "          A: !GetAtt Other.Arn\n",
        encoding="utf-8",
    )
    assert template_parameter_names(template) == {"AgreementRegion"}


# ---------------------------------------------------------------------------
# Activation endpoint pointer (indirection)
# ---------------------------------------------------------------------------

_ENDPOINT = "https://abc123.execute-api.us-east-1.amazonaws.com/prod/activate"


class _FakeS3:
    """S3 as a bucket with Object Ownership ``BucketOwnerEnforced`` (the default
    for new buckets) answers it: a request that sets an ACL is refused."""

    class meta:  # noqa: N801 - botocore's attribute name
        region_name = "us-east-1"

    def __init__(self, error=None, block_public_policy=False):
        self.puts = []
        self.policy = None
        self.calls = []
        self._error = error
        self._pab = {"BlockPublicPolicy": block_public_policy}

    def get_public_access_block(self, Bucket):  # noqa: N803
        self.calls.append("get_public_access_block")
        return {"PublicAccessBlockConfiguration": self._pab}

    def get_bucket_policy(self, Bucket):  # noqa: N803
        if self.policy is None:
            raise RuntimeError("NoSuchBucketPolicy")
        return {"Policy": self.policy}

    def put_bucket_policy(self, Bucket, Policy):  # noqa: N803
        self.calls.append("put_bucket_policy")
        self.policy = Policy

    def delete_bucket_policy(self, Bucket):  # noqa: N803
        self.calls.append("delete_bucket_policy")
        self.policy = None

    def put_object(self, **kwargs):
        self.calls.append("put_object")
        if "ACL" in kwargs:
            raise RuntimeError(
                "AccessControlListNotSupported: The bucket does not allow ACLs"
            )
        if self._error:
            raise self._error
        self.puts.append(kwargs)
        return {}


def test_pointer_key_sits_beside_latest_json():
    """Same layout as latest.json, and version-free — it is a pointer, so a
    reader must get the CURRENT endpoint, not one pinned to a release."""
    assert (
        activation_pointer_key("idp-auto-optimizer")
        == "extensions/idp-auto-optimizer/activation.json"
    )
    assert (
        activation_pointer_key("idp-auto-optimizer", "artifacts/genai-idp-mp")
        == "artifacts/genai-idp-mp/extensions/idp-auto-optimizer/activation.json"
    )
    # Stray slashes in the prefix must not produce a doubled separator.
    assert activation_pointer_key("f", "/a/b/") == "a/b/extensions/f/activation.json"


def test_pointer_document_shape():
    doc = build_activation_pointer(
        activation_endpoint=_ENDPOINT,
        signing_key_id="arn:aws:kms:us-east-1:1:key/abc",
        service_version="0.6.5.dev1",
        published_at="2026-08-20T00:00:00Z",
    )
    assert doc["schemaVersion"] == "1.0"
    assert doc["activationEndpoint"] == _ENDPOINT
    assert doc["serviceVersion"] == "0.6.5.dev1"


def test_pointer_document_carries_no_key_material():
    """The whole security argument for the pointer rests on this.

    If the pointer carried the public verification key, whoever can write to the
    artifact bucket could swap in a hostile endpoint AND the key that validates
    its tokens — making the bucket a forgery trust root. With no key material, a
    tampered pointer can only redirect to something that cannot produce a
    signature verifying against the key embedded in the extension, so activation
    fails closed. Worst case is denial of service, not free access.
    """
    doc = build_activation_pointer(
        activation_endpoint=_ENDPOINT, signing_key_id="arn:aws:kms:us-east-1:1:key/abc"
    )
    serialized = json.dumps(doc)
    for forbidden in ("BEGIN PUBLIC KEY", "publicKey", "MII"):
        assert forbidden not in serialized, (
            f"pointer leaks key material ({forbidden!r}) — the artifact bucket "
            "must not become a trust root for token verification"
        )


def test_pointer_refuses_to_publish_key_material():
    """Belt-and-braces: even if a caller hand-builds a document with a key in it."""
    s3 = _FakeS3()
    with pytest.raises(SellerServiceError, match="forgery trust root"):
        publish_activation_pointer(
            s3_client=s3,
            bucket="b",
            feature_ids=["f"],
            document={"activationEndpoint": _ENDPOINT, "publicKey": "MIIBI..."},
        )
    assert s3.puts == [], "nothing may be written when key material is present"


def test_pointer_requires_https():
    """Extensions send SigV4-signed credentials to this URL."""
    with pytest.raises(SellerServiceError, match="https"):
        build_activation_pointer(
            activation_endpoint="http://abc.execute-api.us-east-1.amazonaws.com/prod/activate"
        )


def test_pointer_is_published_public_for_every_feature_without_an_acl():
    """Read by an extension running in an arbitrary buyer account, exactly like
    the template and latest.json beside it. The grant is one bucket-policy
    statement per pointer object, written before the object, and the object is
    written with no ACL, which a bucket with ``BucketOwnerEnforced`` Object
    Ownership refuses (#3059)."""
    s3 = _FakeS3()
    doc = build_activation_pointer(activation_endpoint=_ENDPOINT)
    written = publish_activation_pointer(
        s3_client=s3,
        bucket="aws-ml-blog-us-east-1",
        feature_ids=["idp-auto-optimizer", "idp-monitor"],
        document=doc,
        s3_prefix="artifacts/genai-idp-mp",
    )
    assert len(written) == 2 and len(s3.puts) == 2
    for put in s3.puts:
        assert "ACL" not in put
        assert put["ContentType"] == "application/json"
        assert json.loads(put["Body"])["activationEndpoint"] == _ENDPOINT
    assert "idp-monitor" in written[1]
    statements = json.loads(s3.policy)["Statement"]
    assert sorted(st["Resource"] for st in statements) == sorted(
        f"arn:aws:s3:::aws-ml-blog-us-east-1/{key}" for key in written
    )
    for st in statements:
        assert st["Effect"] == "Allow" and st["Principal"] == "*"
        assert st["Action"] == "s3:GetObject"
    # One policy update for both pointers, in place before either is written.
    assert s3.calls.count("put_bucket_policy") == 1
    assert s3.calls.index("put_object") > max(
        i for i, c in enumerate(s3.calls) if c == "put_bucket_policy"
    )


def test_a_bucket_that_blocks_public_policies_is_refused_before_any_write():
    s3 = _FakeS3(block_public_policy=True)
    with pytest.raises(SellerServiceError, match="BlockPublicPolicy") as exc:
        publish_activation_pointer(
            s3_client=s3,
            bucket="b",
            feature_ids=["f"],
            document=build_activation_pointer(activation_endpoint=_ENDPOINT),
        )
    assert "--private" in str(exc.value)
    assert s3.puts == [] and s3.policy is None


def test_pointer_can_be_published_private():
    s3 = _FakeS3()
    publish_activation_pointer(
        s3_client=s3,
        bucket="b",
        feature_ids=["f"],
        document=build_activation_pointer(activation_endpoint=_ENDPOINT),
        make_public=False,
    )
    assert "ACL" not in s3.puts[0]
    assert s3.policy is None
    assert "get_public_access_block" not in s3.calls


def test_a_private_republish_makes_a_public_pointer_private_again():
    """With an ACL, rewriting the pointer without one made it private. The grant
    is now a policy statement a rewrite does not touch, so ``--private`` removes
    the pointer's own statement, and only that one, before writing."""
    import json as _json

    s3 = _FakeS3()
    doc = build_activation_pointer(activation_endpoint=_ENDPOINT)
    publish_activation_pointer(
        s3_client=s3, bucket="b", feature_ids=["f", "g"], document=doc
    )
    publish_activation_pointer(
        s3_client=s3, bucket="b", feature_ids=["f"], document=doc, make_public=False
    )
    resources = [st["Resource"] for st in _json.loads(s3.policy)["Statement"]]
    assert resources == ["arn:aws:s3:::b/extensions/g/activation.json"]
    revoke = max(i for i, c in enumerate(s3.calls) if c == "put_bucket_policy")
    assert s3.calls[revoke + 1] == "put_object"
    publish_activation_pointer(
        s3_client=s3, bucket="b", feature_ids=["g"], document=doc, make_public=False
    )
    assert s3.policy is None


def test_a_private_publish_that_cannot_read_the_policy_writes_nothing():
    s3 = _FakeS3()
    s3.policy = "{}"

    def _denied(Bucket):  # noqa: N803
        raise RuntimeError("AccessDenied: s3:GetBucketPolicy")

    s3.get_bucket_policy = _denied  # type: ignore[method-assign]
    with pytest.raises(SellerServiceError, match="Nothing was written"):
        publish_activation_pointer(
            s3_client=s3,
            bucket="b",
            feature_ids=["f"],
            document=build_activation_pointer(activation_endpoint=_ENDPOINT),
            make_public=False,
        )
    assert s3.puts == []


def test_pointer_publish_failure_is_actionable():
    s3 = _FakeS3(error=RuntimeError("AccessDenied"))
    with pytest.raises(SellerServiceError, match="could not write s3://"):
        publish_activation_pointer(
            s3_client=s3,
            bucket="b",
            feature_ids=["f"],
            document=build_activation_pointer(activation_endpoint=_ENDPOINT),
        )


# ---------------------------------------------------------------------------
# Build-time trust material
# ---------------------------------------------------------------------------

# Deliberately a stub, in the same short form the sibling suites use
# (test_activate.py, test_payload_robustness.py). In production `kid` is the real
# KMS key ARN, but nothing here validates ARN shape — the assertions only prove
# the value round-trips unchanged — and a realistic key ARN is both a needless
# identifier to publish and rejected outright by the commit scanner.
_KEY_ARN = "arn:aws:kms:us-east-1:1:key/abc"
# Not a real key; only the DER->PEM framing is under test here.
_DER = bytes(range(256)) * 2


class _FakeKms:
    def __init__(self, key_usage="SIGN_VERIFY", public_key=_DER, error=None):
        self._usage = key_usage
        self._public_key = public_key
        self._error = error

    def get_public_key(self, KeyId):  # noqa: N803
        if self._error:
            raise self._error
        return {"KeyUsage": self._usage, "PublicKey": self._public_key}


def test_der_to_pem_round_trips():
    import base64

    pem = der_to_pem(_DER)
    assert pem.startswith("-----BEGIN PUBLIC KEY-----\n")
    assert pem.rstrip().endswith("-----END PUBLIC KEY-----")
    body = "".join(line for line in pem.splitlines() if not line.startswith("-----"))
    assert base64.b64decode(body) == _DER
    # PEM requires the base64 wrapped; a single long line breaks strict parsers.
    assert all(len(line) <= 64 for line in pem.splitlines())


def test_trust_bundle_kid_is_the_key_arn():
    """The kid MUST be byte-identical to the `kid` claim the Lambda emits, which
    is the signing key ARN (see _mint_token). If these diverge, a verifier cannot
    map a token to the key that signed it and rotation is impossible."""
    bundle = build_trust_bundle(
        activation_endpoint=_ENDPOINT, kid=_KEY_ARN, public_key_der=_DER
    )
    assert bundle["kid"] == _KEY_ARN
    assert bundle["signingAlgorithm"] == "RSASSA_PSS_SHA_256"
    assert bundle["activationEndpoint"] == _ENDPOINT
    assert "BEGIN PUBLIC KEY" in bundle["publicKeyPem"]


def test_trust_bundle_requires_a_kid():
    with pytest.raises(SellerServiceError, match="kid is empty"):
        build_trust_bundle(activation_endpoint=_ENDPOINT, kid="", public_key_der=_DER)


def test_fetch_public_key_rejects_a_non_signing_key():
    """Exporting an ENCRYPT_DECRYPT key's public half would produce a bundle that
    fails every verification, with nothing to indicate why."""
    with pytest.raises(SellerServiceError, match="not SIGN_VERIFY"):
        fetch_signing_public_key(_FakeKms(key_usage="ENCRYPT_DECRYPT"), _KEY_ARN)


def test_fetch_public_key_error_names_the_missing_permission():
    with pytest.raises(SellerServiceError, match="kms:GetPublicKey"):
        fetch_signing_public_key(
            _FakeKms(error=RuntimeError("AccessDeniedException")), _KEY_ARN
        )


def test_fetch_public_key_rejects_an_empty_response():
    with pytest.raises(SellerServiceError, match="no public key"):
        fetch_signing_public_key(_FakeKms(public_key=b""), _KEY_ARN)


def test_trust_bundle_carries_the_key_but_the_pointer_does_not():
    """The deliberate asymmetry, asserted in one place so it cannot drift.

    Build-time material embeds the key (that is what makes verification
    trustworthy); the runtime pointer must not (that is what stops the artifact
    bucket becoming a forgery trust root).
    """
    bundle = build_trust_bundle(
        activation_endpoint=_ENDPOINT, kid=_KEY_ARN, public_key_der=_DER
    )
    pointer = build_activation_pointer(
        activation_endpoint=_ENDPOINT, signing_key_id=_KEY_ARN
    )
    assert "publicKeyPem" in bundle
    assert not any("publicKey" in k or "Pem" in k for k in pointer), (
        f"the runtime pointer must carry no key material, got {sorted(pointer)}"
    )


# ---------------------------------------------------------------------------
# Post-deploy registry read-back
# ---------------------------------------------------------------------------


class _FakeCfnResource:
    def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
        return {"StackResourceDetail": {"PhysicalResourceId": "the-function"}}


class _FakeLambda:
    def __init__(self, registry_value):
        self._value = registry_value

    def get_function_configuration(self, FunctionName):  # noqa: N803
        return {"Environment": {"Variables": {"PRODUCT_REGISTRY_JSON": self._value}}}


def _verify(registry_value, expected=("prod-a5ee62vs2xa72",)):
    return verify_deployed_registry(
        cfn_client=_FakeCfnResource(),
        lambda_client=_FakeLambda(registry_value),
        stack_name="s",
        expected_product_ids=list(expected),
    )


def test_verify_deployed_registry_accepts_a_good_deployment():
    deployed = _verify('{"prod-a5ee62vs2xa72":{"productCode":"c"}}')
    assert "prod-a5ee62vs2xa72" in deployed


def test_verify_deployed_registry_catches_the_truncated_registry():
    """`{` is exactly what SAM delivered when the value was passed unquoted."""
    with pytest.raises(SellerServiceError, match="did not survive deployment"):
        _verify("{")


def test_verify_deployed_registry_catches_an_empty_registry():
    """`{}` is the template default — it means no product is served at all."""
    with pytest.raises(SellerServiceError, match="not in the DEPLOYED registry"):
        _verify("{}")


def test_verify_deployed_registry_catches_a_missing_product():
    with pytest.raises(SellerServiceError, match="prod-wanted"):
        _verify('{"prod-other":{"productCode":"c"}}', expected=("prod-wanted",))


# ---------------------------------------------------------------------------
# Repo asset discovery + version read
# ---------------------------------------------------------------------------


def test_finds_the_service_dir_in_a_repo_layout(tmp_path):
    service = tmp_path / "feature-platform" / "seller-entitlement-service"
    service.mkdir(parents=True)
    (service / "template.yaml").write_text("x", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_seller_service_dir(nested) == service


def test_returns_none_when_not_in_a_repo(tmp_path):
    assert find_seller_service_dir(tmp_path) is None


def test_reads_the_service_version_from_the_template(tmp_path):
    (tmp_path / "template.yaml").write_text(
        "Mappings:\n  ServiceMeta:\n    ServiceVersion:\n      Value: '1.2.3'\n",
        encoding="utf-8",
    )
    assert read_service_version(tmp_path) == "1.2.3"


def test_missing_version_returns_none_rather_than_raising(tmp_path):
    (tmp_path / "template.yaml").write_text("Resources: {}\n", encoding="utf-8")
    assert read_service_version(tmp_path) is None


def test_real_template_carries_a_version():
    """Guards the `make version` sed target: if the shape drifts, this fails."""
    service_dir = find_seller_service_dir()
    if service_dir is None:  # pragma: no cover - only when run outside the repo
        pytest.skip("not running from a repo checkout")
    version = read_service_version(service_dir)
    assert version and version[0].isdigit(), (
        "seller-entitlement-service/template.yaml must carry a literal "
        "ServiceMeta.ServiceVersion.Value that `make version` can stamp"
    )


# ---------------------------------------------------------------------------
# Activation roster reads
# ---------------------------------------------------------------------------


def _item(
    buyer, product=_PRODUCT, outcome="granted", last="2026-08-19T10:00:00Z", **kw
):
    base = {
        "buyerAccountId": buyer,
        "productId": product,
        "lastOutcome": outcome,
        "attemptCount": 3,
        "grantedCount": 3 if outcome == "granted" else 0,
        "firstAttemptAt": "2026-08-01T10:00:00Z",
        "lastAttemptAt": last,
        "lastFreeTier": False,
        "lastDetail": "active agreement agmt-1",
        "lastServiceVersion": "0.6.5.dev1",
    }
    base.update(kw)
    return base


class _Ddb:
    def __init__(self, items, pages=None):
        self._items = items
        self._pages = pages
        self.queries = []
        self.scans = 0

    def Table(self, name):  # noqa: N802 - mirrors the boto3 resource API
        self.table_name = name
        return self

    def query(self, **kwargs):
        self.queries.append(kwargs)
        return {"Items": self._items}

    def scan(self, **kwargs):
        self.scans += 1
        if self._pages:
            page = self._pages.pop(0)
            return page
        return {"Items": self._items}


def test_product_filter_uses_the_gsi_not_a_scan():
    """A per-product roster read must not scan the whole table."""
    ddb = _Ddb([_item("111111111111")])
    records = fetch_activations(
        dynamodb_resource=ddb, table_name="t", product_id=_PRODUCT
    )
    assert len(records) == 1
    assert ddb.scans == 0
    (q,) = ddb.queries
    assert q["IndexName"] == "ProductIndex"
    # Newest first — a seller cares about recent activity.
    assert q["ScanIndexForward"] is False


def test_buyer_filter_uses_the_table_key():
    ddb = _Ddb([_item("111111111111")])
    fetch_activations(
        dynamodb_resource=ddb, table_name="t", buyer_account_id="111111111111"
    )
    (q,) = ddb.queries
    assert "IndexName" not in q
    assert q["ExpressionAttributeValues"] == {":bid": "111111111111"}


def test_unfiltered_read_scans_and_paginates():
    ddb = _Ddb(
        [],
        pages=[
            {"Items": [_item("111111111111")], "LastEvaluatedKey": {"k": 1}},
            {"Items": [_item("222222222222")]},
        ],
    )
    records = fetch_activations(dynamodb_resource=ddb, table_name="t")
    assert {r.buyer_account_id for r in records} == {"111111111111", "222222222222"}
    assert ddb.scans == 2, "must follow LastEvaluatedKey"


def test_results_are_sorted_newest_first():
    ddb = _Ddb(
        [
            _item("111111111111", last="2026-08-01T00:00:00Z"),
            _item("222222222222", last="2026-08-19T00:00:00Z"),
            _item("333333333333", last="2026-08-10T00:00:00Z"),
        ]
    )
    records = fetch_activations(dynamodb_resource=ddb, table_name="t")
    assert [r.buyer_account_id for r in records] == [
        "222222222222",
        "333333333333",
        "111111111111",
    ]


def test_outcome_and_since_filters():
    ddb = _Ddb(
        [
            _item("111111111111", outcome="granted", last="2026-08-19T00:00:00Z"),
            _item("222222222222", outcome="refused", last="2026-08-19T00:00:00Z"),
            _item("333333333333", outcome="refused", last="2026-07-01T00:00:00Z"),
        ]
    )
    refused = fetch_activations(
        dynamodb_resource=ddb, table_name="t", outcome="refused"
    )
    assert [r.buyer_account_id for r in refused] == ["222222222222", "333333333333"]

    recent = fetch_activations(
        dynamodb_resource=ddb, table_name="t", since="2026-08-01"
    )
    assert "333333333333" not in [r.buyer_account_id for r in recent]


def test_decimal_counters_survive_parsing():
    """DynamoDB returns numbers as Decimal; the record must still be int-like."""
    from decimal import Decimal

    ddb = _Ddb(
        [_item("111111111111", attemptCount=Decimal("7"), grantedCount=Decimal("5"))]
    )
    (record,) = fetch_activations(dynamodb_resource=ddb, table_name="t")
    assert record.attempt_count == 7
    assert record.granted_count == 5


def test_missing_or_odd_attributes_do_not_crash():
    ddb = _Ddb([{"buyerAccountId": "1", "productId": "prod-x"}])
    (record,) = fetch_activations(dynamodb_resource=ddb, table_name="t")
    assert record.attempt_count == 0
    assert record.last_outcome == ""


def test_read_failure_is_a_friendly_error():
    class _Broken:
        def Table(self, name):  # noqa: N802
            return self

        def scan(self, **kwargs):
            raise RuntimeError("ResourceNotFoundException")

    with pytest.raises(
        SellerServiceError, match="Could not read the activation roster"
    ):
        fetch_activations(dynamodb_resource=_Broken(), table_name="t")


# ---------------------------------------------------------------------------
# Stack output resolution
# ---------------------------------------------------------------------------


class _Cfn:
    def __init__(self, outputs=None, error=None):
        self._outputs = outputs or []
        self._error = error

    def describe_stacks(self, **kwargs):
        if self._error:
            raise self._error
        return {"Stacks": [{"Outputs": self._outputs}]}


def test_resolves_the_roster_table_from_stack_outputs():
    cfn = _Cfn([{"OutputKey": "ActivationsTableName", "OutputValue": "tbl-1"}])
    assert resolve_stack_output(cfn, "s", "ActivationsTableName") == "tbl-1"


def test_missing_output_suggests_a_redeploy():
    """An older deployment predates the roster — say so rather than 'not found'."""
    with pytest.raises(SellerServiceError, match="redeploy"):
        resolve_stack_output(_Cfn([]), "s", "ActivationsTableName")


def test_missing_stack_suggests_deploying():
    with pytest.raises(SellerServiceError, match="seller-service deploy"):
        resolve_stack_output(
            _Cfn(error=RuntimeError("Stack with id s does not exist")),
            "s",
            "ActivationsTableName",
        )
