# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deploy the Seller Entitlement Service into an AWS Marketplace seller account.

The service is the only place a paid extension's entitlement can actually be
checked: ``SearchAgreements`` with ``PartyType=Proposer`` answers only for the
account that **owns** the product. See
``feature-platform/seller-entitlement-service/README.md``.

Why there is a preflight
------------------------
Deployed into the wrong account, the service still comes up looking healthy —
``SearchAgreements`` returns an *empty list* rather than an error — so every
activation is refused, every customer is locked out, and nothing in the logs says
why. The failure is silent, remote, and hits paying customers, which is worth
spending a preflight on.

The check verifies **ownership**, not merely "some seller account": comparing an
account id would pass for any seller, including one that does not sell this
product.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - fixed argv, no shell; see run_command()
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# AWS Marketplace lives in us-east-1; its catalog/agreement APIs are not
# available in every region.
DEFAULT_MARKETPLACE_REGION = "us-east-1"


class SellerServiceError(Exception):
    """Raised for any preflight or deploy failure. Message is user-facing."""


@dataclass
class OwnedProduct:
    entity_id: str
    name: str
    visibility: str


@dataclass
class PreflightResult:
    account_id: str
    caller_arn: str
    product_ids: list[str]
    owned: list[OwnedProduct] = field(default_factory=list)
    ownership_verified: bool = True


def find_seller_service_dir(start: Optional[Path] = None) -> Optional[Path]:
    """Locate ``feature-platform/seller-entitlement-service/`` in a repo checkout.

    Mirrors ``scaffold.find_feature_template``: walk up from the working
    directory so the CLI works from any subdirectory. The template and Lambda
    source live in the repository rather than inside the installed package, so a
    checkout is required — same constraint as ``idp-feature-cli init``.
    """
    relative_candidates = (
        Path("feature-platform") / "seller-entitlement-service",
        Path("subscription-features")
        / "feature-platform"
        / "seller-entitlement-service",
    )
    root = (start or Path.cwd()).resolve()
    for candidate_root in (root, *root.parents):
        for relative in relative_candidates:
            candidate = candidate_root / relative
            if (candidate / "template.yaml").is_file():
                return candidate
    return None


def parse_product_registry(registry_json: str) -> list[str]:
    """Extract product ids from a PRODUCT_REGISTRY_JSON string.

    Validates the `prod-` prefix, because the most likely mistake is passing the
    product *code* instead of the entity id — they are different values for the
    same product, and only the entity id works as a `ResourceIdentifier` filter.
    """
    try:
        registry = json.loads(registry_json)
    except ValueError as exc:
        raise SellerServiceError(
            f"--product-registry is not valid JSON: {exc}"
        ) from exc
    if not isinstance(registry, dict) or not registry:
        raise SellerServiceError(
            "--product-registry must be a non-empty JSON object keyed by productId, "
            'e.g. \'{"prod-abc123":{"productCode":"xyz","allowFreeTier":true}}\''
        )

    product_ids = [str(k) for k in registry]
    bad = [p for p in product_ids if not p.startswith("prod-")]
    if bad:
        raise SellerServiceError(
            f"These do not look like SaaS product ENTITY ids: {', '.join(bad)}.\n"
            "They must start with 'prod-'. NOTE this is not the product code — "
            "SearchAgreements matches on the entity id. Find it with:\n"
            "  aws marketplace-discovery get-listing --listing-id prodview-XXXX "
            "--region us-east-1 \\\n"
            "    --query 'associatedEntities[0].product.productId' --output text"
        )
    return product_ids


