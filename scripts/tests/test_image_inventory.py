# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda function is an image, or its stack's one image bootstrap.

The prebuilt-image design delivers every function as a container image built at
publish time and pinned by digest, with one exception per image-owning stack: the
bootstrap, an inline ``Code.ZipFile`` function that copies the images into the
stack's repository and so cannot itself be one of them. This module is the gate for
that rule, and it reads the templates through ``scripts/image_inventory.py``, the
canonical inventory, rather than restating any list of images.

Today most functions are still zip or inline, and the conversion lands in later work
packages. So the rule is enforced as a ratchet rather than switched off:

* ``PENDING_IMAGE_CONVERSION`` names, per template, every function not yet converted.
  It is compared with the inventory in **both** directions: a new zip or inline
  function fails as unaccounted, and a converted (or deleted) function that is still
  listed fails as stale. So the list must be shrunk as functions are converted, and
  growing it takes an edit to this file that a reviewer sees.
* ``test_every_function_is_an_image_or_the_image_bootstrap`` states the end state and
  is a strict ``xfail`` for as long as anything is pending. When the list is empty the
  condition is false and the test simply runs.
* A non-image function outside the pending list passes only if
  ``gate_premises.is_image_bootstrap`` holds for it, and at most
  ``BOOTSTRAP_EXEMPT_PER_STACK`` of those may sit in one template.

The inventory is also checked against today's build: in each template the image keys
the functions pull must equal ``DockerBuildRun.ExpectedImages`` and the images the
buildspec loop builds. That is the three-way equality #1088 asked for, which #2221 made
true for the unified stack. Here it is asserted through the canonical inventory, for
every template that still uses the legacy build.
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

import gate_premises
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import image_inventory  # noqa: E402

pytestmark = pytest.mark.unit

REPO_ROOT = gate_premises.REPO_ROOT

