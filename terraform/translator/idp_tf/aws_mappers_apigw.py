"""Hand-written CloudFormation -> hashicorp/aws mappings: apigw family.

API Gateway REST APIs and their parts: the API, resources, methods (with their
integration and responses), authorizers, gateway responses, deployments, stages
(with their method settings) and the Region's account settings.

See ``aws_mappers`` for the spec format and ``mapper_registry`` for the
adoption contract every type here must meet. Every type here was ``awscc`` in
earlier releases, so each mapper declares the import id of every resource it
writes, as a template over the old ``awscc`` resource's state attributes
(snake_case names from ``schemas/awscc.json``). Import id formats are the aws
provider's importers (6.72.0): ``<rest-api-id>`` for an API,
``<rest-api-id>/<id>`` for a resource, authorizer and deployment,
``<rest-api-id>/<response-type>`` for a gateway response,
``<rest-api-id>/<stage-name>`` for a stage, ``<rest-api-id>/<resource-id>/
<http-method>`` for a method and its integration, the same plus
``/<status-code>`` for a method or integration response, and the account id
for the account settings.

How the entries of ``translate.py`` for these types are carried over:

* ``AWSCC_REF_ATTR`` (``authorizer_id``, ``deployment_id``, ``resource_id``,
  ``stage_name``): CloudFormation's ``Ref`` of an authorizer, deployment and
  resource is that id, which is the aws provider's ``id``; of a stage it is the
  stage name, ``stage_name``.
* ``AWSCC_PROPERTY_FIXUPS`` ``("AWS::ApiGateway::Stage", "AccessLogSetting")``
  ``bare_log_group_arn`` is kept: the stage stores its access-log destination
  without the ``:*`` CloudFormation's log-group ``Arn`` carries (#2006), and the
  aws stage resource reads the destination back verbatim, so the same rewrite
  is applied before rendering (:func:`_stage_props`).
* ``AWSCC_PROPERTY_FIXUPS`` ``("AWS::ApiGateway::Method", "Integration")``
  ``drop_empty_templates`` is deliberately *not* applied. API Gateway returns an
  empty response template as a key with a ``null`` value. Cloud Control's model
  dropped such a key, which is why awscc needed the rewrite; the aws provider
  reads the response through the Go SDK, which keeps the key with ``""``
  (``awsRestjson1_deserializeDocumentMapOfStringToString``), so the template as
  written (``application/json: ""``) is what is read back. Dropping it would make
  every plan add it. This is inferred from the SDK and provider source, not
  measured on a live re-plan.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from . import hcl
from .aws_mappers import (
    Lifecycle,
    SpecMapper,
    _if_leaves,
    render_spec,
    translator_lifecycle,
)
from .awscc_schema import Hint
from .translate import NO_VALUE, TranslationError, is_intrinsic

if TYPE_CHECKING:
    from .aws_mappers import Spec
    from .translate import Plan, Translator

#: A map of strings whose values are rendered with the translator's string rule,
#: which sends a value that parses as JSON minified. Mapping templates are
#: written as JSON text, and the awscc path deployed them minified, so this keeps
#: an adopted integration's templates exactly as they are.
STR_MAP = Hint("map", el=Hint("str"))


def _template_map(tr: Translator, v: Any) -> str:
    return tr.expr(v, STR_MAP)


def _json_doc(tr: Translator, v: Any) -> str:
    """A JSON document attribute, with each ``Fn::If`` branch encoded on its own
    and an ``AWS::NoValue`` branch as ``null`` (``jsonencode`` of the whole
    ``Fn::If`` would encode the null branch as the string ``"null"``)."""
    if isinstance(v, dict) and set(v) == {"Fn::If"}:
        cond, a, b = v["Fn::If"]
        return f"({tr.cond_ref(cond)} ? {_json_doc(tr, a)} : {_json_doc(tr, b)})"
    if v == NO_VALUE:
        return "null"
    if isinstance(v, str) or is_intrinsic(v):
        return tr.expr(v)
    return f"jsonencode({tr.expr(v, json_ctx=True)})"


def _count(tr: Translator, plan: Plan, guard: str = "true") -> list[str]:
    """The ``count`` line of a resource written beside the plan's own: the
    plan's condition and, for a value under an ``Fn::If``, that branch's guard."""
    guards = [g for g in (guard,) if g != "true"]
    if plan.condition:
        guards.insert(0, tr.cond_ref(plan.condition))
    if not guards:
        return []
    return [f"count = ({' && '.join(guards)}) ? 1 : 0"]


def _idx(plan: Plan) -> str:
    return "[count.index]" if plan.condition else ""


def _literal(v: Any, where: str) -> str:
    if not isinstance(v, (str, int)) or isinstance(v, bool):
        raise TranslationError(f"{where}: must be a literal, not {v!r}")
    return str(v)


def _label(text: str) -> str:
    """A Terraform label suffix for a literal key (a status code, a method path)."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "all"