def _list_owned_saas_products(catalog_client: Any) -> list[OwnedProduct]:
    try:
        resp = catalog_client.list_entities(
            Catalog="AWSMarketplace", EntityType="SaaSProduct"
        )
    except Exception as exc:  # noqa: BLE001 — surfaced as a friendly error below
        message = str(exc)
        if "AccessDenied" in message or "not authorized" in message:
            raise SellerServiceError(
                "This account cannot list AWS Marketplace SaaS products "
                "(aws-marketplace:ListEntities denied), so product ownership "
                "cannot be verified.\n\n"
                "That usually means these are NOT seller-account credentials — "
                "the mistake this preflight exists to catch. If you are certain "
                "the account is right and the role merely lacks ListEntities, "
                "re-run with --skip-ownership-check.\n"
                f"Details: {message}"
            ) from exc
        raise SellerServiceError(
            f"Could not list AWS Marketplace SaaS products: {message}"
        ) from exc

    return [
        OwnedProduct(
            entity_id=str(e.get("EntityId", "")),
            name=str(e.get("Name", "")),
            visibility=str(e.get("Visibility", "")),
        )
        for e in resp.get("EntitySummaryList") or []
    ]


def preflight(
    *,
    product_ids: list[str],
    sts_client: Any,
    catalog_client: Any,
    expected_account_id: Optional[str] = None,
    skip_ownership_check: bool = False,
) -> PreflightResult:
    """Confirm the caller is the seller that owns every registered product.

    Raises ``SellerServiceError`` with an actionable message on any failure.
    """
    try:
        identity = sts_client.get_caller_identity()
    except Exception as exc:  # noqa: BLE001
        raise SellerServiceError(
            "Could not resolve AWS credentials. Configure credentials for your "
            f"AWS Marketplace SELLER account before deploying.\nDetails: {exc}"
        ) from exc

    account_id = str(identity.get("Account", ""))
    caller_arn = str(identity.get("Arn", ""))

    if expected_account_id and expected_account_id != account_id:
        raise SellerServiceError(
            f"Account mismatch: credentials are for {account_id}, but "
            f"--seller-account-id {expected_account_id} was requested.\n"
            "Switch credentials, or correct --seller-account-id."
        )

    result = PreflightResult(
        account_id=account_id, caller_arn=caller_arn, product_ids=product_ids
    )

    if skip_ownership_check:
        result.ownership_verified = False
        return result

    owned = _list_owned_saas_products(catalog_client)
    result.owned = owned

    if not owned:
        raise SellerServiceError(
            f"Account {account_id} owns no AWS Marketplace SaaS products.\n"
            "These are almost certainly not seller-account credentials. The "
            "Seller Entitlement Service must be deployed in the account that "
            "OWNS the listing — deployed anywhere else it refuses every "
            "activation, silently."
        )

    owned_ids = {p.entity_id for p in owned}
    missing = [p for p in product_ids if p not in owned_ids]
    if missing:
        inventory = "\n".join(
            f"    {p.entity_id}  {p.name} ({p.visibility})" for p in owned
        )
        raise SellerServiceError(
            f"Products NOT owned by {account_id}: {', '.join(missing)}\n\n"
            f"  SaaS products this account does own:\n{inventory}\n\n"
            "Refusing to deploy. SearchAgreements(PartyType=Proposer) only "
            "answers for the product's OWNER, so a service deployed here would "
            "refuse every activation for the unowned product(s) — returning an "
            "empty result rather than an error, and therefore failing silently."
        )

    return result


def _sam_override(key: str, value: str) -> str:
    """One ``Key=Value`` element for ``sam deploy --parameter-overrides``.

    SAM does **not** take each argv element literally. It re-tokenizes the string
    with its own quote-aware parser, and an *unquoted* value is truncated at the
    first double quote. Passing raw JSON therefore delivered a product registry of
    exactly ``{`` — and nothing surfaced it: the endpoint deployed clean, every
    activation was refused as "unknown product", and the service deliberately makes
    "unknown product" byte-identical to "not entitled" so as not to leak an
    existence oracle. A fully non-functional deployment looked perfectly healthy,
    including to the live security test.

    Wrapping in single quotes makes SAM take the value verbatim (verified against
    SAM CLI 1.142.1 by reading back the parsed overrides). The equally-effective
    alternative — escaping every inner ``"`` — is not used because it corrupts any
    value that legitimately contains an escaped quote.
    """
    if "'" in value:
        raise SellerServiceError(
            f"{key} contains a single quote, which cannot be passed through "
            "`sam deploy --parameter-overrides` safely. Remove it.\n"
            f"  value: {value}"
        )
    return f"{key}='{value}'"


