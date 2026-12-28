"""Hand-written CloudFormation -> hashicorp/aws mappings: identity family.

Cognito identity pools, app clients, domains, groups, identity providers and
resource servers; CloudFront origin access controls and response headers
policies; WAFv2 IP sets and web ACL associations.

See ``aws_mappers`` for the spec format and ``mapper_registry`` for the
adoption contract every type here must meet. Every type here was ``awscc`` in
earlier releases, so each mapper declares the import id of the resource it
writes, as a template over the old ``awscc`` resource's state attributes
(snake_case names from ``schemas/awscc.json``).

Two entries in ``translate.py`` that applied to these types on the awscc path
are made unnecessary here rather than reproduced:

* ``AWSCC_PROPERTY_FIXUPS`` ``distinct`` on ``UserPoolClient`` ``CallbackURLs``
  and ``LogoutURLs``: the same URL can appear twice and Cognito keeps one, which
  awscc (a list, compared literally) read as a change on every plan. The aws
  provider's ``callback_urls`` and ``logout_urls`` are sets, which hold a value
  once, so the duplicate collapses in the configuration exactly as Cognito
  collapses it.
* ``AWSCC_REF_ATTR``: each mapper's ``ref_attr`` (or ``ref_expr``) gives the
  value CloudFormation's ``Ref`` returns: ``client_id``, ``domain``,
  ``group_name``, ``provider_name`` and ``identifier`` there become the aws
  provider's ``id``, ``domain``, ``name``, ``provider_name`` and ``identifier``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .aws_mappers import SpecMapper
from .translate import NO_VALUE, TranslationError

if TYPE_CHECKING:
    from .translate import Plan, Translator


@dataclass
class JoinedRefMapper(SpecMapper):
    """A type whose CloudFormation ``Ref`` joins several attributes with ``|``
    (the registry's composite primary identifier), which no single attribute of
    the aws resource holds.

    ``ref_attr`` stays a single attribute, the one ``Translator.ref`` reads
    today; ``ref_expr`` is the exact value, for ``Translator.ref`` to use when it
    consults a mapper's ``ref_expr`` (a shared change this module cannot make;
    see the family report). No shipped template takes ``Ref`` of either type, so
    the only reader is the resource directory."""

    ref_parts: tuple[str, ...] = ()

    def ref_expr(self, tr: Translator, plan: Plan) -> str:
        tr._refs.add(plan.logical_id)
        if plan.condition:
            joined = "|".join(f"${{r.{a}}}" for a in self.ref_parts)
            return f'one([for r in {plan.address} : "{joined}"])'
        joined = "|".join(f"${{{plan.address}.{a}}}" for a in self.ref_parts)
        return f'"{joined}"'


# ------------------------------------------------------------- identity pool
IDENTITY_POOL = SpecMapper(
    tf_type="aws_cognito_identity_pool",
    # Ref is the IdentityPoolId (region:uuid), which is the provider's id.
    ref_attr="id",
    attrs={"Id": "id", "Name": "identity_pool_name"},
    # Identity pool names allow [\w\s+=,.@-] up to 128 characters.
    required_name=("IdentityPoolName", "identity_pool_name", 128),
    # CloudFormation renames a pool in place; the provider replaces it.
    force_new=("IdentityPoolName",),
    import_id="{identity_pool_id}",
    spec={
        "IdentityPoolName": ("attr", "identity_pool_name"),
        "AllowUnauthenticatedIdentities": (
            "attr",
            "allow_unauthenticated_identities",
        ),
        "AllowClassicFlow": ("attr", "allow_classic_flow"),
        "DeveloperProviderName": ("attr", "developer_provider_name"),
        "CognitoIdentityProviders": (
            "blocks",
            "cognito_identity_providers",
            {
                "ClientId": ("attr", "client_id"),
                "ProviderName": ("attr", "provider_name"),
                "ServerSideTokenCheck": ("attr", "server_side_token_check"),
            },
        ),
        "IdentityPoolTags": ("tags", "tags"),
    },
)

# The pool's roles. The provider's id, and its import id, are the identity pool
# id; CloudFormation's Ref (and GetAtt Id) is the same value.
IDENTITY_POOL_ROLES = SpecMapper(
    tf_type="aws_cognito_identity_pool_roles_attachment",
    ref_attr="id",
    attrs={"Id": "id"},
    import_id="{identity_pool_id}",
    spec={
        "IdentityPoolId": ("attr", "identity_pool_id"),
        # Keys ("authenticated", "unauthenticated") are kept verbatim.
        "Roles": ("map", "roles"),
    },
)

# ---------------------------------------------------------------- app client
#: Cognito's unit for a refresh token validity given without one.
REFRESH_DEFAULT_UNIT_HOURS = 24  # days


class UserPoolClientMapper(SpecMapper):
    """An app client whose ``TokenValidityUnits`` is present only under a
    condition.

    Rendered as a ``dynamic`` block, the provider's config validators (which
    compare each validity with its unit) fail ``terraform validate`` outright,
    because there the condition is unknown and they cannot read an unknown
    block list. A block that is always present is no substitute for an absent
    one either: the provider stores no block when Cognito returns its default
    units (hours, hours, days; ``isDefaultTokenValidityUnits``), so a block
    naming the defaults reads as a change on every plan.

    So where the units are absent the refresh token's validity is written in
    hours instead of in Cognito's default unit, days: ``RefreshTokenValidity:
    30`` with no unit becomes 720 with ``RefreshToken: hours``, the same
    lifetime. The block is then always present and always names a non-default
    unit. With the block present the provider's validators read an unset unit
    as zero, so the access and ID token units are named too, as hours (what
    Cognito applies when they are unset), wherever their validity is set. Only
    a conditional refresh token unit is handled, which is the shape the
    template uses; an access or ID token unit under a condition is refused.

    Under CloudFormation a deployment without custom refresh validity holds 30
    days with no units; an adopted one is updated in place to 720 hours with
    units named, the same lifetimes.
    """

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        units = plan.props.get("TokenValidityUnits")
        if not (isinstance(units, dict) and set(units) == {"Fn::If"}):
            return super().emit(tr, plan, res)
        rewrite = _units_always_present(plan, units)
        original = plan.props
        props = dict(original, TokenValidityUnits=rewrite.units)
        props.pop("RefreshTokenValidity", None)
        plan.props = props
        try:
            out = super().emit(tr, plan, res)
        finally:
            plan.props = original
        c = tr.cond_ref(rewrite.cond)
        given = tr.expr(rewrite.with_units)
        # Written as days * 24, so the template's number of days stays visible.
        hours = f"{rewrite.days} * {REFRESH_DEFAULT_UNIT_HOURS}"
        a, b = (given, hours) if rewrite.present_first else (hours, given)
        header = f'resource "{self.tf_type}" "{plan.name}" {{\n'
        at = out.index(header) + len(header)
        return out[:at] + f"  refresh_token_validity = ({c} ? {a} : {b})\n" + out[at:]


@dataclass
class _UnitsRewrite:
    units: dict[str, Any]
    cond: str
    with_units: Any
    days: int
    present_first: bool


def _units_always_present(plan: Plan, units: dict[str, Any]) -> _UnitsRewrite:
    where = f"{plan.logical_id}.TokenValidityUnits"
    cond, a, b = units["Fn::If"]
    if (a == NO_VALUE) == (b == NO_VALUE):
        raise TranslationError(
            f"{where}: only a condition between units and no units is supported"
        )
    present_first = b == NO_VALUE
    given = a if present_first else b
    if not isinstance(given, dict) or set(given) != {"RefreshToken"}:
        raise TranslationError(
            f"{where}: a conditional unit is supported for RefreshToken only"
        )
    validity = plan.props.get("RefreshTokenValidity")
    if isinstance(validity, dict) and set(validity) == {"Fn::If"}:
        v_cond, va, vb = validity["Fn::If"]
        if v_cond != cond:
            raise TranslationError(
                f"{plan.logical_id}.RefreshTokenValidity: its condition must be "
                f"TokenValidityUnits' ({cond})"
            )
        with_units, without = (va, vb) if present_first else (vb, va)
    else:
        with_units = without = validity
    if with_units is None or with_units == NO_VALUE:
        raise TranslationError(
            f"{plan.logical_id}.RefreshTokenValidity: needs a value where "
            "TokenValidityUnits is set"
        )
    if without is None or without == NO_VALUE:
        without = 30  # Cognito's default refresh token validity, in days
    if isinstance(without, str) and without.isdigit():
        without = int(without)
    if not isinstance(without, int) or isinstance(without, bool):
        raise TranslationError(
            f"{plan.logical_id}.RefreshTokenValidity: the value used without "
            "TokenValidityUnits must be a literal number of days"
        )
    branch = (
        [cond, given["RefreshToken"], "hours"]
        if present_first
        else [cond, "hours", given["RefreshToken"]]
    )
    unit = given["RefreshToken"]
    # The provider's validators read each validity against its unit once the
    # block is present, an unset unit as zero, so a validity the template sets
    # needs its unit named: hours, which is what Cognito applies when unset.
    named: dict[str, Any] = {
        unit_key: "hours"
        for unit_key, validity_key in (
            ("AccessToken", "AccessTokenValidity"),
            ("IdToken", "IdTokenValidity"),
        )
        if validity_key in plan.props
    }
    named["RefreshToken"] = unit if unit == "hours" else {"Fn::If": branch}
    return _UnitsRewrite(
        units=named,
        cond=cond,
        with_units=with_units,
        days=without,
        present_first=present_first,
    )


USER_POOL_CLIENT = UserPoolClientMapper(
    tf_type="aws_cognito_user_pool_client",
    # Ref is the client id, which is the provider's id (awscc: client_id).
    ref_attr="id",
    attrs={"ClientId": "id", "ClientSecret": "client_secret", "Name": "name"},
    required_name=("ClientName", "name", 128),
    # The provider's importer takes "<user pool id>/<client id>".
    import_id="{user_pool_id}/{client_id}",
    # Cognito returns no GenerateSecret, so an imported client has none in
    # state, and the provider replaces the client when the configured value
    # differs from the state's (null): every adopted client would be replaced,
    # and with it its id and secret, which other stacks and external apps hold.
    # GenerateSecret is create-only under CloudFormation too: a client's secret
    # exists or not from creation, so the configured value has nothing to
    # update. A new client still gets the template's value at creation.
    ignore_changes=("generate_secret",),
    ignore_reason=(
        "generate_secret: fixed when the client is created and not returned by "
        "Cognito, so an adopted client would otherwise be replaced"
    ),
    spec={
        "ClientName": ("attr", "name"),
        "UserPoolId": ("attr", "user_pool_id"),
        "GenerateSecret": ("attr", "generate_secret"),
        "AllowedOAuthFlows": ("attr", "allowed_oauth_flows"),
        "AllowedOAuthFlowsUserPoolClient": (
            "attr",
            "allowed_oauth_flows_user_pool_client",
        ),
        "AllowedOAuthScopes": ("attr", "allowed_oauth_scopes"),
        # Sets in the provider: a URL given twice is held once, as Cognito
        # holds it (what the awscc path's "distinct" fixup did).
        "CallbackURLs": ("attr", "callback_urls"),
        "LogoutURLs": ("attr", "logout_urls"),
        "AccessTokenValidity": ("attr", "access_token_validity"),
        "IdTokenValidity": ("attr", "id_token_validity"),
        "RefreshTokenValidity": ("attr", "refresh_token_validity"),
        "TokenValidityUnits": (
            "block",
            "token_validity_units",
            {
                "AccessToken": ("attr", "access_token"),
                "IdToken": ("attr", "id_token"),
                "RefreshToken": ("attr", "refresh_token"),
            },
        ),
        "EnableTokenRevocation": ("attr", "enable_token_revocation"),
        "ExplicitAuthFlows": ("attr", "explicit_auth_flows"),
        "PreventUserExistenceErrors": ("attr", "prevent_user_existence_errors"),
        "ReadAttributes": ("attr", "read_attributes"),
        "WriteAttributes": ("attr", "write_attributes"),
        "SupportedIdentityProviders": ("attr", "supported_identity_providers"),
    },
)

# -------------------------------------------------------------------- domain
# The prefix domain. Ref is the domain itself, which is the provider's id and
# its import id. ``UserPoolDomain.Domain`` takes a custom resource's output
# (GetDomainG2), which Terraform cannot know at plan whenever that custom resource
# is new, as it is on the upgrade that renamed it. ``domain`` is create-only, so an
# unknown value would plan a replacement, and a replacement deletes the domain
# before GetDomainG2 runs, which then finds the pool without a domain and mints a
# new prefix: the hosted-UI and token URLs would change. CloudFormation sees the
# result and changes nothing, because GetDomainG2 returns the pool's existing
# prefix. So the domain is emitted with ``ignore_changes``; a new user pool still
# replaces it through ``user_pool_id``, with the value the new pool's GetDomainG2
# returns. The mapping also serves ApiUserPoolDomain, whose domain is made from
# the stack name and the account id and so never changes either. Not a
# STABLE_CUSTOM_OUTPUTS entry: its replacement key would be a new
# resource on this upgrade, and OpenTofu 1.13 replaces a resource whose
# ``replace_triggered_by`` target is being created (Terraform and OpenTofu 1.10 do
# not), so it would replace the domain there.
USER_POOL_DOMAIN = SpecMapper(
    tf_type="aws_cognito_user_pool_domain",
    ref_attr="domain",
    attrs={"CloudFrontDistribution": "cloudfront_distribution"},
    import_id="{domain}",
    ignore_changes=("domain",),
    ignore_reason=(
        "domain: create-only, and kept for the life of the user pool (a new pool "
        "replaces it through user_pool_id); UserPoolDomain's comes from GetDomainG2, "
        "which returns the pool's existing prefix, so a value unknown at plan must "
        "not replace it"
    ),
    spec={
        "Domain": ("attr", "domain"),
        "UserPoolId": ("attr", "user_pool_id"),
    },
)

# --------------------------------------------------------------------- group
USER_POOL_GROUP = SpecMapper(
    tf_type="aws_cognito_user_group",
    # Ref is the group name (the provider's id is "<pool id>/<name>").
    ref_attr="name",
    attrs={},
    required_name=("GroupName", "name", 128),
    import_id="{user_pool_id}/{group_name}",
    spec={
        "GroupName": ("attr", "name"),
        "UserPoolId": ("attr", "user_pool_id"),
        "Description": ("attr", "description"),
        "Precedence": ("attr", "precedence"),
        "RoleArn": ("attr", "role_arn"),
    },
)

# ----------------------------------------------------------- identity provider
#: Keys Cognito adds to an identity provider's details itself, which the template
#: never sets: for OIDC, the endpoints it discovers from ``oidc_issuer`` and the
#: read-only ``attributes_url_add_attributes``; for SAML, the read-only
#: binding URIs and certificate it reads from the metadata. The provider stores
#: what Cognito returns and compares the map to the configuration, so each would
#: read as a removal on every plan.
IDP_SERVICE_DETAILS = (
    "authorize_url",
    "token_url",
    "attributes_url",
    "jwks_uri",
    "attributes_url_add_attributes",
    "ActiveEncryptionCertificate",
    "SLORedirectBindingURI",
    "SSORedirectBindingURI",
)

IDENTITY_PROVIDER = SpecMapper(
    tf_type="aws_cognito_identity_provider",
    # Ref is the provider name (the provider's id is "<pool id>:<name>").
    ref_attr="provider_name",
    attrs={},
    import_id="{user_pool_id}:{provider_name}",
    ignore_changes=tuple(f'provider_details["{k}"]' for k in IDP_SERVICE_DETAILS)
    # Cognito maps "username" itself (to the OIDC "sub", or the SAML subject).
    + ('attribute_mapping["username"]',),
    ignore_reason=(
        "provider_details and attribute_mapping keys Cognito adds itself, which "
        "the template does not set"
    ),
    spec={
        "UserPoolId": ("attr", "user_pool_id"),
        "ProviderName": ("attr", "provider_name"),
        "ProviderType": ("attr", "provider_type"),
        "ProviderDetails": ("map", "provider_details"),
        "AttributeMapping": ("map", "attribute_mapping"),
        "IdpIdentifiers": ("attr", "idp_identifiers"),
    },
)

# ----------------------------------------------------------- resource server
RESOURCE_SERVER = SpecMapper(
    tf_type="aws_cognito_resource_server",
    # Ref is the identifier (the provider's id is "<pool id>|<identifier>").
    ref_attr="identifier",
    attrs={},
    import_id="{user_pool_id}|{identifier}",
    spec={
        "UserPoolId": ("attr", "user_pool_id"),
        "Identifier": ("attr", "identifier"),
        "Name": ("attr", "name"),
        "Scopes": (
            "blocks",
            "scope",
            {
                "ScopeName": ("attr", "scope_name"),
                "ScopeDescription": ("attr", "scope_description"),
            },
        ),
    },
)

# ---------------------------------------------------------------- CloudFront
ORIGIN_ACCESS_CONTROL = SpecMapper(
    tf_type="aws_cloudfront_origin_access_control",
    ref_attr="id",
    attrs={"Id": "id"},
    import_id="{id}",
    spec={
        "OriginAccessControlConfig": (
            "flatten",
            {
                "Name": ("attr", "name"),
                "Description": ("attr", "description"),
                "OriginAccessControlOriginType": (
                    "attr",
                    "origin_access_control_origin_type",
                ),
                "SigningBehavior": ("attr", "signing_behavior"),
                "SigningProtocol": ("attr", "signing_protocol"),
            },
        ),
    },
)

RESPONSE_HEADERS_POLICY = SpecMapper(
    tf_type="aws_cloudfront_response_headers_policy",
    ref_attr="id",
    attrs={"Id": "id"},
    import_id="{id}",
    spec={
        "ResponseHeadersPolicyConfig": (
            "flatten",
            {
                "Name": ("attr", "name"),
                "Comment": ("attr", "comment"),
                "SecurityHeadersConfig": (
                    "block",
                    "security_headers_config",
                    {
                        "ContentSecurityPolicy": (
                            "block",
                            "content_security_policy",
                            {
                                "ContentSecurityPolicy": (
                                    "attr",
                                    "content_security_policy",
                                ),
                                "Override": ("attr", "override"),
                            },
                        ),
                        "ContentTypeOptions": (
                            "block",
                            "content_type_options",
                            {"Override": ("attr", "override")},
                        ),
                        "FrameOptions": (
                            "block",
                            "frame_options",
                            {
                                "FrameOption": ("attr", "frame_option"),
                                "Override": ("attr", "override"),
                            },
                        ),
                        "ReferrerPolicy": (
                            "block",
                            "referrer_policy",
                            {
                                "ReferrerPolicy": ("attr", "referrer_policy"),
                                "Override": ("attr", "override"),
                            },
                        ),
                        "StrictTransportSecurity": (
                            "block",
                            "strict_transport_security",
                            {
                                "AccessControlMaxAgeSec": (
                                    "attr",
                                    "access_control_max_age_sec",
                                ),
                                "IncludeSubdomains": ("attr", "include_subdomains"),
                                "Preload": ("attr", "preload"),
                                "Override": ("attr", "override"),
                            },
                        ),
                        "XSSProtection": (
                            "block",
                            "xss_protection",
                            {
                                "Protection": ("attr", "protection"),
                                "ModeBlock": ("attr", "mode_block"),
                                "ReportUri": ("attr", "report_uri"),
                                "Override": ("attr", "override"),
                            },
                        ),
                    },
                ),
            },
        ),
    },
)

# --------------------------------------------------------------------- WAFv2
# Ref is "name|id|scope"; the provider's id is the IP set's id alone.
WAF_IP_SET = JoinedRefMapper(
    tf_type="aws_wafv2_ip_set",
    ref_attr="id",
    ref_parts=("name", "id", "scope"),
    attrs={"Arn": "arn", "Id": "id"},
    # WAF names allow [\w-] up to 128 characters. Unset, the provider would
    # invent "terraform-..." where CloudFormation names it after the stack.
    required_name=("Name", "name", 128),
    # Create-only in the registry is Name and Scope; the provider also replaces
    # the set for a change of address version.
    force_new=("IPAddressVersion",),
    # The provider's importer takes "<id>/<name>/<scope>".
    import_id="{ip_set_id}/{name}/{scope}",
    spec={
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "Scope": ("attr", "scope"),
        "IPAddressVersion": ("attr", "ip_address_version"),
        "Addresses": ("attr", "addresses"),
        "Tags": ("tags", "tags"),
    },
)

# Ref is the registry's composite identifier, "<ResourceArn>|<WebACLArn>" (what
# Cloud Control's identifier, the awscc id, held). The provider's id is
# "<web acl arn>,<resource arn>", and so is its import id.
WAF_WEB_ACL_ASSOCIATION = JoinedRefMapper(
    tf_type="aws_wafv2_web_acl_association",
    ref_attr="id",
    ref_parts=("resource_arn", "web_acl_arn"),
    attrs={},
    import_id="{web_acl_arn},{resource_arn}",
    spec={
        "ResourceArn": ("attr", "resource_arn"),
        "WebACLArn": ("attr", "web_acl_arn"),
    },
)

MAPPERS: dict[str, Any] = {
    "AWS::Cognito::IdentityPool": IDENTITY_POOL,
    "AWS::Cognito::IdentityPoolRoleAttachment": IDENTITY_POOL_ROLES,
    "AWS::Cognito::UserPoolClient": USER_POOL_CLIENT,
    "AWS::Cognito::UserPoolDomain": USER_POOL_DOMAIN,
    "AWS::Cognito::UserPoolGroup": USER_POOL_GROUP,
    "AWS::Cognito::UserPoolIdentityProvider": IDENTITY_PROVIDER,
    "AWS::Cognito::UserPoolResourceServer": RESOURCE_SERVER,
    "AWS::CloudFront::OriginAccessControl": ORIGIN_ACCESS_CONTROL,
    "AWS::CloudFront::ResponseHeadersPolicy": RESPONSE_HEADERS_POLICY,
    "AWS::WAFv2::IPSet": WAF_IP_SET,
    "AWS::WAFv2::WebACLAssociation": WAF_WEB_ACL_ASSOCIATION,
}