# ----------------------------------------------------------------- REST API
#: The shorthand a REST API resource policy may name its own API by. API Gateway
#: stores it expanded to ``arn:<partition>:execute-api:<region>:<account>:<api id>/``,
#: so a policy written with it differs from what the provider reads back, and every
#: plan after the apply wanted to update the policy again (measured on the workflows
#: stack's IAM-authorized API after a live upgrade). The API id cannot be named in
#: the API's own policy, so it is written as ``*``, which API Gateway stores as given
#: (measured) and which, in a policy attached to one API, names that API.
EXECUTE_API_SHORTHAND = "execute-api:/"
EXECUTE_API_EXPANDED = (
    "arn:${AWS::Partition}:execute-api:${AWS::Region}:${AWS::AccountId}:*/"
)


def expand_execute_api_shorthand(x: Any) -> Any:
    """``x`` with every literal string that starts with :data:`EXECUTE_API_SHORTHAND`
    rewritten as an ``Fn::Sub`` of the full ARN with a wildcard API id."""
    if isinstance(x, str) and x.startswith(EXECUTE_API_SHORTHAND):
        rest = x[len(EXECUTE_API_SHORTHAND) :]
        return {"Fn::Sub": EXECUTE_API_EXPANDED + rest.replace("${", "${!")}
    if isinstance(x, dict) and set(x) == {"Fn::Sub"}:
        # A template already: expand at its head, and keep its variables as they are.
        sub = x["Fn::Sub"]
        if isinstance(sub, str) and sub.startswith(EXECUTE_API_SHORTHAND):
            return {"Fn::Sub": EXECUTE_API_EXPANDED + sub[len(EXECUTE_API_SHORTHAND) :]}
        if (
            isinstance(sub, list)
            and sub
            and isinstance(sub[0], str)
            and sub[0].startswith(EXECUTE_API_SHORTHAND)
        ):
            head = EXECUTE_API_EXPANDED + sub[0][len(EXECUTE_API_SHORTHAND) :]
            return {"Fn::Sub": [head, *sub[1:]]}
        return x
    if isinstance(x, list):
        return [expand_execute_api_shorthand(v) for v in x]
    if isinstance(x, dict):
        return {k: expand_execute_api_shorthand(v) for k, v in x.items()}
    return x