def template_parameter_names(template_path: Path) -> set[str]:
    """The names in a CloudFormation/SAM template's top-level ``Parameters`` block.

    The source of truth for which overrides a template will accept. Used by
    :func:`validate_parameter_overrides` so the check is derived from the template
    rather than restated as a list that can drift away from it.

    CloudFormation short tags (``!Ref``, ``!Sub``, ``!GetAtt`` …) are not valid
    YAML, so a plain ``safe_load`` raises on every template in this repository. A
    multi-constructor maps every ``!`` tag to ``None``; nothing here reads a tagged
    value, only the parameter *keys*, so discarding them is lossless for this
    purpose.

    Raises ``SellerServiceError`` if the template cannot be read or parsed —
    silence would defeat the point of the check.
    """
    import yaml

    class _AnyTagLoader(yaml.SafeLoader):
        pass

    _AnyTagLoader.add_multi_constructor("!", lambda loader, suffix, node: None)

    try:
        document = yaml.load(  # nosec B506 - _AnyTagLoader derives from SafeLoader
            template_path.read_text(encoding="utf-8"), Loader=_AnyTagLoader
        )
    except (OSError, yaml.YAMLError) as exc:
        raise SellerServiceError(
            f"Could not read the parameters declared by {template_path}: {exc}"
        ) from exc
    if not isinstance(document, dict):
        raise SellerServiceError(
            f"{template_path} is not a CloudFormation template (parsed as "
            f"{type(document).__name__}, expected a mapping)."
        )
    parameters = document.get("Parameters") or {}
    if not isinstance(parameters, dict):
        raise SellerServiceError(
            f"{template_path} has a 'Parameters' section that is not a mapping."
        )
    return set(parameters)


def validate_parameter_overrides(overrides: list[str], template_path: Path) -> None:
    """Refuse a ``Key=Value`` override naming a parameter the template does not declare.

    Why this is a hard error rather than something CloudFormation would catch:
    **``sam deploy`` discards it silently.** ``merge_parameters``
    (``samcli/commands/deploy/deploy_context.py``) iterates the *template's*
    ``Parameters`` and emits a ``ParameterKey`` only for names it finds there, so an
    override for an undeclared name never reaches ``CreateChangeSet`` at all — no
    error, no warning, and the pre-deploy banner still prints the override as though
    it were applied. The parameter simply keeps its template default.

    Verified two ways against SAM CLI 1.142.1: by reading that function, and by
    pointing the deploy at a local endpoint and reading back the ``CreateChangeSet``
    it actually sent (one parameter, not two).

    That makes a misspelled override the worst kind of defect — a configuration the
    operator believes they set and did not — so the only place it can be caught is
    here, before the deploy runs. ``aws cloudformation deploy`` and the boto3
    ``create_change_set`` do reject unknown names, so the same mistake fails loudly
    on those paths; this check makes the ``sam`` path behave like them.
    """
    declared = template_parameter_names(template_path)
    undeclared = [
        override.partition("=")[0]
        for override in overrides
        if override.partition("=")[0] not in declared
    ]
    if undeclared:
        raise SellerServiceError(
            f"These parameter overrides name parameters {template_path} does not "
            f"declare: {', '.join(undeclared)}.\n"
            f"  the template declares: {', '.join(sorted(declared))}\n"
            "`sam deploy` would DISCARD them silently — the deploy succeeds and the "
            "parameter keeps its template default — so this is refused here instead."
        )