#: Functions not yet converted to images, per template: the backlog of the template
#: conversion work packages. Each member is one function, named by logical id under its
#: template. The reason is the same for every member and it is a fact about the plan, not
#: about the function: the design converts every function, and this one has not been
#: converted yet. Generated from the inventory when the gate was written; remove a member
#: when its function becomes an image, and never add one (a new function is written as an
#: image from the start).
PENDING_IMAGE_CONVERSION: dict[str, frozenset[str]] = {
    "feature-platform/confbench-testset/template.yaml": frozenset(
        {
            "FailFunction",
            "FeatureApiFunction",
            "FinalizeFunction",
            "IngestWorkerFunction",
            "PlannerFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/decision-model-decider/template.yaml": frozenset(
        {
            "DeciderImageBuildFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/feature-template/template.yaml": frozenset(
        {
            "FeatureApiFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/idp-data-generator/template.yaml": frozenset(
        {
            "AgentCoreRuntimeManagerFunction",
            "BootstrapProcessorFunction",
            "DockerBuildRunFunction",
            "FeatureApiFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/main-stack-extensions/template.yaml": frozenset(
        {
            "ApplyFeatureConfigPresetFunction",
            "CheckFeatureEntitlementFunction",
            "GetFeatureLaunchUrlFunction",
            "ListCatalogFeaturesFunction",
            "ListInstalledFeaturesFunction",
            "RegisterFeatureFunction",
            "RegisterFeatureHooksFunction",
            "SubscribeFeatureFunction",
            "UnsubscribeFeatureFunction",
        }
    ),
    "feature-platform/pii-anonymizer/template.yaml": frozenset(
        {
            "FeatureApiFunction",
            "PiiAnonymizerHookFunction",
            "PiiTokenizerFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/sample-feature/template.yaml": frozenset(
        {
            "FeatureApiFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/sample-health-insurance-review/template.yaml": frozenset(
        {
            "ClaimStatusHookFunction",
            "FeatureApiFunction",
            "UiDeployerFunction",
        }
    ),
    "feature-platform/seller-entitlement-service/template.yaml": frozenset(
        {
            "ActivateFunction",
        }
    ),
    "nested/api-resolvers/template.yaml": frozenset(
        {
            "AbortTestRunsResolverFunction",
            "AbortWorkflowResolverFunction",
            "AgentChatResolverFunction",
            "AgentRequestHandlerFunction",
            "BulkReviewResolverFunction",
            "BulkReviewWorkerFunction",
            "CircuitBreakerResolverFunction",
            "ConfigurationResolverFunction",
            "CopyToBaselineResolverFunction",
            "CreateDocumentResolverFunction",
            "DeleteAgentChatSessionFunction",
            "DeleteDocumentResolverFunction",
            "DeleteTestsResolverFunction",
            "DiscoveryUploadResolverFunction",
            "DocumentVersionsResolverFunction",
            "GetAgentChatMessagesFunction",
            "GetFileContentsResolverFunction",
            "GetSampleDocumentResolverFunction",
            "GetStepFunctionExecutionResolverFunction",
            "HttpApiDispatcherFunction",
            "ListAgentChatSessionsFunction",
            "ListAvailableAgentsFunction",
            "ListDocumentsByDateRangeResolverFunction",
            "ListDocumentsGSIResolverFunction",
            "NotificationsResolverFunction",
            "ProcessChangesResolverFunction",
            "QueryKnowledgeBaseResolverFunction",
            "ReprocessDocumentResolverFunction",
            "ReviewQueuesResolverFunction",
            "SendChatDocumentMessageResolverFunction",
            "SyncBdaIdpResolverFunction",
            "TestResultsResolverFunction",
            "TestRunnerFunction",
            "TestSetResolverFunction",
            "UploadResolverFunction",
            "ValueProtectionResolverFunction",
        }
    ),
    "nested/bedrockkb/template.yaml": frozenset(
        {
            "CreateOSSIndexLambdaFunction",
            "GetAdjustedStackNameFunction",
            "GetSeedUrlsFunction",
            "S3VectorManagerFunction",
            "StartIngestionJobFunction",
        }
    ),
    "nested/multi-doc-discovery/template.yaml": frozenset(
        {
            "DockerBuildRunFunction",
        }
    ),
    "nested/workflows/template.yaml": frozenset(
        {
            "DmnEngineFunction",
            "DocumentSignalFunction",
            "EngineBuildFunction",
            "WorkflowStepsFunction",
            "WorkflowTriggerFunction",
            "WorkflowsApiFunction",
        }
    ),
    "patterns/unified/template.yaml": frozenset(
        {
            "BDAOCRProjectFunction",
            "CodeBuildTrigger",
            "PipelineHooksDispatcherFunction",
            "TextractInsightsOCRProjectFunction",
        }
    ),
    "template.yaml": frozenset(
        {
            "AgentChatProcessorFunction",
            "AgentCoreGatewayManagerFunction",
            "AgentCoreMCPHandlerFunction",
            "AgentProcessorFunction",
            "ApiHandlerFunction",
            "BackfillTriggerFunction",
            "BackfillWorkerFunction",
            "BatchPreProcessorFunction",
            "BlueprintOptimizationFunction",
            "CalculateCapacityFunction",
            "CalculateCapacityResolverFunction",
            "ChatStreamProcessorFunction",
            "ChatWithDocumentProcessorFunction",
            "CircuitBreakerManagerFunction",
            "CognitoUserPoolEmailDomainVerifyFunction",
            "CompleteSectionReviewFunction",
            "ConfigurationCopyFunction",
            "CustomerManagedKmsKeyCheckFunction",
            "DashboardMergerFunction",
            "DataMartMigrationDispatcherFunction",
            "DataMartRollupFunction",
            "DiscoveryProcessorFunction",
            "ExternalIdPGroupMappingFunction",
            "ExtractBenchProDeployerFunction",
            "FccDatasetDeployerFunction",
            "FinetuningDeploymentHandlerFunction",
            "FinetuningJobCreatorFunction",
            "FinetuningJobStatusCheckerFunction",
            "FinetuningJobsResolverFunction",
            "FinetuningListDocumentsFunction",
            "FinetuningMergeDataFunction",
            "FinetuningProcessDocumentFunction",
            "GetDomainLambda",
            "InitializeConcurrencyTableLambda",
            "JobTracker",
            "LookupFunction",
            "McpCredentialManagerFunction",
            "McpDefaultCredentialFunction",
            "McpIdentityInterceptorFunction",
            "McpInterceptorAttachFunction",
            "MeteringHourMigrationFunction",
            "MultiDocDiscoveryPrepareFunction",
            "OcrBenchmarkDeployerFunction",
            "PostProcessingDecompressor",
            "QueueProcessor",
            "QueueSender",
            "ReadPreviousIDPPatternFunction",
            "ResolveOIDCClientSecretFunction",
            "ReviewQueueSweeperFunction",
            "RvlCdipNmpDeployerFunction",
            "SaveReportingDataFunctionV2",
            "StacknameCheckFunction",
            "StartUICodeBuild",
            "TestFileCopierFunction",
            "TestRunSweeperFunction",
            "TestSetBucketAutoDeleteFunction",
            "TestSetBucketNotificationFunction",
            "TestSetFileCopierFunction",
            "TestSetZipExtractorFunction",
            "UpdateConfigurationFunction",
            "UpdateSettingsFunction",
            "UserManagementFunction",
            "UserSyncFunction",
            "VersionCheckResolverFunction",
            "W2DatasetDeployerFunction",
            "WebUIClientOAuthUrlsFunction",
            "WorkflowTracker",
        }
    ),
}


#: The bootstrap carve-out, pinned: functions serving this custom-resource type may be
#: packaged as something other than an image, at most this many per template, and each
#: one only if ``gate_premises.is_image_bootstrap`` holds for it. A template declaring a
#: ``Custom::IdpImageBootstrap`` must have exactly this many, and a template that owns an
#: image repository with nothing left to convert must have one too.
BOOTSTRAP_EXEMPT_PER_STACK: dict[str, int] = {
    image_inventory.BOOTSTRAP_RESOURCE_TYPE: 1
}

#: Templates that declare Lambda functions but that the publisher neither packages nor
#: deploys as part of a stack, each with its own reason. The gate does not apply to them
#: because no published artifact contains them. Each member's premise is computed below
#: by two predicates (it is not a nested stack of the root template, and no publisher
#: component builds it), and the list is closed against content-based discovery.
TEMPLATES_NOT_IN_PUBLISH: dict[str, str] = {
    "notebooks/examples/demo-lambda/template.yml": (
        "a notebook's example Lambda, deployed by the notebook user from the notebook"
    ),
    "samples/lambda-hook-inference/template.yaml": (
        "the sample inference hook a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-bedrock-proxy/template.yaml": (
        "a sample hook (Bedrock proxy) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook/template.yaml": (
        "a sample OCR hook (Chandra) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-cohere-parse-hook/template.yaml": (
        "a sample parse hook (Cohere) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-mistral-ocr-hook/template.yaml": (
        "a sample OCR hook (Mistral) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-sagemaker-hook/template.yaml": (
        "a sample hook (SageMaker) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-w2-copy-consistency/template.yaml": (
        "a sample W-2 consistency hook a customer deploys into their own account"
    ),
    "scripts/security/live_checks/oidc_provider/template.yaml": (
        "throwaway test infrastructure for make verify-idp-federation, created and "
        "deleted by that target"
    ),
}


def _inventory() -> image_inventory.Inventory:
    return image_inventory.repository_inventory()


def _pending_members() -> set[str]:
    return {
        f"{template}#{logical_id}"
        for template, ids in PENDING_IMAGE_CONVERSION.items()
        for logical_id in ids
    }


def _non_image_disagreement(
    non_image: set[str], pending: set[str], bootstrap: set[str]
) -> tuple[list[str], list[str]]:
    """``(unaccounted, stale)``: the two directions the pending list can be wrong in."""
    unaccounted = sorted(non_image - pending - bootstrap)
    stale = sorted(pending - non_image)
    return unaccounted, stale


def _bootstraps(inventory: image_inventory.Inventory) -> set[str]:
    """Non-image, non-pending functions the bootstrap predicate holds for."""
    pending = _pending_members()
    return {
        record.member
        for record in inventory.non_image_functions()
        if record.member not in pending
        and gate_premises.is_image_bootstrap(record.member)[0]
    }


# --------------------------------------------------------------------------- #
# The template universe
# --------------------------------------------------------------------------- #


def test_the_inventory_reads_the_root_stack_and_every_nested_stack() -> None:
    templates = _inventory().templates
    assert templates[0] == image_inventory.ROOT_TEMPLATE
    nested = set(gate_premises.nested_stack_sources().values())
    assert nested, "the root template deploys no nested stack, which it does today"
    missing = sorted(nested - set(templates))
    assert not missing, f"nested stacks the inventory does not read: {missing}"
    assert len(templates) == len(set(templates)), (
        f"a template is read twice: {templates}"
    )


def _templates_declaring_functions() -> set[str]:
    out = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "discover_templates.sh"), "cfn"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    found: set[str] = set()
    for template in out:
        try:
            document = image_inventory.load_template(template)
        except Exception:  # an unparseable template is cfn-lint's to report
            continue
        resources = document.get("Resources") or {}
        if any(
            isinstance(body, dict)
            and body.get("Type") in image_inventory.FUNCTION_TYPES
            for body in resources.values()
        ):
            found.add(template)
    return found


def _universe_disagreement(
    declaring: set[str], inventoried: set[str], outside: set[str]
) -> tuple[list[str], list[str], list[str]]:
    """``(unaccounted, stale, both)`` for the template universe."""
    return (
        sorted(declaring - inventoried - outside),
        sorted(outside - declaring),
        sorted(outside & inventoried),
    )


def test_every_template_declaring_functions_is_inventoried_or_outside_the_publish() -> (
    None
):
    """Universe closure: a template is in exactly one of the two sets."""
    declaring = _templates_declaring_functions()
    assert len(declaring) > len(TEMPLATES_NOT_IN_PUBLISH), (
        f"content discovery found only {sorted(declaring)}, which cannot be the tree"
    )
    unaccounted, stale, both = _universe_disagreement(
        declaring, set(_inventory().templates), set(TEMPLATES_NOT_IN_PUBLISH)
    )
    assert not unaccounted, (
        "these templates declare Lambda functions and are neither read by the image "
        f"inventory nor listed in TEMPLATES_NOT_IN_PUBLISH: {unaccounted}. If the "
        "publisher deploys one, the inventory must read it (deploy it from the root "
        "template or put it under feature-platform/); otherwise list it with its reason."
    )
    assert not stale, (
        "TEMPLATES_NOT_IN_PUBLISH lists templates that no longer declare a Lambda "
        f"function or no longer exist: {stale}. Delete the stale entries."
    )
    assert not both, f"listed as outside the publish but inventoried: {both}"


@pytest.mark.parametrize("template", sorted(TEMPLATES_NOT_IN_PUBLISH))
def test_a_template_outside_the_publish_is_neither_nested_nor_built(
    template: str,
) -> None:
    """The two computed premises of each ``TEMPLATES_NOT_IN_PUBLISH`` member."""
    assert TEMPLATES_NOT_IN_PUBLISH[template].strip(), f"{template} has no reason"
    nested, why_nested = gate_premises.not_a_nested_stack_of_parent(template)
    assert nested, why_nested
    built, why_built = gate_premises.built_separately_from_main_stack(
        str(Path(template).parent)
    )
    assert built, why_built


# --------------------------------------------------------------------------- #
# Every function is an image or the bootstrap
# --------------------------------------------------------------------------- #


def test_the_inventory_finds_images_and_functions() -> None:
    inventory = _inventory()
    assert inventory.images, "the inventory found no image, which it does today"
    assert any(r.packaging != "image" for r in inventory.functions) or not (
        PENDING_IMAGE_CONVERSION
    ), (
        "nothing is pending in the inventory but PENDING_IMAGE_CONVERSION lists functions"
    )


def test_the_non_image_functions_are_exactly_the_pending_conversions() -> None:
    inventory = _inventory()
    for template in PENDING_IMAGE_CONVERSION:
        assert template in inventory.templates, (
            f"PENDING_IMAGE_CONVERSION names {template}, which the inventory does not "
            "read; the entry is stale"
        )
        assert PENDING_IMAGE_CONVERSION[template], (
            f"{template} has an empty pending set; delete the key instead"
        )
    non_image = {r.member for r in inventory.non_image_functions()}
    unaccounted, stale = _non_image_disagreement(
        non_image, _pending_members(), _bootstraps(inventory)
    )
    assert not unaccounted, (
        "these functions are not container images, are not in "
        "PENDING_IMAGE_CONVERSION, and are not a verified image bootstrap "
        f"(gate_premises.is_image_bootstrap): {unaccounted}. Write a new function as "
        "an image (PackageType: Image, ImageUri ${ImageRepositoryUri}@<IMAGE_DIGEST:"
        "<key>>, Metadata.IdpImage); the pending list may only shrink."
    )
    assert not stale, (
        "PENDING_IMAGE_CONVERSION lists functions that are now images or no longer "
        f"exist: {stale}. Delete them from the list so it cannot hide a regression."
    )


@pytest.mark.xfail(
    condition=bool(PENDING_IMAGE_CONVERSION),
    reason=(
        f"{sum(len(v) for v in PENDING_IMAGE_CONVERSION.values())} functions await "
        "conversion to images; PENDING_IMAGE_CONVERSION is the backlog"
    ),
    strict=True,
)
def test_every_function_is_an_image_or_the_image_bootstrap() -> None:
    inventory = _inventory()
    bootstraps = _bootstraps(inventory)
    offenders = sorted(
        r.member for r in inventory.non_image_functions() if r.member not in bootstraps
    )
    assert not offenders, f"functions that are not images: {offenders}"


def _declares(document: dict, resource_type: str) -> bool:
    return any(
        isinstance(r, dict) and r.get("Type") == resource_type
        for r in (document.get("Resources") or {}).values()
    )


def _bootstrap_count_problems(
    documents: dict[str, dict], bootstraps: set[str], pending: set[str], limit: int
) -> list[str]:
    """Templates with more bootstraps than the pin, or fewer than they need."""
    per_template = Counter(member.split("#", 1)[0] for member in bootstraps)
    problems = [
        f"{t} has {n} image bootstraps, more than the pinned {limit}"
        for t, n in sorted(per_template.items())
        if n > limit
    ]
    for template, document in documents.items():
        needs = _declares(document, image_inventory.BOOTSTRAP_RESOURCE_TYPE) or (
            _declares(document, image_inventory.REPOSITORY_TYPE)
            and template not in pending
        )
        if needs and per_template.get(template, 0) != limit:
            problems.append(
                f"{template} declares a {image_inventory.BOOTSTRAP_RESOURCE_TYPE} or owns "
                f"an image repository with nothing left to convert, so it needs exactly "
                f"{limit} verified image bootstrap; it has {per_template.get(template, 0)}"
            )
    return problems


def test_the_bootstrap_count_per_stack_is_pinned() -> None:
    inventory = _inventory()
    documents = {t: image_inventory.load_template(t) for t in inventory.templates}
    problems = _bootstrap_count_problems(
        documents,
        _bootstraps(inventory),
        set(PENDING_IMAGE_CONVERSION),
        BOOTSTRAP_EXEMPT_PER_STACK[image_inventory.BOOTSTRAP_RESOURCE_TYPE],
    )
    assert not problems, (
        "A stack has one image repository and one bootstrap that fills it: "
        + "; ".join(problems)
    )


def test_the_bootstrap_count_rule_goes_red_in_each_direction() -> None:
    repo = {"Resources": {"R": {"Type": image_inventory.REPOSITORY_TYPE}}}
    boot = {"Resources": {"B": {"Type": image_inventory.BOOTSTRAP_RESOURCE_TYPE}}}
    # Two bootstraps in one stack: over the pin.
    assert _bootstrap_count_problems({}, {"t#A", "t#B"}, set(), 1)
    # A repository with nothing pending and no bootstrap: under it.
    assert _bootstrap_count_problems({"t": repo}, set(), set(), 1)
    # The same repository while conversion is pending: nothing required yet.
    assert not _bootstrap_count_problems({"t": repo}, set(), {"t"}, 1)
    # A declared bootstrap resource with no verified function behind it.
    assert _bootstrap_count_problems({"t": boot}, set(), {"t"}, 1)
    assert not _bootstrap_count_problems({"t": boot}, {"t#B"}, {"t"}, 1)


def _inline_imports() -> dict[str, set[str]]:
    """``{top-level module: {member, ...}}`` over every inline function inventoried."""
    found: dict[str, set[str]] = {}
    for record in _inventory().non_image_functions():
        resource = (
            image_inventory.load_template(record.template).get("Resources") or {}
        )[record.logical_id]
        code = image_inventory.inline_code(resource)
        if code is None:
            continue
        try:
            modules = image_inventory.imported_modules(code)
        except SyntaxError:
            continue
        for module in modules:
            found.setdefault(module.split(".", 1)[0], set()).add(record.member)
    return found


@pytest.mark.parametrize(
    "module", sorted(image_inventory.BOOTSTRAP_ALLOWED_THIRD_PARTY)
)
def test_each_allowed_bootstrap_import_is_used_by_inline_code(module: str) -> None:
    """Non-vacuity, per member of ``BOOTSTRAP_ALLOWED_THIRD_PARTY``.

    Each module the bootstrap may import beyond the standard library must be one that
    inline code in these templates imports today with nothing packaged beside it,
    which is the evidence in this tree that the managed runtime supplies it. A member
    no inline function imports shields nothing and is deleted.
    """
    users = _inline_imports().get(module, set())
    assert users, (
        f"BOOTSTRAP_ALLOWED_THIRD_PARTY allows {module!r}, and no inline function in the "
        "inventoried templates imports it, so the entry shields nothing. Delete it."
    )


# --------------------------------------------------------------------------- #
# The inventory against today's build
# --------------------------------------------------------------------------- #


def _legacy_keys(template: str) -> set[str]:
    return {
        r.image_key
        for r in _inventory().functions
        if r.template == template and r.image_form == "legacy-tag" and r.image_key
    }


def _templates_with_legacy_build() -> list[str]:
    return [
        t
        for t in _inventory().templates
        if image_inventory.expected_images(image_inventory.load_template(t))
    ]


def test_the_legacy_build_comparison_is_not_vacuous_while_the_legacy_build_exists() -> (
    None
):
    if not any(r.image_form == "legacy-tag" for r in _inventory().functions):
        pytest.skip("no template uses the legacy image build any more")
    assert "patterns/unified/template.yaml" in _templates_with_legacy_build(), (
        "the unified stack builds images today, and no ExpectedImages was read from it"
    )


def _build_disagreement(pulled: set[str], listed: list[str]) -> list[str]:
    """Each direction of ``pulled`` versus ``listed``, and any duplicate in ``listed``."""
    problems = [f"pulled, not listed: {k}" for k in sorted(pulled - set(listed))]
    problems += [f"listed, not pulled: {k}" for k in sorted(set(listed) - pulled)]
    problems += [f"listed twice: {k}" for k, n in Counter(listed).items() if n > 1]
    return problems


@pytest.mark.parametrize("template", _templates_with_legacy_build())
def test_the_inventory_equals_expected_images_and_the_buildspec(template: str) -> None:
    """Pulled (the inventory), expected (``ExpectedImages``) and built (the buildspec)."""
    document = image_inventory.load_template(template)
    pulled = _legacy_keys(template)
    for resource, listed in image_inventory.expected_images(document).items():
        problems = _build_disagreement(pulled, listed)
        assert not problems, f"{template}: {resource}.ExpectedImages: {problems}"
    for buildspec in image_inventory.buildspec_files(document):
        built = image_inventory.buildspec_loop_images(buildspec)
        problems = _build_disagreement(pulled, built)
        assert not problems, f"{template}: {buildspec} build loop: {problems}"


# --------------------------------------------------------------------------- #
# The checks above go red on a broken input
# --------------------------------------------------------------------------- #


def test_an_unlisted_zip_function_is_reported_as_unaccounted() -> None:
    unaccounted, stale = _non_image_disagreement(
        {"t.yaml#A", "t.yaml#New"}, {"t.yaml#A"}, set()
    )
    assert unaccounted == ["t.yaml#New"] and stale == []


def test_a_converted_function_still_listed_is_reported_as_stale() -> None:
    unaccounted, stale = _non_image_disagreement(set(), {"t.yaml#A"}, set())
    assert unaccounted == [] and stale == ["t.yaml#A"]


def test_a_verified_bootstrap_is_neither() -> None:
    assert _non_image_disagreement({"t.yaml#Boot"}, set(), {"t.yaml#Boot"}) == ([], [])


def test_a_template_outside_both_sets_is_reported() -> None:
    assert _universe_disagreement({"a", "b"}, {"a"}, set()) == (["b"], [], [])
    assert _universe_disagreement({"a"}, {"a"}, {"gone"}) == ([], ["gone"], [])
    assert _universe_disagreement({"a"}, {"a"}, {"a"}) == ([], [], ["a"])


def test_the_build_comparison_reports_both_directions_and_duplicates() -> None:
    assert _build_disagreement({"a", "b"}, ["a", "c", "c"]) == [
        "pulled, not listed: b",
        "listed, not pulled: c",
        "listed twice: c",
    ]
    assert _build_disagreement({"a"}, ["a"]) == []


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


_SYNTHETIC = """\
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  Repo:
    Type: AWS::ECR::Repository
  Converted:
    Type: AWS::Serverless::Function
    Metadata:
      IdpImage: {source: src/lambda/a, recipe: python}
    Properties:
      PackageType: Image
      ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"
  Sibling:
    Type: AWS::Lambda::Function
    Metadata:
      IdpImage: {source: src/lambda/a, recipe: python}
    Properties:
      PackageType: Image
      Code:
        ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"
  Legacy:
    Type: AWS::Serverless::Function
    Properties:
      PackageType: Image
      ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"
  Zipped:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: src/z
      Handler: index.handler
  Inline:
    Type: AWS::Serverless::Function
    Properties:
      InlineCode: "def handler(e, c): pass"
  Boot:
    Type: AWS::Lambda::Function
    Properties:
      Code:
        ZipFile: |
          import json
          import boto3
          def handler(event, context):
              return json.dumps({})
  BootRun:
    Type: Custom::IdpImageBootstrap
    Properties:
      ServiceToken: !GetAtt Boot.Arn
"""


def test_the_inventory_reads_both_image_forms_and_every_packaging(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "t.yaml", _SYNTHETIC)
    inventory = image_inventory.build_inventory(tmp_path, ["t.yaml"])
    packaging = {r.logical_id: r.packaging for r in inventory.functions}
    assert packaging == {
        "Converted": "image",
        "Sibling": "image",
        "Legacy": "image",
        "Zipped": "zip",
        "Inline": "inline",
        "Boot": "inline",
    }
    images = {(i.key, i.form): i.users for i in inventory.images}
    assert images == {
        ("a", "digest"): ("t.yaml#Converted", "t.yaml#Sibling"),
        ("b-function", "legacy-tag"): ("t.yaml#Legacy",),
    }


def test_the_bootstrap_predicate_accepts_a_well_formed_bootstrap(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "t.yaml", _SYNTHETIC)
    document = image_inventory.load_template("t.yaml", tmp_path)
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert holds, why


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (("import json\n", "import requests\n"), "imports ['requests']"),
        (("Type: Custom::IdpImageBootstrap", "Type: Custom::Other"), "serves 0"),
        (
            (
                "  Boot:\n    Type: AWS::Lambda::Function",
                "  Boot:\n    Type: AWS::Serverless::Function",
            ),
            "is 'AWS::Serverless::Function'",
        ),
    ],
    ids=["third-party-import", "not-serving-a-bootstrap", "not-a-plain-lambda"],
)
def test_the_bootstrap_predicate_refuses_a_broken_bootstrap(
    tmp_path: Path, change: tuple[str, str], expected: str
) -> None:
    old, new = change
    assert old in _SYNTHETIC
    _write(tmp_path, "t.yaml", _SYNTHETIC.replace(old, new))
    document = image_inventory.load_template("t.yaml", tmp_path)
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert not holds and expected in why, why


def test_a_second_custom_resource_on_the_bootstrap_is_refused(tmp_path: Path) -> None:
    extra = "  Other:\n    Type: Custom::Other\n    Properties:\n      ServiceToken: !GetAtt Boot.Arn\n"
    _write(tmp_path, "t.yaml", _SYNTHETIC + extra)
    document = image_inventory.load_template("t.yaml", tmp_path)
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert not holds and "Other (Custom::Other)" in why, why


def test_a_bootstrap_built_from_the_code_token_is_judged_by_its_sources(
    tmp_path: Path,
) -> None:
    text = _SYNTHETIC.replace(
        "ZipFile: |\n          import json\n          import boto3\n"
        "          def handler(event, context):\n              return json.dumps({})\n",
        f'ZipFile: "{image_inventory.BOOTSTRAP_CODE_TOKEN}"\n',
    )
    assert image_inventory.BOOTSTRAP_CODE_TOKEN in text
    _write(tmp_path, "t.yaml", text)
    document = image_inventory.load_template("t.yaml", tmp_path)
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert not holds and "absent" in why, why
    first, second = image_inventory.BOOTSTRAP_CODE_SOURCES
    _write(tmp_path, first, "import hashlib\nimport boto3\n")
    _write(
        tmp_path,
        second,
        "from idp_sdk._core.oci_ecr import copy\nimport urllib.request\n",
    )
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert holds, why
    _write(tmp_path, second, "import idp_common\n")
    holds, why = image_inventory.bootstrap_verdict("t.yaml", document, "Boot", tmp_path)
    assert not holds and "idp_common" in why, why


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "    Metadata:\n      IdpImage: {source: src/lambda/a, recipe: python}\n    Properties:\n      PackageType: Image\n      ImageUri",
            "    Properties:\n      PackageType: Image\n      ImageUri",
            "no Metadata.IdpImage",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            "ImageUri: !GetAtt X.Uri",
            "not a string",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            'ImageUri: "public.ecr.aws/x/y:latest"',
            "cannot read it",
        ),
        (
            "IdpImage: {source: src/lambda/a, recipe: python}\n    Properties:\n      PackageType: Image\n      Code",
            "IdpImage: {source: src/lambda/other, recipe: python}\n    Properties:\n      PackageType: Image\n      Code",
            "disagree on how it is built",
        ),
    ],
    ids=[
        "digest-without-metadata",
        "computed-uri",
        "unreadable-uri",
        "conflicting-sources",
    ],
)
def test_an_unreadable_image_function_is_refused_rather_than_skipped(
    tmp_path: Path, old: str, new: str, expected: str
) -> None:
    assert old in _SYNTHETIC
    _write(tmp_path, "t.yaml", _SYNTHETIC.replace(old, new, 1))
    with pytest.raises(image_inventory.InventoryError, match=expected):
        image_inventory.build_inventory(tmp_path, ["t.yaml"])


def test_a_globals_package_type_is_honoured(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "t.yaml",
        "Globals:\n  Function:\n    PackageType: Image\nResources:\n  F:\n"
        "    Type: AWS::Serverless::Function\n    Properties:\n"
        '      ImageUri: !Sub "${Repo.RepositoryUri}:k-${V}"\n',
    )
    (record,) = image_inventory.build_inventory(tmp_path, ["t.yaml"]).functions
    assert (record.packaging, record.image_key) == ("image", "k")


def test_a_buildspec_loop_variable_without_an_export_is_refused(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "b.yml",
        'phases:\n  build:\n    commands:\n      - export FUNCTION_a="x/a_function"\n'
        "      - for func_var in FUNCTION_a FUNCTION_b; do echo; done\n",
    )
    with pytest.raises(image_inventory.InventoryError, match="FUNCTION_b"):
        image_inventory.buildspec_loop_images("b.yml", tmp_path)
    _write(
        tmp_path,
        "b.yml",
        'phases:\n  build:\n    commands:\n      - export FUNCTION_a="x/a_function"\n'
        "      - for func_var in FUNCTION_a; do echo; done\n",
    )
    assert image_inventory.buildspec_loop_images("b.yml", tmp_path) == ["a-function"]