@dataclass
class RestApiMapper(SpecMapper):
    """``aws_api_gateway_rest_api``. ``Policy`` is a JSON document that the
    templates choose with ``Fn::If`` (absent for a regional API), rendered per
    branch. A template that defines the API by ``Body`` (SAM's
    ``AWS::Serverless::Api``) sets no ``Name``; CloudFormation then names the API
    after the body's ``info.title``, and the provider requires ``name``, so the
    title is the name, as the provider's own documentation describes.

    ``body`` and ``parameters`` are never read back by the provider. An adopted
    API that has a body is therefore updated once after the import (one
    ``PutRestApi`` of the same definition, in ``overwrite`` mode), which is an
    in-place update; no argument of this resource forces a replacement.

    ``policy`` is optional and computed, so the ``null`` of an ``Fn::If`` branch
    that drops the policy leaves a policy already set in place: an API moved from
    private to regional keeps its old resource policy, where CloudFormation would
    remove it. No re-plan shows a diff for it."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        policy = props.pop("Policy", None)
        lines = render_spec(tr, self.spec, props, plan.logical_id)
        if "Name" not in props:
            body = props.get("Body")
            title = (
                body.get("info", {}).get("title")
                if isinstance(body, dict) and not is_intrinsic(body)
                else None
            )
            if title is None:
                raise TranslationError(
                    f"{plan.logical_id}: a REST API needs Name, or a Body whose "
                    "info.title names it"
                )
            lines.insert(0, f"name = {tr.expr(title)}")
        if policy is not None:
            policy = expand_execute_api_shorthand(policy)
            lines.append(f"policy = {_json_doc(tr, policy)}")
        head, tail = tr.meta_lines(plan, res)
        life = Lifecycle()
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"',
            head + lines + tail + life.lines(),
        )


REST_API = RestApiMapper(
    tf_type="aws_api_gateway_rest_api",
    # Ref is the REST API id.
    ref_attr="id",
    attrs={"RootResourceId": "root_resource_id", "RestApiId": "id"},
    import_id="{rest_api_id}",
    spec={
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "Body": ("json", "body"),
        "Parameters": ("map", "parameters"),
        "BinaryMediaTypes": ("attr", "binary_media_types"),
        "EndpointConfiguration": (
            "block",
            "endpoint_configuration",
            {
                "Types": ("attr", "types"),
                "VpcEndpointIds": ("attr", "vpc_endpoint_ids"),
            },
        ),
        "Tags": ("tags", "tags"),
        # Policy is rendered by RestApiMapper.emit; listed so that the
        # safety walk and the property check know it.
        "Policy": ("json", "policy"),
    },
)

# ----------------------------------------------------------------- resource
RESOURCE = SpecMapper(
    tf_type="aws_api_gateway_resource",
    # Ref is the resource id alone, the provider's id.
    ref_attr="id",
    attrs={"ResourceId": "id"},
    import_id="{rest_api_id}/{resource_id}",
    spec={
        "RestApiId": ("attr", "rest_api_id"),
        "ParentId": ("attr", "parent_id"),
        "PathPart": ("attr", "path_part"),
    },
)

# --------------------------------------------------------------- authorizer
AUTHORIZER = SpecMapper(
    tf_type="aws_api_gateway_authorizer",
    # Ref is the authorizer id, the provider's id.
    ref_attr="id",
    attrs={"AuthorizerId": "id"},
    import_id="{rest_api_id}/{authorizer_id}",
    # The provider replaces an authorizer moved between COGNITO_USER_POOLS and
    # TOKEN/REQUEST (its CustomizeDiff); CloudFormation updates it in place.
    force_new=("Type",),
    spec={
        "Name": ("attr", "name"),
        "RestApiId": ("attr", "rest_api_id"),
        "Type": ("attr", "type"),
        "IdentitySource": ("attr", "identity_source"),
        "IdentityValidationExpression": ("attr", "identity_validation_expression"),
        "ProviderARNs": ("attr", "provider_arns"),
        "AuthorizerUri": ("attr", "authorizer_uri"),
        "AuthorizerCredentials": ("attr", "authorizer_credentials"),
        # The provider's default (300) is CloudFormation's.
        "AuthorizerResultTtlInSeconds": ("attr", "authorizer_result_ttl_in_seconds"),
    },
)

# ------------------------------------------------------------------- account
ACCOUNT = SpecMapper(
    tf_type="aws_api_gateway_account",
    # CloudFormation's Ref is an opaque physical id; templates use it only to
    # order other resources after the setting (a tag value). The provider's
    # ``id`` (the account id) keeps that ordering: it is a reference to this
    # resource. A tag holding the old value is updated in place.
    ref_attr="id",
    attrs={},
    # The account settings are one per account and Region; the provider's
    # importer takes the account id.
    import_id="{account_id}",
    spec={"CloudWatchRoleArn": ("attr", "cloudwatch_role_arn")},
)
# DeletionPolicy: Retain on the template's ApiGatewayAccount puts this address in
# retainedAddresses, as it did on the awscc path: `idp-cli delete --terraform`
# removes it from state before destroying, and `idp-cli deploy --terraform`
# refuses a plan that deletes it. That matters more here than it did on awscc:
# hashicorp/aws 6.x clears the Region's CloudWatch role when it destroys this
# resource, for every REST API in the Region.


# ------------------------------------------------------------------- method
INTEGRATION_SPEC: Spec = {
    "Type": ("attr", "type"),
    "IntegrationHttpMethod": ("attr", "integration_http_method"),
    "Uri": ("attr", "uri"),
    "Credentials": ("attr", "credentials"),
    "ContentHandling": ("attr", "content_handling"),
    "PassthroughBehavior": ("attr", "passthrough_behavior"),
    "RequestParameters": ("map", "request_parameters"),
    "RequestTemplates": ("templates", "request_templates"),
    # The provider's default (29000) is API Gateway's.
    "TimeoutInMillis": ("attr", "timeout_milliseconds"),
}
INTEGRATION_RESPONSE_SPEC: Spec = {
    "SelectionPattern": ("attr", "selection_pattern"),
    "ContentHandling": ("attr", "content_handling"),
    "ResponseParameters": ("map", "response_parameters"),
    "ResponseTemplates": ("templates", "response_templates"),
}
METHOD_RESPONSE_SPEC: Spec = {
    "ResponseParameters": ("map", "response_parameters"),
}
METHOD_SPEC: Spec = {
    "RestApiId": ("attr", "rest_api_id"),
    "ResourceId": ("attr", "resource_id"),
    "HttpMethod": ("attr", "http_method"),
    "AuthorizationType": ("attr", "authorization"),
    "AuthorizerId": ("attr", "authorizer_id"),
    "RequestParameters": ("map", "request_parameters"),
}


def _render(tr: Translator, spec: Spec, props: dict[str, Any], where: str) -> list:
    """render_spec plus ``templates``: a map of mapping templates (STR_MAP)."""
    plain = {k: v for k, v in props.items() if spec.get(k, ("",))[0] != "templates"}
    lines = render_spec(tr, spec, plain, where)
    for k, v in props.items():
        entry = spec.get(k)
        if entry is not None and entry[0] == "templates":
            lines.append(f"{entry[1]} = {_template_map(tr, v)}")
    return lines


class MethodMapper:
    """One method becomes ``aws_api_gateway_method``, its
    ``aws_api_gateway_integration``, one ``aws_api_gateway_method_response`` per
    ``MethodResponses`` entry and one ``aws_api_gateway_integration_response``
    per ``IntegrationResponses`` entry, each response labelled by its status
    code (its identity, so a reordered list changes nothing). Anything that
    waits for the method (a deployment's ``DependsOn``) waits for all of them,
    as it waits for CloudFormation's single resource."""

    tf_type = "aws_api_gateway_method"
    ref_attr = "id"
    #: The provider replaces the integration for these; CloudFormation updates
    #: the method in place. A status code is a response's address.
    force_new = (
        "Integration/Type",
        "Integration/Credentials",
        "Integration/IntegrationHttpMethod",
        "Integration/PassthroughBehavior",
        "Integration/IntegrationResponses/StatusCode",
        "MethodResponses/StatusCode",
    )

    def getatt(self, attr: str) -> Any:
        raise TranslationError(f"{self.tf_type}: unmapped GetAtt {attr}")

    def _parts(self, plan: Plan) -> tuple[dict, list[str], list[str]]:
        """(integration, method response codes, integration response codes)."""
        where = plan.logical_id
        integration = plan.props.get("Integration")
        if integration is not None and (
            is_intrinsic(integration) or not isinstance(integration, dict)
        ):
            raise TranslationError(f"{where}.Integration: must be a literal object")
        responses = (integration or {}).get("IntegrationResponses", [])
        methods = plan.props.get("MethodResponses", [])
        for name, items in (
            ("Integration.IntegrationResponses", responses),
            ("MethodResponses", methods),
        ):
            if is_intrinsic(items) or not isinstance(items, list):
                raise TranslationError(f"{where}.{name}: must be a literal list")
            codes = [
                _literal(i.get("StatusCode"), f"{where}.{name}.StatusCode")
                for i in items
            ]
            if len(set(codes)) != len(codes):
                raise TranslationError(f"{where}.{name}: a status code is repeated")
        return (
            integration or {},
            [str(m["StatusCode"]) for m in methods],
            [str(r["StatusCode"]) for r in responses],
        )

    def _addresses(self, plan: Plan) -> list[tuple[str, str]]:
        """(address, import id) of every resource emit() writes but the method."""
        integration, method_codes, integration_codes = self._parts(plan)
        out = []
        base = "{rest_api_id}/{resource_id}/{http_method}"
        if integration:
            out.append((f"aws_api_gateway_integration.{plan.name}", base))
        for code in method_codes:
            out.append(
                (
                    f"aws_api_gateway_method_response.{plan.name}_{_label(code)}",
                    f"{base}/{code}",
                )
            )
        for code in integration_codes:
            out.append(
                (
                    f"aws_api_gateway_integration_response.{plan.name}_{_label(code)}",
                    f"{base}/{code}",
                )
            )
        return out

    def plan(self, tr: Translator, plan: Plan) -> None:
        plan.extra_deps.extend(a for a, _ in self._addresses(plan))

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        return [
            (plan.address, "{rest_api_id}/{resource_id}/{http_method}")
        ] + self._addresses(plan)

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        integration, _, _ = self._parts(plan)
        props.pop("Integration", None)
        method_responses = props.pop("MethodResponses", [])
        lines = render_spec(tr, METHOD_SPEC, props, plan.logical_id)
        head, tail = tr.meta_lines(plan, res)
        out = [
            hcl.block(f'resource "{self.tf_type}" "{plan.name}"', head + lines + tail)
        ]
        count = _count(tr, plan)
        method = f"aws_api_gateway_method.{plan.name}{_idx(plan)}"
        ids = [
            f"rest_api_id = {method}.rest_api_id",
            f"resource_id = {method}.resource_id",
            f"http_method = {method}.http_method",
        ]
        if integration:
            body = dict(integration)
            responses = body.pop("IntegrationResponses", [])
            out.append(
                hcl.block(
                    f'resource "aws_api_gateway_integration" "{plan.name}"',
                    count
                    + ids
                    + _render(
                        tr, INTEGRATION_SPEC, body, f"{plan.logical_id}.Integration"
                    ),
                )
            )
        else:
            responses = []
        for m in method_responses:
            code = str(m["StatusCode"])
            body = {k: v for k, v in m.items() if k != "StatusCode"}
            out.append(
                hcl.block(
                    'resource "aws_api_gateway_method_response" '
                    f'"{plan.name}_{_label(code)}"',
                    count
                    + ids
                    + [f"status_code = {hcl.string(code)}"]
                    + render_spec(
                        tr,
                        METHOD_RESPONSE_SPEC,
                        body,
                        f"{plan.logical_id}.MethodResponses[{code}]",
                    ),
                )
            )
        method_codes = {str(m["StatusCode"]) for m in method_responses}
        integ = f"aws_api_gateway_integration.{plan.name}{_idx(plan)}"
        for r in responses:
            code = str(r["StatusCode"])
            body = {k: v for k, v in r.items() if k != "StatusCode"}
            # API Gateway refuses an integration response before the integration
            # and before the method response of its status code exists.
            deps = [f"aws_api_gateway_integration.{plan.name}"]
            if code in method_codes:
                deps.append(
                    f"aws_api_gateway_method_response.{plan.name}_{_label(code)}"
                )
            out.append(
                hcl.block(
                    'resource "aws_api_gateway_integration_response" '
                    f'"{plan.name}_{_label(code)}"',
                    count
                    + [
                        f"rest_api_id = {integ}.rest_api_id",
                        f"resource_id = {integ}.resource_id",
                        f"http_method = {integ}.http_method",
                        f"status_code = {hcl.string(code)}",
                    ]
                    + _render(
                        tr,
                        INTEGRATION_RESPONSE_SPEC,
                        body,
                        f"{plan.logical_id}.IntegrationResponses[{code}]",
                    )
                    + ["depends_on = " + hcl.lst(deps)],
                )
            )
        return "\n".join(out)


# --------------------------------------------------------------- deployment
DEPLOYMENT_SPEC: Spec = {
    "RestApiId": ("attr", "rest_api_id"),
    "Description": ("attr", "description"),
}


class DeploymentMapper:
    """``aws_api_gateway_deployment``. As under CloudFormation, a deployment
    snapshots the API only when it is created: the templates re-cut the snapshot
    by changing the logical id (``HttpApiDeploymentNoWebUIV7`` -> ``V8``; SAM's
    ``ApiGatewayDeployment<hash>``), which here is a new address, and the stage
    moves to it in place before the old one is destroyed. ``Description`` updates
    in place, and nothing the templates set forces a replacement (the provider's
    force-new ``triggers`` and ``variables`` are never set), so an adopted
    deployment is kept and a re-plan is empty.

    ``StageName`` (SAM sets ``Stage``) makes CloudFormation create or repoint a
    stage of that name at the deployment. hashicorp/aws 6.x has no such argument,
    so that stage is its own ``aws_api_gateway_stage``. Its label follows the REST
    API and the stage name, not the deployment, so that when SAM's hash changes
    the same stage moves to the new deployment, as CloudFormation's does, rather
    than a second stage of the same name being created beside it."""

    tf_type = "aws_api_gateway_deployment"
    ref_attr = "id"
    #: The stage StageName writes is replaced when the name changes.
    force_new = ("StageName",)

    def getatt(self, attr: str) -> Any:
        return {"DeploymentId": "id"}[attr]

    @staticmethod
    def _stage_label(tr: Translator, plan: Plan) -> str | None:
        name = plan.props.get("StageName")
        if name is None:
            return None
        name = _literal(name, f"{plan.logical_id}.StageName")
        api = plan.props.get("RestApiId")
        owner = (
            hcl.snake(api["Ref"])
            if isinstance(api, dict) and set(api) == {"Ref"}
            else plan.name
        )
        return f"{owner}_deployment_stage_{_label(name)}"

    def plan(self, tr: Translator, plan: Plan) -> None:
        label = self._stage_label(tr, plan)
        if label is None:
            return
        for other in tr.plans.values():
            if (
                other is not plan
                and other.cfn_type == plan.cfn_type
                and self._stage_label(tr, other) == label
            ):
                raise TranslationError(
                    f"{plan.logical_id}: {other.logical_id} also names stage "
                    f"{plan.props['StageName']!r} of the same REST API"
                )
        plan.extra_deps.append(f"aws_api_gateway_stage.{label}")

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        out = [(plan.address, "{rest_api_id}/{deployment_id}")]
        label = self._stage_label(tr, plan)
        if label is not None:
            # Cloud Control's create made the stage. Its name is literal in the
            # template, and StageName is write-only in the registry schema, so
            # the name is written here rather than read from the old state.
            name = _literal(plan.props["StageName"], plan.logical_id)
            out.append((f"aws_api_gateway_stage.{label}", f"{{rest_api_id}}/{name}"))
        return out

    def fallback_adoptions(
        self, tr: Translator, plan: Plan
    ) -> list[tuple[str, list[tuple[str, str]]]]:
        """For SAM's ``<Api>Deployment<hash>``: adopt the stage from whichever
        earlier deployment of that API the state holds.

        The hash is of the API's definition, so a deployment on an earlier
        release carries another one, and no exact address matches. The stage
        that deployment's ``StageName`` created is still there and must be
        adopted, or the new module's stage of the same name collides with it.
        The earlier deployment itself is not imported (the module creates the
        new snapshot, as CloudFormation would); idp-cli forgets it."""
        label = self._stage_label(tr, plan)
        m = re.fullmatch(r"(.+Deployment)[0-9a-f]{10}", plan.logical_id)
        if label is None or m is None:
            return []
        name = _literal(plan.props["StageName"], plan.logical_id)
        pattern = (
            r"awscc_apigateway_deployment\."
            + re.escape(hcl.snake(m.group(1)))
            + r"[0-9a-f]{10}"
        )
        return [
            (pattern, [(f"aws_api_gateway_stage.{label}", f"{{rest_api_id}}/{name}")])
        ]

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        stage_name = props.pop("StageName", None)
        lines = render_spec(tr, DEPLOYMENT_SPEC, props, plan.logical_id)
        head, tail = tr.meta_lines(plan, res)
        out = [
            hcl.block(f'resource "{self.tf_type}" "{plan.name}"', head + lines + tail)
        ]
        label = self._stage_label(tr, plan)
        if label is not None:
            dep = f"aws_api_gateway_deployment.{plan.name}{_idx(plan)}"
            out.append(
                hcl.block(
                    f'resource "aws_api_gateway_stage" "{label}"',
                    _count(tr, plan)
                    + [
                        f"rest_api_id = {dep}.rest_api_id",
                        f"deployment_id = {dep}.id",
                        f"stage_name = {tr.expr(stage_name)}",
                    ],
                )
            )
        return "\n".join(out)


# -------------------------------------------------------------------- stage
STAGE_SPEC: Spec = {
    "RestApiId": ("attr", "rest_api_id"),
    "DeploymentId": ("attr", "deployment_id"),
    "StageName": ("attr", "stage_name"),
    "Description": ("attr", "description"),
    "TracingEnabled": ("attr", "xray_tracing_enabled"),
    "Variables": ("map", "variables"),
    "Tags": ("tags", "tags"),
    "AccessLogSetting": (
        "block",
        "access_log_settings",
        {
            "DestinationArn": ("attr", "destination_arn"),
            "Format": ("attr", "format"),
        },
    ),
}
METHOD_SETTINGS_SPEC: Spec = {
    "DataTraceEnabled": ("attr", "data_trace_enabled"),
    "LoggingLevel": ("attr", "logging_level"),
    "MetricsEnabled": ("attr", "metrics_enabled"),
    "ThrottlingBurstLimit": ("attr", "throttling_burst_limit"),
    "ThrottlingRateLimit": ("attr", "throttling_rate_limit"),
    "CachingEnabled": ("attr", "caching_enabled"),
    "CacheDataEncrypted": ("attr", "cache_data_encrypted"),
    "CacheTtlInSeconds": ("attr", "cache_ttl_in_seconds"),
}


def method_path(entry: dict[str, Any], where: str) -> str:
    """The provider's ``method_path`` of a ``MethodSettings`` entry.

    CloudFormation writes the resource path with a leading ``/`` and any further
    ``/`` as ``~1`` (``/~1op~1{field}``); ``/*`` with ``*`` is every method. The
    provider wants ``<path without the leading slash>/<method>``: ``*/*``."""
    path = _literal(entry.get("ResourcePath"), f"{where}.ResourcePath")
    verb = _literal(entry.get("HttpMethod"), f"{where}.HttpMethod")
    if not path.startswith("/"):
        raise TranslationError(f"{where}.ResourcePath: must start with '/'")
    return f"{path[1:].replace('~1', '/').lstrip('/')}/{verb}"


class StageMapper:
    """``aws_api_gateway_stage``, plus one ``aws_api_gateway_method_settings``
    per ``MethodSettings`` entry (the provider has no inline method settings),
    labelled by the entry's method path. Anything waiting for the stage waits for
    those too.

    Adoption imports the stage only. The method settings were part of the awscc
    stage; the provider's create for ``aws_api_gateway_method_settings`` is its
    update (``UpdateStage`` with a patch per setting), so the first apply writes
    the same values over the adopted stage's settings without an import, and
    without the import failing when ``MethodSettings`` is under an ``Fn::If``
    that is false, where there is no setting to import."""

    tf_type = "aws_api_gateway_stage"
    # Ref is the stage name.
    ref_attr = "stage_name"
    #: A method path is a method-settings resource's address.
    force_new = ("MethodSettings/ResourcePath", "MethodSettings/HttpMethod")
    import_id = "{rest_api_id}/{stage_name}"

    def getatt(self, attr: str) -> Any:
        raise TranslationError(f"{self.tf_type}: unmapped GetAtt {attr}")

    def _settings(self, tr: Translator, plan: Plan) -> list[tuple[str, str, dict]]:
        """(label, guard, entry) per method-settings resource emit() writes."""
        value = plan.props.get("MethodSettings")
        if value is None:
            return []
        out = []
        leaves = _if_leaves(tr, value, [])
        for j, (guard, items) in enumerate(leaves):
            if is_intrinsic(items) or not isinstance(items, list):
                raise TranslationError(
                    f"{plan.logical_id}.MethodSettings: must be a literal list"
                )
            for i, entry in enumerate(items):
                where = f"{plan.logical_id}.MethodSettings[{i}]"
                if is_intrinsic(entry) or not isinstance(entry, dict):
                    raise TranslationError(f"{where}: must be a literal object")
                label = f"{plan.name}_{_label(method_path(entry, where))}"
                if len(leaves) > 1:
                    label += f"_{j}"
                out.append((label, guard, entry))
        labels = [label for label, _, _ in out]
        if len(set(labels)) != len(labels):
            raise TranslationError(
                f"{plan.logical_id}.MethodSettings: a method path is repeated"
            )
        return out

    def plan(self, tr: Translator, plan: Plan) -> None:
        plan.extra_deps.extend(
            f"aws_api_gateway_method_settings.{label}"
            for label, _, _ in self._settings(tr, plan)
        )

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        return [(plan.address, self.import_id)]

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = _stage_props(tr, plan.props)
        props.pop("MethodSettings", None)
        lines = render_spec(tr, STAGE_SPEC, props, plan.logical_id)
        head, tail = tr.meta_lines(plan, res)
        life = Lifecycle()
        keys = translator_lifecycle(tr, plan, STAGE_SPEC, head, life)
        out = [
            keys
            + hcl.block(
                f'resource "{self.tf_type}" "{plan.name}"',
                head + lines + tail + life.lines(),
            )
        ]
        stage = f"aws_api_gateway_stage.{plan.name}{_idx(plan)}"
        for label, guard, entry in self._settings(tr, plan):
            where = f"{plan.logical_id}.MethodSettings"
            body = {
                k: v
                for k, v in entry.items()
                if k not in ("ResourcePath", "HttpMethod")
            }
            settings = render_spec(tr, METHOD_SETTINGS_SPEC, body, where)
            out.append(
                hcl.block(
                    f'resource "aws_api_gateway_method_settings" "{label}"',
                    _count(tr, plan, guard)
                    + [
                        f"rest_api_id = {stage}.rest_api_id",
                        f"stage_name = {stage}.stage_name",
                        f"method_path = {hcl.string(method_path(entry, where))}",
                        hcl.block("settings", settings).rstrip(),
                    ],
                )
            )
        return "\n".join(out)


def _stage_props(tr: Translator, props: dict[str, Any]) -> dict[str, Any]:
    """The stage's properties with an access-log destination that is a log
    group's ``GetAtt Arn`` naming the bare ARN (see the module docstring)."""
    out = dict(props)
    if "AccessLogSetting" in out:
        out["AccessLogSetting"] = tr._bare_log_group_arn(out["AccessLogSetting"])
    return out


@dataclass
class TemplatesSpecMapper(SpecMapper):
    """A SpecMapper whose spec may hold ``templates`` entries (``_render``)."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        lines = _render(tr, self.spec, dict(plan.props), plan.logical_id)
        head, tail = tr.meta_lines(plan, res)
        life = Lifecycle()
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"',
            head + lines + tail + life.lines(),
        )


# --------------------------------------------------------- gateway response
GATEWAY_RESPONSE = TemplatesSpecMapper(
    tf_type="aws_api_gateway_gateway_response",
    ref_attr="id",
    attrs={},
    import_id="{rest_api_id}/{response_type}",
    spec={
        "RestApiId": ("attr", "rest_api_id"),
        "ResponseType": ("attr", "response_type"),
        "StatusCode": ("attr", "status_code"),
        "ResponseParameters": ("map", "response_parameters"),
        "ResponseTemplates": ("templates", "response_templates"),
    },
)


# ----------------------------------------------------------- HTTP API (v2)
#: ``x-amazon-apigateway-cors`` keys -> ``cors_configuration`` arguments.
HTTP_API_CORS = {
    "allowCredentials": "allow_credentials",
    "allowHeaders": "allow_headers",
    "allowMethods": "allow_methods",
    "allowOrigins": "allow_origins",
    "exposeHeaders": "expose_headers",
    "maxAge": "max_age",
}


@dataclass
class HttpApiMapper(SpecMapper):
    """``aws_apigatewayv2_api`` for an HTTP API defined by an OpenAPI ``Body``,
    the shape SAM writes for ``AWS::Serverless::HttpApi`` (the extensions'
    feature APIs). No template here sets anything but ``Body``; any other
    property is refused by the spec.

    CloudFormation imports the body and names the API after its ``info.title``;
    the provider requires ``name`` and ``protocol_type`` and imports the body the
    same way, so the title is the name and the protocol is ``HTTP``. Importing a
    body also applies its ``x-amazon-apigateway-cors`` and its tags
    (``x-amazon-apigateway-tag-value``), and the provider reads both back, so
    both are also written as arguments: written only in the body, every plan
    would remove them and every apply re-import them.

    The provider sends the resource's tags, the root's provider ``default_tags``
    included, only with ``CreateApi``, and then re-imports the body
    (``ReimportApi``), which leaves the API with the body's tags alone. So an
    API the first apply created lacks every default tag, and the next plan from
    the same configuration adds them: the extension Terraform runner's
    ``idp:extension-runner`` tag, which its role's writes require, among them.
    The body therefore carries the provider's default tags too
    (``data "aws_default_tags"``), so the re-import keeps them."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        where = plan.logical_id
        props = dict(plan.props)
        body = props.get("Body")
        if not isinstance(body, dict) or is_intrinsic(body):
            raise TranslationError(f"{where}: an HTTP API needs a literal Body")
        if "openapi" not in body:
            raise TranslationError(f"{where}: Body is not an OpenAPI 3 document")
        title = (body.get("info") or {}).get("title")
        if title is None:
            raise TranslationError(f"{where}: Body has no info.title to name it")
        lines = render_spec(tr, self.spec, props, where)
        lines = [ln for ln in lines if not ln.startswith("body = ")]
        lines.insert(0, f"name = {tr.expr(title)}")
        lines.insert(1, 'protocol_type = "HTTP"')
        version = (body.get("info") or {}).get("version")
        if version is not None:
            # The import sets the API's version from info.version, and the
            # provider reads it back (measured: a re-plan wanted it removed).
            lines.insert(2, f"version = {tr.expr(version)}")
        cors = body.get("x-amazon-apigateway-cors")
        if cors is not None:
            if not isinstance(cors, dict) or is_intrinsic(cors):
                raise TranslationError(f"{where}: x-amazon-apigateway-cors is literal")
            unknown = sorted(set(cors) - set(HTTP_API_CORS))
            if unknown:
                raise TranslationError(
                    f"{where}: x-amazon-apigateway-cors keys {unknown} not supported"
                )
            lines.append(
                hcl.block(
                    "cors_configuration",
                    [f"{HTTP_API_CORS[k]} = {tr.expr(v)}" for k, v in cors.items()],
                ).rstrip()
            )
        tags = []
        for tag in body.get("tags") or []:
            if not isinstance(tag, dict) or not isinstance(tag.get("name"), str):
                raise TranslationError(f"{where}: Body tags must be literal")
            if "x-amazon-apigateway-tag-value" in tag:
                tags.append(
                    (tag["name"], tr.expr(tag["x-amazon-apigateway-tag-value"]))
                )
        if tags:
            lines.append(f"tags = {hcl.obj(tags, quote_keys=True)}")
        defaults = f"data.aws_default_tags.{plan.name}.tags"
        named = hcl.lst([hcl.string(name) for name, _ in tags])
        body_tags = tr.expr(body.get("tags") or [], json_ctx=True)
        lines.insert(
            3 if version is not None else 2,
            "body = jsonencode(merge("
            f"{tr.expr(body, json_ctx=True)}, "
            "{\n"
            f"  tags = concat({body_tags}, [\n"
            f"    for k, v in {defaults} :\n"
            '    { name = k, "x-amazon-apigateway-tag-value" = v }\n'
            f"    if !contains({named}, k)\n"
            "  ])\n"
            "}))",
        )
        head, tail = tr.meta_lines(plan, res)
        return f'data "aws_default_tags" "{plan.name}" {{}}\n\n' + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"', head + lines + tail
        )