def build_sam_deploy_command(
    *,
    service_dir: Path,
    stack_name: str,
    region: str,
    product_registry_json: str,
    allowed_accounts: str = "",
    token_ttl_seconds: Optional[int] = None,
    agreement_region: str = DEFAULT_MARKETPLACE_REGION,
    guided: bool = False,
    extra_args: Optional[list[str]] = None,
) -> list[str]:
    """The `sam deploy` argv. Separated out so tests can assert it without AWS.

    Every override built here is checked against the parameters
    ``service_dir/template.yaml`` declares — see
    :func:`validate_parameter_overrides` for why that cannot be left to the deploy.

    ``region`` is where the STACK goes. ``agreement_region`` is where the deployed
    function calls the AWS Marketplace Agreement API, and it is deliberately a
    separate argument rather than being derived from ``region``: those are
    independent choices, and only one of them has a correct value today. Both
    ``agreement-marketplace`` and ``catalog.marketplace`` resolve in ``us-east-1``
    and nowhere else, so an agreement region copied from a stack deployed elsewhere
    names a host that does not exist — and the resulting failure is at *activation*,
    in a customer's account, long after a deploy that reported success.
    """
    # Compact the registry before quoting it. Two reasons: SAM's override parser
    # splits on whitespace, so a pretty-printed / multi-line JSON blob (an obvious
    # thing for an operator to paste when registering a second product) would be
    # shredded; and canonicalising here means the deployed value is byte-comparable
    # with what we read back after deploy.
    try:
        compact_registry = json.dumps(
            json.loads(product_registry_json), separators=(",", ":"), sort_keys=True
        )
    except ValueError as exc:
        raise SellerServiceError(
            f"--product-registry is not valid JSON: {exc}"
        ) from exc

    overrides = [_sam_override("ProductRegistryJson", compact_registry)]
    if allowed_accounts:
        overrides.append(_sam_override("AllowedAccounts", allowed_accounts))
    if token_ttl_seconds is not None:
        overrides.append(_sam_override("TokenTtlSeconds", str(token_ttl_seconds)))
    # `AgreementRegion`, matching the template. `MarketplaceAgreementRegion` is the
    # name in feature-platform/main-stack-extensions/template.yaml — a different
    # template — and passing it here set nothing at all.
    #
    # From `agreement_region`, NEVER from `region`. It used to be passed the deploy
    # region, which was harmless only because the override was being discarded: the
    # moment the name was corrected, `--region us-west-2` would have started setting
    # AGREEMENT_REGION=us-west-2, and `agreement-marketplace.us-west-2.amazonaws.com`
    # does not resolve, so every activation would fail. That invocation is reachable
    # — `--skip-ownership-check` returns from `preflight` before the Catalog client is
    # touched, so nothing else objects to a non-us-east-1 region.
    overrides.append(_sam_override("AgreementRegion", agreement_region))

    validate_parameter_overrides(overrides, service_dir / "template.yaml")

    cmd = [
        "sam",
        "deploy",
        "--template-file",
        str(service_dir / "template.yaml"),
        "--stack-name",
        stack_name,
        "--region",
        region,
        "--capabilities",
        "CAPABILITY_IAM",
        # The service has no user-facing bucket of its own; let SAM manage one.
        "--resolve-s3",
        "--no-fail-on-empty-changeset",
        "--parameter-overrides",
        *overrides,
    ]
    if guided:
        cmd.append("--guided")
    if extra_args:
        cmd.extend(extra_args)
    return cmd


def run_command(cmd: list[str], cwd: Optional[Path] = None) -> None:
    """Run a subprocess, raising SellerServiceError on failure."""
    try:
        # nosec B603 - argv is a fixed list built by build_sam_deploy_command()
        # with no shell=True, so there is no shell to inject into; each operator
        # value (stack name, region, product registry) is a single argv element
        # and cannot split into extra arguments. Inputs are the operator's own
        # CLI flags, not remote input.
        subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)  # nosec B603
    except FileNotFoundError as exc:
        raise SellerServiceError(
            f"`{cmd[0]}` not found. The AWS SAM CLI is required to deploy the "
            "seller service (same prerequisite as `idp-feature-cli publish`)."
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise SellerServiceError(
            f"`{' '.join(cmd[:2])}` failed with exit code {exc.returncode}."
        ) from exc


# ---------------------------------------------------------------------------
# Activation endpoint pointer (indirection)
# ---------------------------------------------------------------------------
#
# The activation endpoint URL contains the API Gateway REST API id, which AWS
# assigns. If the API is ever replaced — a stack rebuild, a region move, an
# account migration — the id changes, and every already-installed copy of the
# extension is running in a CUSTOMER's account where the seller cannot reach it to
# update a baked-in URL. That makes the URL permanent in the worst way.
#
# So the endpoint is published as a small pointer object next to `latest.json`,
# and the extension reads it at activation time rather than trusting only what was
# compiled in. Same pattern, and the same regional layout, as `latest.json`.
#
# SECURITY: the pointer carries NO key material, deliberately.
# --------------------------------------------------------
# The public verification key stays embedded in the published extension. If the
# pointer file also carried the key, then whoever can write to the artifact bucket
# could substitute both a hostile endpoint AND the key that validates its tokens —
# making the bucket a forgery trust root and the entitlement gate worthless.
#
# With key material excluded, a tampered pointer can only redirect the request to
# somewhere that cannot produce a signature verifying against the embedded key. The
# activation then fails closed, and the buyer-side grace period on the
# last-known-good token absorbs it. Worst case is denial of service, not free access.
#
# `signingKeyId` is therefore a HINT ONLY — for choosing among keys the extension
# already embeds during a rotation. It must never be treated as a key, or fetched
# from.

ACTIVATION_POINTER_FILENAME = "activation.json"
ACTIVATION_POINTER_SCHEMA_VERSION = "1.0"


def utc_now_iso() -> str:
    """Same format publisher._now_iso() writes into latest.json, so the two
    pointer objects are comparable by eye."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def activation_pointer_key(feature_id: str, s3_prefix: str = "") -> str:
    """S3 key for a feature's activation pointer, mirroring `latest.json`'s layout.

    Version-free and at the extension base, because it is a pointer: readers must
    resolve the *current* endpoint, not one pinned to a release.
    """
    base = f"extensions/{feature_id}/{ACTIVATION_POINTER_FILENAME}"
    prefix = s3_prefix.strip("/")
    return f"{prefix}/{base}" if prefix else base


def build_activation_pointer(
    *,
    activation_endpoint: str,
    signing_key_id: str = "",
    service_version: str = "",
    published_at: str = "",
) -> dict:
    """The pointer document. Pure, so its shape is a tested contract."""
    if not activation_endpoint.startswith("https://"):
        raise SellerServiceError(
            "activation endpoint must be an https URL, got: "
            f"{activation_endpoint!r}. Extensions send SigV4-signed credentials "
            "to it; plaintext http would expose them."
        )
    document = {
        "schemaVersion": ACTIVATION_POINTER_SCHEMA_VERSION,
        "activationEndpoint": activation_endpoint,
    }
    # Hint only — never key material. See the note above.
    if signing_key_id:
        document["signingKeyId"] = signing_key_id
    if service_version:
        document["serviceVersion"] = service_version
    if published_at:
        document["publishedAt"] = published_at
    return document


def publish_activation_pointer(
    *,
    s3_client: Any,
    bucket: str,
    feature_ids: list[str],
    document: dict,
    s3_prefix: str = "",
    make_public: bool = True,
) -> list[str]:
    """Write the pointer for each feature into one regional bucket.

    Returns the keys written. Public by default: the reader is an extension
    running in an arbitrary buyer account, exactly like the template and
    `latest.json` it sits beside. Public read is granted on each pointer object
    and nothing wider, through a bucket-policy statement written before the
    object, and never by an object ACL: S3's default Object Ownership
    (``BucketOwnerEnforced``) refuses every request that sets one (#3059). A
    bucket whose Block Public Access blocks public policies is refused before
    anything is written. With ``make_public=False`` the statement an earlier
    public publish added for each pointer is removed before the pointer is
    written, so the pointer is private again as it was when the grant was an ACL;
    a wider statement covering it (an extension's ``--public`` prefix grant) is
    not touched.
    """
    if "publicKey" in document or "publicKeyPem" in document or "key" in document:
        raise SellerServiceError(
            "refusing to publish key material in the activation pointer — that "
            "would make the artifact bucket a forgery trust root. The public "
            "verification key belongs embedded in the extension."
        )
    body = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
    keys = [activation_pointer_key(feature_id, s3_prefix) for feature_id in feature_ids]
    if make_public:
        from .pack import grant_public_read_on_objects

        try:
            grant_public_read_on_objects(s3_client, bucket, keys)
        except (RuntimeError, ValueError) as exc:
            raise SellerServiceError(str(exc)) from exc
    else:
        from .pack import revoke_public_read_on_objects

        try:
            revoke_public_read_on_objects(s3_client, bucket, keys)
        except RuntimeError as exc:
            raise SellerServiceError(str(exc)) from exc

    written = []
    for key in keys:
        try:
            s3_client.put_object(
                Bucket=bucket, Key=key, Body=body, ContentType="application/json"
            )
        except Exception as exc:  # noqa: BLE001
            raise SellerServiceError(
                f"could not write s3://{bucket}/{key}: {exc}"
            ) from exc
        written.append(key)
    return written


# ---------------------------------------------------------------------------
# Build-time trust material
# ---------------------------------------------------------------------------
#
# What an extension author needs, once per release, to bake into the bundle:
#
#   * the public verification key — EMBEDDED, so tokens are verified against
#     something an attacker cannot swap;
#   * `kid` — the value the service actually puts in the token's `kid` claim, so
#     the verifier can map a claim to one of the keys it embeds during a rotation;
#   * the activation endpoint — as the compiled-in fallback for when the runtime
#     pointer (`activation.json`) is unreachable.
#
# Note the deliberate asymmetry with the pointer file: the public key belongs
# HERE, in build-time material that ends up inside the published bundle, and NOT
# in the runtime pointer. Runtime-fetched key material would make the artifact
# bucket a forgery trust root; build-time embedded key material is exactly what
# stops it being one.

TRUST_BUNDLE_SCHEMA_VERSION = "1.0"
# nosec B105 - "RSASSA_PSS_SHA_256" is a KMS signing-algorithm NAME, not a
# credential. Bandit's hardcoded-password heuristic fires only because the
# identifier contains the substring "TOKEN". Nothing secret is expressible here:
# the value is echoed to buyers in every activation response, and the signing key
# never leaves KMS.
TOKEN_SIGNING_ALGORITHM = "RSASSA_PSS_SHA_256"  # nosec B105


def der_to_pem(der: bytes, label: str = "PUBLIC KEY") -> str:
    """Wrap DER bytes as PEM. KMS returns SubjectPublicKeyInfo DER; most verifier
    libraries want PEM, and doing the conversion here keeps a base64/openssl
    incantation out of every extension's release process."""
    import base64 as _b64
    import textwrap

    body = _b64.b64encode(der).decode("ascii")
    lines = textwrap.wrap(body, 64)
    return (
        f"-----BEGIN {label}-----\n" + "\n".join(lines) + f"\n-----END {label}-----\n"
    )


def fetch_signing_public_key(kms_client: Any, key_arn: str) -> bytes:
    """The SubjectPublicKeyInfo DER for the token signing key.

    Verifies the key is actually a signing key: exporting an ENCRYPT_DECRYPT key's
    public half here would produce a bundle that silently fails every
    verification.
    """
    try:
        resp = kms_client.get_public_key(KeyId=key_arn)
    except Exception as exc:  # noqa: BLE001
        raise SellerServiceError(
            f"Could not fetch the public key for {key_arn}: {exc}\n"
            "The caller needs kms:GetPublicKey on the signing key. Note the "
            "activation Lambda deliberately does NOT hold that permission — run "
            "this with your own seller credentials."
        ) from exc

    usage = str(resp.get("KeyUsage", ""))
    if usage != "SIGN_VERIFY":
        raise SellerServiceError(
            f"{key_arn} has KeyUsage {usage!r}, not SIGN_VERIFY. That is not the "
            "token signing key — a bundle built from it would fail every "
            "verification."
        )
    der = resp.get("PublicKey")
    if not der:
        raise SellerServiceError(f"KMS returned no public key for {key_arn}")
    return bytes(der)


def build_trust_bundle(
    *,
    activation_endpoint: str,
    kid: str,
    public_key_der: bytes,
    service_version: str = "",
    exported_at: str = "",
) -> dict:
    """Build-time trust material for one seller service. Pure, so its shape is a
    tested contract that the extension build can rely on."""
    if not kid:
        raise SellerServiceError(
            "kid is empty. It must be the signing key ARN, byte-identical to the "
            "`kid` claim the service puts in its tokens, or a verifier cannot map "
            "a token to the key that signed it."
        )
    return {
        "schemaVersion": TRUST_BUNDLE_SCHEMA_VERSION,
        "activationEndpoint": activation_endpoint,
        # Byte-identical to the token's `kid` claim (the Lambda uses the key ARN).
        "kid": kid,
        "signingAlgorithm": TOKEN_SIGNING_ALGORITHM,
        "publicKeyPem": der_to_pem(public_key_der),
        "serviceVersion": service_version,
        "exportedAt": exported_at,
    }


def verify_deployed_registry(
    *,
    cfn_client: Any,
    lambda_client: Any,
    stack_name: str,
    expected_product_ids: list[str],
) -> dict:
    """Read the registry back off the DEPLOYED function and confirm it survived.

    This exists because a mangled registry is invisible from the outside. The
    endpoint deploys clean, answers every request, and refuses every activation
    with the same body it uses for a genuine non-subscriber — so neither a smoke
    test nor the live security test can tell a correctly-configured service from
    one serving no products at all. The only reliable check is to look at what the
    function actually received. Raises rather than warns: shipping an endpoint that
    refuses all paying customers is worse than a failed deploy.
    """
    try:
        detail = cfn_client.describe_stack_resource(
            StackName=stack_name, LogicalResourceId="ActivateFunction"
        )
        function_name = detail["StackResourceDetail"]["PhysicalResourceId"]
        config = lambda_client.get_function_configuration(FunctionName=function_name)
    except Exception as exc:  # noqa: BLE001
        raise SellerServiceError(
            "Deployed, but could not read the activation function back to verify "
            f"the product registry: {exc}\n"
            "Check it by hand before announcing the endpoint: the registry must "
            "list every product you expect to serve."
        ) from exc

    raw = (
        (config.get("Environment") or {})
        .get("Variables", {})
        .get("PRODUCT_REGISTRY_JSON", "")
    )
    try:
        deployed = json.loads(raw)
        if not isinstance(deployed, dict):
            raise ValueError(f"expected a JSON object, got {type(deployed).__name__}")
    except ValueError as exc:
        raise SellerServiceError(
            f"The product registry did not survive deployment: {exc}\n"
            f"  the function received: {raw!r}\n"
            "Every activation will be refused as an unknown product — which is "
            "indistinguishable from 'not subscribed' from the caller's side, so "
            "this would not show up in testing. Do not announce this endpoint."
        ) from exc

    missing = [p for p in expected_product_ids if p not in deployed]
    if missing:
        raise SellerServiceError(
            f"These products are not in the DEPLOYED registry: {', '.join(missing)}\n"
            f"  the function received: {raw}\n"
            "Activation for them will be refused as an unknown product."
        )
    return deployed


def read_service_version(service_dir: Path) -> Optional[str]:
    """Read the ServiceVersion mapping value out of the template, if present.

    Deliberately a small text scan rather than a YAML parse: this runs before
    deploy purely to echo the version, and pulling in a YAML dependency (or
    tolerating CloudFormation's custom `!Ref`-style tags) for a cosmetic line
    would be a poor trade. Returns None if the shape isn't found.
    """
    try:
        lines = (service_dir / "template.yaml").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for i, line in enumerate(lines):
        if line.strip().startswith("ServiceVersion:"):
            for follow in lines[i + 1 : i + 4]:
                stripped = follow.strip()
                if stripped.startswith("Value:"):
                    return stripped.split("Value:", 1)[1].strip().strip("'\"")
    return None


# ---------------------------------------------------------------------------
# Activation roster reads
# ---------------------------------------------------------------------------


@dataclass
class ActivationRecord:
    buyer_account_id: str
    product_id: str
    last_outcome: str
    attempt_count: int
    granted_count: int
    first_attempt_at: str
    last_attempt_at: str
    free_tier: bool = False
    detail: str = ""
    service_version: str = ""

    @classmethod
    def from_item(cls, item: dict) -> "ActivationRecord":
        def _int(value: Any) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0

        return cls(
            buyer_account_id=str(item.get("buyerAccountId", "")),
            product_id=str(item.get("productId", "")),
            last_outcome=str(item.get("lastOutcome", "")),
            attempt_count=_int(item.get("attemptCount")),
            granted_count=_int(item.get("grantedCount")),
            first_attempt_at=str(item.get("firstAttemptAt", "")),
            last_attempt_at=str(item.get("lastAttemptAt", "")),
            free_tier=bool(item.get("lastFreeTier", False)),
            detail=str(item.get("lastDetail", "")),
            service_version=str(item.get("lastServiceVersion", "")),
        )


def resolve_stack_output(cfn_client: Any, stack_name: str, key: str) -> str:
    """Read one Output off the deployed seller-service stack.

    Lets the CLI find the roster table without the operator passing its name.
    """
    try:
        resp = cfn_client.describe_stacks(StackName=stack_name)
    except Exception as exc:  # noqa: BLE001
        raise SellerServiceError(
            f"Could not describe stack '{stack_name}': {exc}\n"
            "Is the Seller Entitlement Service deployed in this account/region? "
            "Deploy it with `idp-feature-cli seller-service deploy`."
        ) from exc
    for stack in resp.get("Stacks") or []:
        for output in stack.get("Outputs") or []:
            if output.get("OutputKey") == key:
                return str(output.get("OutputValue", ""))
    raise SellerServiceError(
        f"Stack '{stack_name}' has no output named '{key}'. It may predate the "
        "activation roster — redeploy with a current template."
    )


def fetch_activations(
    *,
    dynamodb_resource: Any,
    table_name: str,
    product_id: Optional[str] = None,
    buyer_account_id: Optional[str] = None,
    outcome: Optional[str] = None,
    since: Optional[str] = None,
) -> list[ActivationRecord]:
    """Read the activation roster, newest attempt first.

    Uses the ProductIndex GSI when filtering by product, and the table's own key
    when filtering by buyer — a Scan only when neither is given, which is the
    "show me everything" case and is fine for a roster of customers.
    """
    table = dynamodb_resource.Table(table_name)
    try:
        if product_id:
            resp = table.query(
                IndexName="ProductIndex",
                KeyConditionExpression="productId = :pid",
                ExpressionAttributeValues={":pid": product_id},
                ScanIndexForward=False,
            )
            items = resp.get("Items", [])
        elif buyer_account_id:
            resp = table.query(
                KeyConditionExpression="buyerAccountId = :bid",
                ExpressionAttributeValues={":bid": buyer_account_id},
            )
            items = resp.get("Items", [])
        else:
            items = []
            kwargs: dict = {}
            while True:
                resp = table.scan(**kwargs)
                items.extend(resp.get("Items", []))
                if "LastEvaluatedKey" not in resp:
                    break
                kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except Exception as exc:  # noqa: BLE001
        raise SellerServiceError(
            f"Could not read the activation roster: {exc}"
        ) from exc

    records = [ActivationRecord.from_item(i) for i in items]
    if outcome:
        records = [r for r in records if r.last_outcome == outcome]
    if since:
        records = [r for r in records if r.last_attempt_at >= since]
    records.sort(key=lambda r: r.last_attempt_at, reverse=True)
    return records