HTTP_API = HttpApiMapper(
    tf_type="aws_apigatewayv2_api",
    # Ref is the API id; GetAtt ApiEndpoint the default endpoint URL.
    ref_attr="id",
    attrs={"ApiEndpoint": "api_endpoint", "ApiId": "id"},
    spec={"Body": ("json", "body")},
)


@dataclass
class HttpApiStageMapper(SpecMapper):
    """``aws_apigatewayv2_stage``. Its access-log destination, when it is a log
    group's ``GetAtt Arn``, names the bare ARN, as a REST stage's does
    (:func:`_stage_props`): the provider documents the destination as the log
    group's ARN, which its ``aws_cloudwatch_log_group.arn`` gives without
    CloudFormation's ``:*``."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        if "AccessLogSettings" in props:
            props["AccessLogSettings"] = tr._bare_log_group_arn(
                props["AccessLogSettings"]
            )
        return super().emit(tr, replace(plan, props=props), res)


HTTP_API_STAGE = HttpApiStageMapper(
    tf_type="aws_apigatewayv2_stage",
    # Ref is the stage name, which is the provider's id.
    ref_attr="id",
    attrs={},
    spec={
        "ApiId": ("attr", "api_id"),
        "StageName": ("attr", "name"),
        "AutoDeploy": ("attr", "auto_deploy"),
        "Description": ("attr", "description"),
        "Tags": ("map", "tags"),
        "AccessLogSettings": (
            "block",
            "access_log_settings",
            {
                "DestinationArn": ("attr", "destination_arn"),
                "Format": ("attr", "format"),
            },
        ),
    },
)


MAPPERS: dict[str, Any] = {
    "AWS::ApiGateway::Account": ACCOUNT,
    "AWS::ApiGateway::Authorizer": AUTHORIZER,
    "AWS::ApiGateway::Deployment": DeploymentMapper(),
    "AWS::ApiGateway::GatewayResponse": GATEWAY_RESPONSE,
    "AWS::ApiGateway::Method": MethodMapper(),
    "AWS::ApiGateway::Resource": RESOURCE,
    "AWS::ApiGateway::RestApi": REST_API,
    "AWS::ApiGateway::Stage": StageMapper(),
    "AWS::ApiGatewayV2::Api": HTTP_API,
    "AWS::ApiGatewayV2::Stage": HTTP_API_STAGE,
}
