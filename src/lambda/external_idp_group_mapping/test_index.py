# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the external IdP group mapping Lambda function.

Covers:
- Group claim parsing (JSON array, comma-separated, single value, edge cases)
- Bidirectional group sync (add to target groups, remove from stale groups)
- Error handling (Cognito API failures, missing claims)
- Token override injection
- Provenance: only a user federated through the configured provider may be
  granted groups from custom:idp_groups (a self-set value on a native user
  grants nothing)
- Freshness: only a fresh sign-in is honoured, never a token refresh
- Coverage: every Cognito group template.yaml declares is reachable from an IdP
  claim (TestCognitoGroupCoverage)
- Deployment: template.yaml deploys this directory, not an inline copy
  (TestTheDeployedCodeIsThisFile)
- Tenant grants from the claim under TenantGrantSource=IdpClaim (TestClaimTenantGrant)
"""

import json
import logging
import os
import re
import pytest
from unittest.mock import MagicMock, patch, call


# The Cognito identity provider whose assertions may grant groups.
IDP_NAME = "MyOkta"

# Set env vars BEFORE importing the module so GROUP_MAPPING is populated at module load
ENV_VARS = {
    "ADMIN_GROUP_NAME": "IdP-Admins",
    "AUTHOR_GROUP_NAME": "IdP-Authors",
    "REVIEWER_GROUP_NAME": "IdP-Reviewers",
    "ANNOTATOR_GROUP_NAME": "IdP-Annotators",
    "VIEWER_GROUP_NAME": "IdP-Viewers",
    "PIIREVEALER_GROUP_NAME": "IdP-PiiRevealers",
    "EXTERNAL_IDP_NAME": IDP_NAME,
    "LOG_LEVEL": "DEBUG",
}

TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "template.yaml"
)

# Resource logical id of the pre-token trigger, whose CodeUri is this directory.
TRIGGER_RESOURCE = "ExternalIdPGroupMappingFunction"


def load_template():
    """Parse template.yaml, or skip the calling test if it is not reachable.

    CloudFormation short-form tags (!Ref, !Sub, ...) are not valid YAML tags, so
    they are collapsed to their plain scalar payload: `!Ref ExternalIdPAdminGroupName`
    becomes the string "ExternalIdPAdminGroupName". That is exactly what the
    coverage tests below need — the parameter a group env var is wired to.
    """
    import yaml

    if not os.path.exists(TEMPLATE_PATH):
        pytest.skip("template.yaml not reachable from this test's location")

    class _CfnLoader(yaml.SafeLoader):
        pass

    def _passthrough(loader, _tag_suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return loader.construct_scalar(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        return loader.construct_mapping(node)

    _CfnLoader.add_multi_constructor("!", _passthrough)

    with open(TEMPLATE_PATH) as f:
        return yaml.load(f, Loader=_CfnLoader)


def declared_cognito_groups(template):
    """Every group name the stack creates, read from the template.

    Deliberately derived from `AWS::Cognito::UserPoolGroup` resources rather than
    written out here: a sixth group added to the deployment must then break the
    coverage tests instead of quietly joining Annotator as unmappable from an IdP
    claim (#968).
    """
    return {
        res["Properties"]["GroupName"]
        for res in template["Resources"].values()
        if res.get("Type") == "AWS::Cognito::UserPoolGroup"
    }


def group_env_vars(template):
    """`{env var: stack parameter}` for the trigger's group-mapping variables."""
    variables = template["Resources"][TRIGGER_RESOURCE]["Properties"]["Environment"][
        "Variables"
    ]
    return {k: v for k, v in variables.items() if k.endswith("_GROUP_NAME")}


def load_standalone_copy(env):
    """Import src/lambda/external_idp_group_mapping/index.py under `env`."""
    import importlib
    import index as mod

    env = dict(env)
    env.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with patch.dict(os.environ, env, clear=False):
        importlib.reload(mod)
    return mod


def _make_event(
    username="testuser",
    user_pool_id="us-east-1_abc123",
    idp_groups="",
    extra_attrs=None,
    trigger_source="TokenGeneration_HostedAuth",
):
    """Build a minimal Cognito PreTokenGeneration trigger event."""
    attrs = {"custom:idp_groups": idp_groups}
    if extra_attrs:
        attrs.update(extra_attrs)
    return {
        "userPoolId": user_pool_id,
        "userName": username,
        "triggerSource": trigger_source,
        "request": {"userAttributes": attrs},
    }


def _admin_get_user_response(provider_name=IDP_NAME):
    """An AdminGetUser response for a user federated through `provider_name`.

    Pass provider_name=None for a native (non-federated) user, who has no
    `identities` attribute at all.

    The `identities` value below is the shape Cognito actually returns — captured
    from a live pool with a SAML provider and `AdminLinkProviderForUser`. Note
    `primary` and `dateCreated` come back as *strings*, not a boolean and an int;
    the handler reads neither, and this fixture keeps the real shape so that
    stays true.
    """
    attributes = [{"Name": "email", "Value": "testuser@example.com"}]
    if provider_name is not None:
        attributes.append(
            {
                "Name": "identities",
                "Value": json.dumps(
                    [
                        {
                            "dateCreated": "1788903903014",
                            "userId": "testuser@example.com",
                            "providerName": provider_name,
                            "providerType": "SAML",
                            "issuer": None,
                            "primary": "false",
                        }
                    ]
                ),
            }
        )
    return {"Username": "testuser", "UserAttributes": attributes}


def _override_groups(result):
    """The groups the handler asked Cognito to put in the token, or None.

    Reads whichever response key is present. The two names are not
    interchangeable — Cognito reads `claimsOverrideDetails` for a V1_0 trigger and
    `claimsAndScopeOverrideDetails` for V2_0/V3_0 — so the handler emits both and
    tests assert on both (see TestTokenOverrideShape).
    """
    response = result.get("response") or {}
    details = response.get("claimsOverrideDetails") or response.get(
        "claimsAndScopeOverrideDetails"
    )
    if not details:
        return None
    return (details.get("groupOverrideDetails") or {}).get("groupsToOverride")


# ============================================================
# Group parsing tests
# ============================================================


class TestParseIdpGroups:
    """Tests for parse_idp_groups handling various claim formats."""

    @pytest.fixture(autouse=True)
    def _load_module(self):
        with patch.dict(os.environ, ENV_VARS, clear=False):
            import importlib
            import index as mod

            importlib.reload(mod)
            self.parse = mod.parse_idp_groups

    def test_json_array(self):
        assert self.parse('["IdP-Admins", "IdP-Authors"]') == [
            "IdP-Admins",
            "IdP-Authors",
        ]

    def test_json_array_single(self):
        assert self.parse('["IdP-Admins"]') == ["IdP-Admins"]

    def test_comma_separated(self):
        assert self.parse("IdP-Admins, IdP-Authors") == ["IdP-Admins", "IdP-Authors"]

    def test_single_value(self):
        assert self.parse("IdP-Admins") == ["IdP-Admins"]

    def test_empty_string(self):
        assert self.parse("") == []

    def test_none(self):
        assert self.parse(None) == []

    def test_whitespace_only(self):
        assert self.parse("   ") == []

    def test_json_array_with_extra_whitespace(self):
        result = self.parse('  ["IdP-Admins" , "IdP-Authors"]  ')
        assert result == ["IdP-Admins", "IdP-Authors"]

    def test_malformed_json_array_fallback(self):
        """Malformed JSON that starts with [ should fall back to split parsing."""
        result = self.parse("[IdP-Admins, IdP-Authors]")
        assert "IdP-Admins" in result
        assert "IdP-Authors" in result

    def test_comma_separated_with_spaces(self):
        assert self.parse("  IdP-Admins ,  IdP-Authors , IdP-Viewers  ") == [
            "IdP-Admins",
            "IdP-Authors",
            "IdP-Viewers",
        ]


# ============================================================
# Handler tests
# ============================================================


@pytest.mark.unit
class TestHandler:
    """Tests for the Lambda handler function."""

    @pytest.fixture(autouse=True)
    def _load_module(self, monkeypatch):
        """Reload module with env vars and mock the cognito client.

        The mock user is federated through the configured provider by default, so
        these tests exercise the group-sync behaviour. Provenance and freshness
        are covered by TestProvenanceAndFreshness.
        """
        with patch.dict(os.environ, ENV_VARS, clear=False):
            import importlib
            import index as mod

            importlib.reload(mod)
            self.mod = mod
            self.handler = mod.handler
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    def test_no_idp_groups_claim_returns_event_unchanged(self):
        """When custom:idp_groups is empty, handler returns event without calling Cognito."""
        event = _make_event(idp_groups="")
        result = self.handler(event, None)
        assert result is event
        self.mock_cognito.admin_list_groups_for_user.assert_not_called()

    def test_no_matching_groups_returns_event_unchanged(self):
        """When IdP groups don't match any mapping, handler returns event without syncing."""
        event = _make_event(idp_groups="UnknownGroup")
        result = self.handler(event, None)
        assert result is event
        self.mock_cognito.admin_list_groups_for_user.assert_not_called()

    def test_adds_user_to_mapped_groups(self):
        """User with IdP-Admins should be added to Cognito Admin group."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )
        # Verify token override
        override = result["response"]["claimsAndScopeOverrideDetails"][
            "groupOverrideDetails"
        ]
        assert "Admin" in override["groupsToOverride"]

    def test_multiple_groups_added(self):
        """User with multiple IdP groups should be added to all matching Cognito groups."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        event = _make_event(idp_groups="IdP-Admins, IdP-Reviewers")

        result = self.handler(event, None)

        add_calls = self.mock_cognito.admin_add_user_to_group.call_args_list
        added_groups = {c.kwargs["GroupName"] for c in add_calls}
        assert added_groups == {"Admin", "Reviewer"}

    def test_skips_already_assigned_groups(self):
        """User already in Admin should not be re-added."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "Admin"}]
        }
        event = _make_event(idp_groups="IdP-Admins")

        self.handler(event, None)

        self.mock_cognito.admin_add_user_to_group.assert_not_called()

    def test_removes_stale_managed_groups(self):
        """User currently in Admin+Author but IdP only says Author → remove from Admin."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "Admin"}, {"GroupName": "Author"}]
        }
        event = _make_event(idp_groups="IdP-Authors")

        self.handler(event, None)

        self.mock_cognito.admin_remove_user_from_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )
        self.mock_cognito.admin_add_user_to_group.assert_not_called()

    def test_does_not_remove_unmanaged_groups(self):
        """Groups not in the mapping (e.g., 'CustomGroup') should not be removed."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "CustomGroup"}, {"GroupName": "Author"}]
        }
        event = _make_event(idp_groups="IdP-Authors")

        self.handler(event, None)

        self.mock_cognito.admin_remove_user_from_group.assert_not_called()

    def test_token_override_contains_all_target_groups(self):
        """The groupsToOverride in the response should list all target groups."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        event = _make_event(idp_groups='["IdP-Admins", "IdP-Viewers"]')

        result = self.handler(event, None)

        override_groups = set(
            result["response"]["claimsAndScopeOverrideDetails"]["groupOverrideDetails"][
                "groupsToOverride"
            ]
        )
        assert override_groups == {"Admin", "Viewer"}

    def test_list_groups_api_failure_returns_event(self):
        """If admin_list_groups_for_user fails, handler returns event gracefully."""
        self.mock_cognito.admin_list_groups_for_user.side_effect = Exception(
            "AccessDenied"
        )
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        assert result is event
        self.mock_cognito.admin_add_user_to_group.assert_not_called()

    def test_add_group_api_failure_continues(self):
        """If adding to one group fails, the handler should continue with others."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        self.mock_cognito.admin_add_user_to_group.side_effect = [
            Exception("Throttled"),  # first call fails
            None,  # second call succeeds
        ]
        event = _make_event(idp_groups="IdP-Admins, IdP-Authors")

        result = self.handler(event, None)

        # Should still have attempted both adds
        assert self.mock_cognito.admin_add_user_to_group.call_count == 2
        # Token override should still contain both target groups
        override_groups = set(
            result["response"]["claimsAndScopeOverrideDetails"]["groupOverrideDetails"][
                "groupsToOverride"
            ]
        )
        assert override_groups == {"Admin", "Author"}

    def test_remove_group_api_failure_continues(self):
        """If removing from a group fails, handler should continue gracefully."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "Admin"}, {"GroupName": "Author"}]
        }
        self.mock_cognito.admin_remove_user_from_group.side_effect = Exception(
            "Throttled"
        )
        event = _make_event(idp_groups="IdP-Authors")

        result = self.handler(event, None)

        # Should still return event with token override
        assert "claimsAndScopeOverrideDetails" in result["response"]

    def test_json_array_groups_claim(self):
        """Groups sent as a JSON array should be parsed correctly."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        event = _make_event(idp_groups=json.dumps(["IdP-Admins", "IdP-Reviewers"]))

        result = self.handler(event, None)

        add_calls = self.mock_cognito.admin_add_user_to_group.call_args_list
        added_groups = {c.kwargs["GroupName"] for c in add_calls}
        assert added_groups == {"Admin", "Reviewer"}

    def test_missing_user_attributes_key(self):
        """Event with no custom:idp_groups attribute should return unchanged."""
        event = {
            "userPoolId": "us-east-1_abc123",
            "userName": "testuser",
            "triggerSource": "TokenGeneration_HostedAuth",
            "request": {"userAttributes": {}},
        }
        result = self.handler(event, None)
        assert result is event


# ============================================================
# Provenance and freshness tests
# ============================================================


@pytest.mark.unit
class TestProvenanceAndFreshness:
    """The attribute only grants groups when the IdP put it there.

    `custom:idp_groups` is mutable and — when IdP-mapped — writable by the app
    client, so a user's own access token can set it via UpdateUserAttributes.
    These tests pin the two checks that stop a self-set value from granting
    groups.
    """

    @pytest.fixture(autouse=True)
    def _load_module(self, monkeypatch):
        with patch.dict(os.environ, ENV_VARS, clear=False):
            import importlib
            import index as mod

            importlib.reload(mod)
            self.mod = mod
            self.handler = mod.handler
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    def _assert_nothing_granted(self, result, event):
        """No group membership change and no token override."""
        assert result is event
        self.mock_cognito.admin_add_user_to_group.assert_not_called()
        self.mock_cognito.admin_remove_user_from_group.assert_not_called()
        assert "claimsAndScopeOverrideDetails" not in result.get("response", {})

    def test_native_user_self_set_attribute_grants_nothing(self):
        """A native user who sets custom:idp_groups on themselves gains no groups.

        Without the provenance check, any value a user put in the attribute would
        be mapped, so a Viewer naming the admin IdP group would be added to the
        Admin group. This is the case the check exists for.
        """
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response(
            provider_name=None
        )
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    def test_user_federated_via_other_provider_grants_nothing(self):
        """Being federated through some *other* provider is not enough."""
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response(
            provider_name="SomeOtherIdP"
        )
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    def test_federated_user_is_granted_groups(self):
        """The positive case: federated through the configured provider."""
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )
        override = result["response"]["claimsAndScopeOverrideDetails"][
            "groupOverrideDetails"
        ]
        assert override["groupsToOverride"] == ["Admin"]

    def test_token_refresh_grants_nothing(self):
        """A refresh re-reads stored state, which the user may have written.

        Skipping the refresh closes the path where a federated user self-sets the
        attribute after sign-in and then refreshes to pick up the new groups.
        """
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        event = _make_event(
            idp_groups="IdP-Admins", trigger_source="TokenGeneration_RefreshTokens"
        )

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)
        self.mock_cognito.admin_get_user.assert_not_called()

    def test_unknown_trigger_source_grants_nothing(self):
        """Anything not on the fresh-sign-in list is treated as untrusted."""
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        event = _make_event(
            idp_groups="IdP-Admins", trigger_source="TokenGeneration_Future"
        )

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    @pytest.mark.parametrize(
        "trigger_source",
        [
            "TokenGeneration_HostedAuth",
            "TokenGeneration_Authentication",
            "TokenGeneration_NewPasswordChallenge",
            "TokenGeneration_AuthenticateDevice",
        ],
    )
    def test_fresh_sign_in_sources_are_honoured(self, trigger_source):
        """Every non-refresh sign-in source maps groups."""
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        event = _make_event(idp_groups="IdP-Authors", trigger_source=trigger_source)

        result = self.handler(event, None)

        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Author"
        )
        assert "claimsAndScopeOverrideDetails" in result["response"]

    def test_admin_get_user_failure_fails_closed(self):
        """An unreadable user is not a trusted user."""
        self.mock_cognito.admin_get_user.side_effect = Exception("AccessDenied")
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    def test_unparseable_identities_fails_closed(self):
        """A malformed identities value grants nothing rather than being ignored."""
        self.mock_cognito.admin_get_user.return_value = {
            "UserAttributes": [{"Name": "identities", "Value": "not-json"}]
        }
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    def test_empty_identities_list_fails_closed(self):
        """An empty identities array names no provider, so it matches none."""
        self.mock_cognito.admin_get_user.return_value = {
            "UserAttributes": [{"Name": "identities", "Value": "[]"}]
        }
        event = _make_event(idp_groups="IdP-Admins")

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)

    def test_no_configured_provider_grants_nothing(self, monkeypatch):
        """With EXTERNAL_IDP_NAME unset no provider is trusted, so nothing is granted."""
        env = dict(ENV_VARS)
        env["EXTERNAL_IDP_NAME"] = ""
        with patch.dict(os.environ, env, clear=False):
            import importlib
            import index as mod

            importlib.reload(mod)
            mock_cognito = MagicMock()
            mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            monkeypatch.setattr(mod, "cognito", mock_cognito)

            event = _make_event(idp_groups="IdP-Admins")
            result = mod.handler(event, None)

            assert result is event
            mock_cognito.admin_add_user_to_group.assert_not_called()
            mock_cognito.admin_get_user.assert_not_called()

    def test_provenance_is_not_read_from_the_event(self):
        """An `identities` attribute in the event does not substitute for AdminGetUser.

        The event's userAttributes mirror stored attributes; provenance must come
        from the AdminGetUser read so the decision rests on one server-side source.
        """
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response(
            provider_name=None
        )
        event = _make_event(
            idp_groups="IdP-Admins",
            extra_attrs={
                "identities": json.dumps([{"providerName": IDP_NAME}]),
            },
        )

        result = self.handler(event, None)

        self._assert_nothing_granted(result, event)


# ============================================================
# The deployed code is this directory
# ============================================================


@pytest.mark.unit
class TestTheDeployedCodeIsThisFile:
    """template.yaml deploys src/lambda/external_idp_group_mapping, not an inline copy.

    The trigger used to carry an InlineCode copy of this handler, and the tests here
    ran against both. With one copy, what has to hold instead is that the template
    points at it: an InlineCode or CodeUri reintroduced beside the image would deploy code no
    test in this file runs.
    """

    def test_the_trigger_deploys_this_directory(self):
        """An image built from this directory, with the default handler."""
        resource = load_template()["Resources"][TRIGGER_RESOURCE]
        props = resource["Properties"]
        assert "InlineCode" not in props and "CodeUri" not in props
        assert props["PackageType"] == "Image"
        assert os.path.normpath(resource["Metadata"]["IdpImage"]["source"]) == (
            os.path.join("src", "lambda", "external_idp_group_mapping")
        )
        # No ImageConfig.Command: the python recipe's CMD is index.handler.
        assert "ImageConfig" not in props


# ============================================================
# Token override response shape
# ============================================================


@pytest.mark.unit
class TestTokenOverrideShape:
    """Cognito reads a different response key per trigger event version.

    `claimsOverrideDetails` is the V1_0 name; `claimsAndScopeOverrideDetails` is
    V2_0/V3_0. template.yaml registers the trigger with `PreTokenGeneration:`,
    which is V1_0, so emitting only the V2 name meant Cognito silently ignored the
    override and a first sign-in produced a token with no group claim — confirmed
    against a deployed pool. The handler emits both; these tests keep it that way.
    """

    @pytest.fixture(autouse=True)
    def _load_module(self, monkeypatch):
        with patch.dict(os.environ, ENV_VARS, clear=False):
            import importlib
            import index as mod

            importlib.reload(mod)
            self.handler = mod.handler
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    def test_emits_the_v1_key(self):
        result = self.handler(_make_event(idp_groups="IdP-Admins"), None)
        details = result["response"]["claimsOverrideDetails"]
        assert details["groupOverrideDetails"]["groupsToOverride"] == ["Admin"]

    def test_emits_the_v2_key(self):
        result = self.handler(_make_event(idp_groups="IdP-Admins"), None)
        details = result["response"]["claimsAndScopeOverrideDetails"]
        assert details["groupOverrideDetails"]["groupsToOverride"] == ["Admin"]

    def test_both_keys_agree(self):
        result = self.handler(_make_event(idp_groups="IdP-Admins, IdP-Viewers"), None)
        v1 = result["response"]["claimsOverrideDetails"]
        v2 = result["response"]["claimsAndScopeOverrideDetails"]
        assert v1 == v2

    def test_neither_key_appears_when_nothing_is_granted(self):
        """A skipped sign-in must not emit an empty override under either name."""
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response(
            provider_name=None
        )
        result = self.handler(_make_event(idp_groups="IdP-Admins"), None)
        response = result.get("response") or {}
        assert "claimsOverrideDetails" not in response
        assert "claimsAndScopeOverrideDetails" not in response


# ============================================================
# Module-level GROUP_MAPPING tests
# ============================================================


class TestGroupMapping:
    """Tests for GROUP_MAPPING initialization from environment variables.

    Each test here reloads ``index``, which re-executes its module-level
    ``boto3.client("cognito-idp")``. Because ``clear=True`` wipes the whole
    environment, that client construction has no region unless one is put back,
    and botocore then raises ``NoRegionError`` — so these three tests passed only
    on a machine whose region comes from the shared AWS config file (which
    ``clear=True`` cannot reach) and failed on any CI runner, where the region is
    an environment variable or absent. ``AWS_DEFAULT_REGION`` is therefore
    restored in each dictionary below.

    This is the one case ``conftest.py`` cannot cover, which is why the region
    appears in both places. ``conftest.py`` populates the process environment
    before collection, and ``clear=True`` removes it again for the duration of
    these three tests specifically. Neither setting can affect what is asserted:
    ``GROUP_MAPPING`` is built from the ``*_GROUP_NAME`` variables only.
    """

    def test_partial_env_vars(self):
        """Only configured env vars should appear in GROUP_MAPPING."""
        partial_env = {
            "ADMIN_GROUP_NAME": "MyAdmins",
            "LOG_LEVEL": "INFO",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with patch.dict(os.environ, partial_env, clear=True):
            import importlib
            import index as mod

            importlib.reload(mod)
            assert mod.GROUP_MAPPING == {"MyAdmins": "Admin"}
            assert mod.COGNITO_GROUPS == {"Admin"}

    def test_empty_env_vars(self):
        """No group env vars → empty mapping."""
        cleared = {"LOG_LEVEL": "INFO", "AWS_DEFAULT_REGION": "us-east-1"}
        with patch.dict(os.environ, cleared, clear=True):
            import importlib
            import index as mod

            importlib.reload(mod)
            assert mod.GROUP_MAPPING == {}
            assert mod.COGNITO_GROUPS == set()

    def test_whitespace_env_vars_ignored(self):
        """Env vars with only whitespace should be ignored."""
        env = {
            "ADMIN_GROUP_NAME": "  ",
            "AUTHOR_GROUP_NAME": "Authors",
            "LOG_LEVEL": "INFO",
            "AWS_DEFAULT_REGION": "us-east-1",
        }
        with patch.dict(os.environ, env, clear=True):
            import importlib
            import index as mod

            importlib.reload(mod)
            assert "  " not in mod.GROUP_MAPPING
            assert mod.GROUP_MAPPING == {"Authors": "Author"}


# ============================================================
# Every declared Cognito group is reachable from an IdP claim
# ============================================================

# index.py is the one copy that deploys (TestTheDeployedCodeIsThisFile).
COPY_LOADERS = {"standalone": load_standalone_copy}


def _role_from_parameter(parameter_name):
    """`ExternalIdPAnnotatorGroupName` -> `Annotator`."""
    match = re.fullmatch(r"ExternalIdP(?P<role>\w+)GroupName", parameter_name)
    assert match, f"unexpected group parameter name: {parameter_name}"
    return match.group("role")


@pytest.mark.unit
class TestCognitoGroupCoverage:
    """Every Cognito group the stack creates must be assignable from an IdP claim.

    Nothing here writes the group names out. They are read from the
    `AWS::Cognito::UserPoolGroup` resources in template.yaml, so a sixth group
    added to the deployment fails these tests rather than silently becoming
    unmappable — which is the shape of the defect this class exists for (#968:
    `Annotator` was declared as a group with no `ExternalIdPAnnotatorGroupName`
    parameter and no `ANNOTATOR_GROUP_NAME` anywhere, so a federated user could
    never hold it).
    """

    def test_every_group_has_a_stack_parameter_wired_to_the_trigger(self):
        """Each declared group needs a parameter, an env var, and the wiring."""
        template = load_template()
        declared = declared_cognito_groups(template)
        env_to_parameter = group_env_vars(template)

        wired_roles = {
            _role_from_parameter(param) for param in env_to_parameter.values()
        }
        assert wired_roles == declared, (
            "every AWS::Cognito::UserPoolGroup must have an "
            "ExternalIdP<Role>GroupName parameter wired into "
            f"{TRIGGER_RESOURCE}'s environment. Declared but not wired: "
            f"{sorted(declared - wired_roles)}; wired but not declared: "
            f"{sorted(wired_roles - declared)}"
        )

        # The env var name and the parameter must agree, or the handler reads a
        # variable the template never sets.
        for env_key, parameter in env_to_parameter.items():
            role = _role_from_parameter(parameter)
            assert env_key == f"{role.upper()}_GROUP_NAME", (
                f"{parameter} is wired to {env_key}; the handler builds its "
                f"mapping from {role.upper()}_GROUP_NAME"
            )
            assert parameter in template["Parameters"], (
                f"{parameter} is referenced by {TRIGGER_RESOURCE} but not declared"
            )
            assert template["Parameters"][parameter]["Type"] == "String"
            assert template["Parameters"][parameter]["Default"] == ""

    def test_every_group_parameter_is_in_the_console_parameter_group(self):
        """A parameter missing from the Interface lands in "other parameters"."""
        template = load_template()
        interface = template["Metadata"]["AWS::CloudFormation::Interface"]
        grouped = {
            param
            for group in interface["ParameterGroups"]
            for param in group["Parameters"]
        }
        for parameter in group_env_vars(template).values():
            assert parameter in grouped, (
                f"{parameter} is not listed in any AWS::CloudFormation::Interface "
                "ParameterGroup, so it renders in an ungrouped bucket on the "
                "deploy screen"
            )

    def test_every_group_parameter_is_stripped_by_the_headless_transform(self):
        """The headless template has no Cognito, so it must drop these.

        A parameter left behind is a parameter with no consumer: the transform
        removes `ExternalIdPGroupMappingFunction` itself, so the headless
        template would carry an input that does nothing.
        """
        transform = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "..",
            "..",
            "lib",
            "idp_sdk",
            "idp_sdk",
            "_core",
            "template_transform.py",
        )
        if not os.path.exists(transform):
            pytest.skip("template_transform.py not reachable from this location")

        with open(transform) as f:
            source = f.read()

        for parameter in group_env_vars(load_template()).values():
            assert re.search(rf'^\s+"{parameter}",$', source, re.M), (
                f"{parameter} must be listed in parameters_to_remove in "
                "lib/idp_sdk/idp_sdk/_core/template_transform.py"
            )

    @pytest.mark.parametrize("copy_name", sorted(COPY_LOADERS))
    def test_mapping_covers_every_declared_group(self, copy_name):
        """With every group env var set, the mapping must produce every group."""
        template = load_template()
        declared = declared_cognito_groups(template)
        env = {
            env_key: f"IdP-{_role_from_parameter(parameter)}s"
            for env_key, parameter in group_env_vars(template).items()
        }
        env["EXTERNAL_IDP_NAME"] = IDP_NAME

        mod = COPY_LOADERS[copy_name](env)

        mapped = set(mod.GROUP_MAPPING.values())
        assert mapped == declared, (
            f"the {copy_name} copy of the handler maps {sorted(mapped)}, but the "
            f"stack declares {sorted(declared)}. Missing: "
            f"{sorted(declared - mapped)}"
        )
        assert mod.COGNITO_GROUPS == declared

    def test_annotator_is_unmanaged_when_the_parameter_is_left_empty(self):
        """An empty parameter keeps Annotator under manual control.

        `COGNITO_GROUPS` is the set the trigger removes a user from, so an
        operator who assigns Annotator by hand keeps it across federated
        sign-ins as long as ExternalIdPAnnotatorGroupName is unset. That is what
        makes the parameter safe to pick up on an existing stack with no
        operator action.
        """
        # CloudFormation always sets the variable; an unsupplied parameter
        # arrives as the empty string, which is the case the handler must ignore.
        env = dict(ENV_VARS, ANNOTATOR_GROUP_NAME="")
        for mod in (load_standalone_copy(env),):
            assert "Annotator" not in mod.COGNITO_GROUPS
            assert "Annotator" not in set(mod.GROUP_MAPPING.values())
            # The others are unaffected.
            assert mod.COGNITO_GROUPS == {
                "Admin",
                "Author",
                "Reviewer",
                "Viewer",
                "PiiRevealer",
            }


@pytest.mark.unit
class TestPiiRevealerIsAPermissionNotARole:
    """PiiRevealer is synced from the claim but never counts as a role."""

    def test_it_is_a_capability_group(self):
        mod = load_standalone_copy(ENV_VARS)
        assert mod.GROUP_MAPPING["IdP-PiiRevealers"] == "PiiRevealer"
        assert "PiiRevealer" in mod.CAPABILITY_GROUPS
        assert "PiiRevealer" not in mod._PERSONA_ORDER

    def test_the_tenant_grant_sees_role_groups_only(self, monkeypatch):
        mod = load_standalone_copy(ENV_VARS)
        seen = {}
        monkeypatch.setattr(mod, "grants_tenants_from_claim", lambda: True)
        monkeypatch.setattr(mod, "load_tenants", lambda: [])
        monkeypatch.setattr(
            mod,
            "apply_claim_grant",
            lambda attrs, user, idp_groups, target_groups, tenants: seen.update(
                target=set(target_groups)
            ),
        )
        cognito = MagicMock()
        cognito.admin_get_user.return_value = {
            "UserAttributes": [
                {
                    "Name": "identities",
                    "Value": json.dumps([{"providerName": IDP_NAME}]),
                }
            ]
        }
        cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        monkeypatch.setattr(mod, "cognito", cognito)
        event = {
            "triggerSource": "TokenGeneration_Authentication",
            "userPoolId": "pool",
            "userName": "okta_reviewer",
            "request": {
                "userAttributes": {
                    "custom:idp_groups": '["IdP-Reviewers", "IdP-PiiRevealers"]',
                    "email": "r@example.com",
                    "sub": "s-1",
                }
            },
        }
        out = mod.handler(event, None)
        assert seen["target"] == {"Reviewer"}
        override = out["response"]["claimsOverrideDetails"]["groupOverrideDetails"]
        assert set(override["groupsToOverride"]) == {"Reviewer", "PiiRevealer"}

    @pytest.mark.parametrize("held", [True, False])
    def test_a_hand_assigned_revealer_stays_in_the_token(self, monkeypatch, held):
        # No IdP group mapped to PiiRevealer: membership is managed by hand.
        mod = load_standalone_copy(dict(ENV_VARS, PIIREVEALER_GROUP_NAME=""))
        assert "PiiRevealer" not in mod.COGNITO_GROUPS
        monkeypatch.setattr(mod, "grants_tenants_from_claim", lambda: False)
        cognito = MagicMock()
        cognito.admin_get_user.return_value = {
            "UserAttributes": [
                {
                    "Name": "identities",
                    "Value": json.dumps([{"providerName": IDP_NAME}]),
                }
            ]
        }
        groups = [{"GroupName": "Reviewer"}]
        if held:
            groups.append({"GroupName": "PiiRevealer"})
        cognito.admin_list_groups_for_user.return_value = {"Groups": groups}
        monkeypatch.setattr(mod, "cognito", cognito)
        event = {
            "triggerSource": "TokenGeneration_Authentication",
            "userPoolId": "pool",
            "userName": "okta_reviewer",
            "request": {
                "userAttributes": {
                    "custom:idp_groups": '["IdP-Reviewers"]',
                    "email": "r@example.com",
                    "sub": "s-1",
                }
            },
        }
        out = mod.handler(event, None)
        override = out["response"]["claimsOverrideDetails"]["groupOverrideDetails"]
        expected = {"Reviewer", "PiiRevealer"} if held else {"Reviewer"}
        assert set(override["groupsToOverride"]) == expected
        cognito.admin_remove_user_from_group.assert_not_called()


@pytest.mark.unit
class TestGroupSync:
    """The add/remove side effects, through the module loader the coverage tests use.

    Kept parametrised over `COPY_LOADERS` so that a second copy of the handler,
    should one ever be deployed again, is run through the same assertions rather
    than covered by a mapping comparison that says nothing about its logic.
    """

    @pytest.fixture(params=sorted(COPY_LOADERS), autouse=True)
    def _load(self, request, monkeypatch):
        mod = COPY_LOADERS[request.param](ENV_VARS)
        self.handler = mod.handler
        self.mock_cognito = MagicMock()
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    def test_adds_the_mapped_group(self):
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}

        result = self.handler(_make_event(idp_groups="IdP-Admins"), None)

        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )
        assert _override_groups(result) == ["Admin"]

    def test_removes_a_managed_group_the_claim_no_longer_names(self):
        """The removal loop. Deleting it passed every other test in this file."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "Admin"}, {"GroupName": "Author"}]
        }

        self.handler(_make_event(idp_groups="IdP-Authors"), None)

        self.mock_cognito.admin_remove_user_from_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )
        self.mock_cognito.admin_add_user_to_group.assert_not_called()

    def test_does_not_remove_a_group_it_does_not_manage(self):
        """Only groups in COGNITO_GROUPS are eligible for removal."""
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "CustomGroup"}, {"GroupName": "Author"}]
        }

        self.handler(_make_event(idp_groups="IdP-Authors"), None)

        self.mock_cognito.admin_remove_user_from_group.assert_not_called()

    def test_does_not_re_add_a_group_the_user_already_holds(self):
        self.mock_cognito.admin_list_groups_for_user.return_value = {
            "Groups": [{"GroupName": "Admin"}]
        }

        self.handler(_make_event(idp_groups="IdP-Admins"), None)

        self.mock_cognito.admin_add_user_to_group.assert_not_called()


@pytest.mark.unit
class TestAnnotatorClaimGrantsTheAnnotatorGroup:
    """A federated claim naming the annotator IdP group yields `Annotator`."""

    @pytest.fixture(params=sorted(COPY_LOADERS), autouse=True)
    def _load(self, request, monkeypatch):
        mod = COPY_LOADERS[request.param](ENV_VARS)
        self.handler = mod.handler
        self.mock_cognito = MagicMock()
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    def test_annotator_claim_is_added_to_the_annotator_group(self):
        event = _make_event(idp_groups="IdP-Annotators")

        result = self.handler(event, None)

        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Annotator"
        )
        assert _override_groups(result) == ["Annotator"]

    def test_annotator_alongside_another_role(self):
        """A claim naming two groups grants both."""
        event = _make_event(idp_groups='["IdP-Annotators", "IdP-Reviewers"]')

        result = self.handler(event, None)

        added = {
            c.kwargs["GroupName"]
            for c in self.mock_cognito.admin_add_user_to_group.call_args_list
        }
        assert added == {"Annotator", "Reviewer"}
        assert set(_override_groups(result)) == {"Annotator", "Reviewer"}


@pytest.mark.unit
class TestUnmappedGroupLogging:
    """Discarded claim values are named in the log.

    An operator debugging "my federated user has no permissions" needs to know
    which claim values the trigger threw away. The all-unmapped case already
    warned, but a claim carrying one mapped name *plus* an unmapped one produced
    no warning at all, because the no-target warning is skipped once
    `target_groups` is non-empty.

    Group names only: neither the event nor the whole claim set is logged.
    """

    @pytest.fixture(params=sorted(COPY_LOADERS), autouse=True)
    def _load(self, request, monkeypatch):
        mod = COPY_LOADERS[request.param](ENV_VARS)
        self.handler = mod.handler
        self.mock_cognito = MagicMock()
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
        self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
        monkeypatch.setattr(mod, "cognito", self.mock_cognito)

    @staticmethod
    def _warnings(caplog):
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]

    def test_unmapped_group_is_named_when_another_group_maps(self, caplog):
        """The mixed case, which produced no diagnostic at all before."""
        with caplog.at_level(logging.WARNING):
            self.handler(_make_event(idp_groups="IdP-Admins, Finance-EMEA"), None)

        matching = [m for m in self._warnings(caplog) if "Finance-EMEA" in m]
        assert matching, (
            "an IdP group with no Cognito mapping must be named in a warning "
            "even when another group in the same claim maps. Warnings: "
            f"{self._warnings(caplog)}"
        )
        assert "testuser" in matching[0]
        # The mapped group still takes effect.
        self.mock_cognito.admin_add_user_to_group.assert_called_once_with(
            UserPoolId="us-east-1_abc123", Username="testuser", GroupName="Admin"
        )

    def test_every_unmapped_group_is_named(self, caplog):
        with caplog.at_level(logging.WARNING):
            self.handler(
                _make_event(
                    idp_groups='["IdP-Authors", "Contractors", "Finance-EMEA"]'
                ),
                None,
            )

        joined = " ".join(self._warnings(caplog))
        assert "Contractors" in joined and "Finance-EMEA" in joined

    def test_all_unmapped_groups_are_named(self, caplog):
        with caplog.at_level(logging.WARNING):
            self.handler(_make_event(idp_groups="Contractors"), None)

        assert any("Contractors" in m for m in self._warnings(caplog))
        self.mock_cognito.admin_add_user_to_group.assert_not_called()

    def test_no_unmapped_warning_when_every_group_maps(self, caplog):
        with caplog.at_level(logging.WARNING):
            self.handler(_make_event(idp_groups="IdP-Admins, IdP-Annotators"), None)

        assert not any("no Cognito mapping" in m for m in self._warnings(caplog)), (
            self._warnings(caplog)
        )


# ============================================================
# Tenant grants from the claim (TenantGrantSource=IdpClaim)
# ============================================================

USERS_TABLE = "users"
CONFIG_TABLE = "config"
GRANT_ENV = dict(
    ENV_VARS,
    TENANT_GRANT_SOURCE="IdpClaim",
    USERS_TABLE_NAME=USERS_TABLE,
    CONFIGURATION_TABLE_NAME=CONFIG_TABLE,
)
USER_ROW_KEY = {"PK": "USER#u1", "SK": "USER#u1"}


def _grant_tables():
    import boto3

    # The handler's own resource, in whatever region the environment names.
    ddb = boto3.resource("dynamodb")
    users = ddb.create_table(
        TableName=USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "email", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "EmailIndex",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    config = ddb.create_table(
        TableName=CONFIG_TABLE,
        KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "Configuration", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    from idp_common.config.tenants import TenantStore

    store = TenantStore(config)
    store.put("acme", ["clients/acme/"], "acme-*", granted_by=["tenant.acme"])
    store.put("globex", ["clients/globex/"], "globex_*", granted_by=["tenant.globex"])
    users.put_item(
        Item={
            **USER_ROW_KEY,
            "userId": "u1",
            "email": "testuser@example.com",
            "persona": "Viewer",
            "allowedConfigVersions": ["globex_*"],
        }
    )
    return users


@pytest.mark.unit
class TestClaimTenantGrant:
    """Under IdpClaim the claim writes the user's tenant at each fresh sign-in.

    Run against moto tables and the real `idp_common` writer, because the row and
    the pointer are what every scope consumer reads; a mocked writer would prove
    only that it was called.
    """

    @pytest.fixture(autouse=True)
    def _load(self, monkeypatch):
        from moto import mock_aws

        for key, value in GRANT_ENV.items():
            monkeypatch.setenv(key, value)
        with mock_aws():
            self.users = _grant_tables()
            self.mod = load_standalone_copy(GRANT_ENV)
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(self.mod, "cognito", self.mock_cognito)
            yield

    def _event(self, claim, **kwargs):
        return _make_event(
            idp_groups=claim,
            extra_attrs={"email": "testuser@example.com", "sub": "sub-1"},
            **kwargs,
        )

    def _scope(self):
        return self.users.get_item(Key=USER_ROW_KEY)["Item"].get(
            "allowedConfigVersions"
        )

    def test_the_claim_grants_its_tenant(self):
        result = self.mod.handler(self._event('["IdP-Viewers", "tenant.acme"]'), None)
        row = self.users.get_item(Key=USER_ROW_KEY)["Item"]
        assert row["allowedConfigVersions"] == ["acme-*"]
        assert row["scopeTenant"] == "acme"
        assert row["scopeSource"] == "idp"
        # The pointer that keeps the scope on the account whatever its address.
        pointer = self.users.get_item(Key={"PK": "SUB#sub-1", "SK": "SUB#sub-1"})
        assert pointer["Item"]["userId"] == "u1"
        # The role half of the claim is unaffected.
        assert _override_groups(result) == ["Viewer"]

    def test_a_grant_value_is_not_reported_as_an_unmapped_group(self, caplog):
        with caplog.at_level(logging.WARNING):
            self.mod.handler(self._event('["IdP-Viewers", "tenant.acme"]'), None)
        assert "tenant.acme" not in caplog.text

    def test_two_tenants_grant_none(self, caplog):
        with caplog.at_level(logging.WARNING):
            self.mod.handler(
                self._event('["IdP-Viewers", "tenant.acme", "tenant.globex"]'), None
            )
        assert self._scope() == ["!no-tenant-granted"]
        assert "granted tenants acme, globex" in caplog.text

    @pytest.mark.parametrize("claim", ['["IdP-Viewers"]', ""])
    def test_a_claim_granting_no_tenant_removes_the_previous_one(self, claim):
        self.mod.handler(self._event(claim), None)
        assert self._scope() == ["!no-tenant-granted"]

    def test_a_refresh_writes_nothing(self):
        self.mod.handler(
            self._event(
                '["tenant.acme"]', trigger_source="TokenGeneration_RefreshTokens"
            ),
            None,
        )
        assert self._scope() == ["globex_*"]

    @pytest.mark.parametrize("provider", [None, "SomeOtherIdP"])
    def test_a_user_not_federated_through_the_provider_writes_nothing(self, provider):
        self.mock_cognito.admin_get_user.return_value = _admin_get_user_response(
            provider_name=provider
        )
        self.mod.handler(self._event('["tenant.acme"]'), None)
        assert self._scope() == ["globex_*"]

    def test_an_admin_is_not_scoped(self):
        self.mod.handler(self._event('["IdP-Admins", "tenant.acme"]'), None)
        assert self._scope() == ["globex_*"]

    def test_a_stored_admin_whose_claim_maps_to_a_tenant_role_is_named(self, caplog):
        """Nothing resyncs a stored persona, so a row still saying Admin is never
        scoped and the user is denied. The warning names that and the remedy."""
        self.users.update_item(
            Key=USER_ROW_KEY,
            UpdateExpression="SET persona = :a REMOVE allowedConfigVersions",
            ExpressionAttributeValues={":a": "Admin"},
        )
        with caplog.at_level(logging.WARNING):
            self.mod.handler(self._event('["IdP-Viewers", "tenant.acme"]'), None)
        assert self._scope() is None
        (warning,) = [
            r.getMessage()
            for r in caplog.records
            if r.levelno >= logging.WARNING and "stored as Admin" in r.getMessage()
        ]
        assert "Delete the user in User Management" in warning

    def test_a_stored_admin_whose_claim_maps_to_no_role_is_not_named(self, caplog):
        """With no mapped role the handler changes no groups, so the warning's
        description and remedy would both be wrong; it is not emitted."""
        self.users.update_item(
            Key=USER_ROW_KEY,
            UpdateExpression="SET persona = :a",
            ExpressionAttributeValues={":a": "Admin"},
        )
        with caplog.at_level(logging.WARNING):
            self.mod.handler(self._event('["tenant.acme"]'), None)
        assert not [r for r in caplog.records if "stored as Admin" in r.getMessage()]

    def test_a_promotion_to_admin_removes_the_scope_the_claim_granted(self):
        self.mod.handler(self._event('["IdP-Viewers", "tenant.acme"]'), None)
        assert self._scope() == ["acme-*"]
        self.mod.handler(self._event('["IdP-Admins"]'), None)
        row = self.users.get_item(Key=USER_ROW_KEY)["Item"]
        assert "allowedConfigVersions" not in row
        assert "scopeTenant" not in row and "scopeSource" not in row
        pointer = self.users.get_item(Key={"PK": "SUB#sub-1", "SK": "SUB#sub-1"})
        assert "Item" not in pointer

    def test_a_new_user_gets_a_row_with_the_mapped_persona(self):
        self.users.delete_item(Key=USER_ROW_KEY)
        self.mod.handler(self._event('["IdP-Authors", "tenant.globex"]'), None)
        (row,) = [i for i in self.users.scan()["Items"] if i["PK"].startswith("USER#")]
        assert row["persona"] == "Author"
        assert row["source"] == "cognito"
        assert row["allowedConfigVersions"] == ["globex_*"]

    def test_a_claim_with_no_role_creates_no_row(self):
        self.users.delete_item(Key=USER_ROW_KEY)
        self.mod.handler(self._event('["tenant.globex"]'), None)
        assert [
            i for i in self.users.scan()["Items"] if i["PK"].startswith("USER#")
        ] == []

    def test_a_claim_with_no_role_still_rewrites_an_existing_row(self):
        self.mod.handler(self._event('["tenant.acme"]'), None)
        assert self._scope() == ["acme-*"]

    def test_an_admin_signs_in_with_the_tenant_index_unreadable(self, monkeypatch):
        """An Admin is never granted a tenant, so the declarations are not read and
        their failure cannot lock out the role that would fix it."""

        def broken():
            raise RuntimeError("throttled")

        monkeypatch.setattr(self.mod, "load_tenants", broken)
        self.mod.handler(self._event('["IdP-Admins", "tenant.acme"]'), None)
        assert self._scope() == ["globex_*"]

    def test_an_unreadable_tenant_index_fails_the_sign_in(self, monkeypatch):
        def broken():
            raise RuntimeError("throttled")

        monkeypatch.setattr(self.mod, "load_tenants", broken)
        with pytest.raises(RuntimeError, match="throttled"):
            self.mod.handler(self._event('["tenant.acme"]'), None)
        assert self._scope() == ["globex_*"]

    def test_a_failed_write_fails_the_sign_in(self, monkeypatch):
        import idp_common.user_scope as us

        def broken(*args, **kwargs):
            raise RuntimeError("write refused")

        monkeypatch.setattr(us, "apply_tenant_grant", broken)
        with pytest.raises(RuntimeError, match="write refused"):
            self.mod.handler(self._event('["tenant.acme"]'), None)

    @pytest.mark.parametrize("source", ["Manual", "Api", ""])
    def test_other_sources_write_no_scope(self, monkeypatch, source):
        monkeypatch.setenv("TENANT_GRANT_SOURCE", source)
        self.mod.handler(self._event('["IdP-Viewers", "tenant.acme"]'), None)
        assert self._scope() == ["globex_*"]


@pytest.mark.unit
class TestClaimGrantIsBoundToTheAccount:
    """Two live Cognito accounts with one address, each signing in fresh through
    the trigger with a different tenant claim. Each must keep its own tenant, as
    the scope readers compute it."""

    EMAIL = "shared@example.com"

    @pytest.fixture(autouse=True)
    def _load(self, monkeypatch):
        from moto import mock_aws

        for key, value in GRANT_ENV.items():
            monkeypatch.setenv(key, value)
        with mock_aws():
            self.users = _grant_tables()
            self.users.delete_item(Key=USER_ROW_KEY)
            self.mod = load_standalone_copy(GRANT_ENV)
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(self.mod, "cognito", self.mock_cognito)
            yield

    def _sign_in(self, sub, claim):
        event = _make_event(
            username=f"{IDP_NAME}_{sub}",
            idp_groups=claim,
            extra_attrs={"email": self.EMAIL, "sub": sub},
        )
        self.mod.handler(event, None)

    def _resolve(self, sub):
        import boto3

        from idp_common.config_scope import resolve_allowed_config_versions

        return resolve_allowed_config_versions(
            self.EMAIL,
            users_table_name=USERS_TABLE,
            dynamodb=boto3.resource("dynamodb"),
            caller_sub=sub,
        )

    @pytest.mark.parametrize("first_signs_in_first", [True, False])
    def test_each_account_keeps_its_own_tenant(self, first_signs_in_first):
        first = ("sub-first", '["IdP-Viewers", "tenant.acme"]')
        second = ("sub-second", '["IdP-Viewers", "tenant.globex"]')
        order = (first, second) if first_signs_in_first else (second, first)
        for sub, claim in order:
            self._sign_in(sub, claim)
        assert self._resolve("sub-first") == ["acme-*"]
        assert self._resolve("sub-second") == ["globex_*"]


@pytest.mark.unit
class TestTenantSelectionRecordsTheEligibleTenants:
    """With TenantSelection=UserSelect, a user granted two or more tenants is still
    granted none at sign-in, and the tenants are recorded for them to choose from.

    The list is what bounds a later selection, and the sign-in is the only place it
    is written, so these tests read the row the way the selection does.
    """

    SELECT_ENV = dict(GRANT_ENV, TENANT_SELECTION="UserSelect")

    @pytest.fixture(autouse=True)
    def _load(self, monkeypatch):
        from moto import mock_aws

        for key, value in self.SELECT_ENV.items():
            monkeypatch.setenv(key, value)
        with mock_aws():
            self.users = _grant_tables()
            self.mod = load_standalone_copy(self.SELECT_ENV)
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(self.mod, "cognito", self.mock_cognito)
            yield

    def _sign_in(self, claim, **kwargs):
        return self.mod.handler(
            _make_event(
                idp_groups=claim,
                extra_attrs={"email": "testuser@example.com", "sub": "sub-1"},
                **kwargs,
            ),
            None,
        )

    def _row(self):
        return self.users.get_item(Key=USER_ROW_KEY)["Item"]

    def test_two_tenants_are_recorded_and_none_is_active(self, caplog):
        with caplog.at_level(logging.WARNING):
            result = self._sign_in('["IdP-Viewers", "tenant.acme", "tenant.globex"]')
        row = self._row()
        assert row["allowedConfigVersions"] == ["!no-tenant-granted"]
        assert row["eligibleTenants"] == ["acme", "globex"]
        # The role half of the claim is unaffected.
        assert _override_groups(result) == ["Viewer"]
        # Choosing is expected here, so it is not the warning it is when selection
        # is off.
        assert "granted tenants acme, globex" not in caplog.text

    def test_a_fresh_sign_in_resets_a_previous_choice(self):
        self.users.update_item(
            Key=USER_ROW_KEY,
            UpdateExpression="SET allowedConfigVersions = :a, scopeTenant = :t",
            ExpressionAttributeValues={":a": ["acme-*"], ":t": "acme"},
        )
        self._sign_in('["IdP-Viewers", "tenant.acme", "tenant.globex"]')
        assert self._row()["allowedConfigVersions"] == ["!no-tenant-granted"]

    def test_one_tenant_is_granted_and_nothing_is_recorded(self):
        self._sign_in('["IdP-Viewers", "tenant.acme"]')
        row = self._row()
        assert row["allowedConfigVersions"] == ["acme-*"]
        assert "eligibleTenants" not in row

    def test_dropping_to_one_tenant_removes_the_list(self):
        self._sign_in('["IdP-Viewers", "tenant.acme", "tenant.globex"]')
        assert self._row()["eligibleTenants"] == ["acme", "globex"]
        self._sign_in('["IdP-Viewers", "tenant.globex"]')
        row = self._row()
        assert "eligibleTenants" not in row
        assert row["allowedConfigVersions"] == ["globex_*"]

    def test_losing_every_tenant_removes_the_list(self):
        self._sign_in('["IdP-Viewers", "tenant.acme", "tenant.globex"]')
        self._sign_in('["IdP-Viewers"]')
        row = self._row()
        assert "eligibleTenants" not in row
        assert row["allowedConfigVersions"] == ["!no-tenant-granted"]

    def test_a_refresh_writes_nothing(self):
        self._sign_in(
            '["IdP-Viewers", "tenant.acme", "tenant.globex"]',
            trigger_source="TokenGeneration_RefreshTokens",
        )
        row = self._row()
        assert "eligibleTenants" not in row
        assert row["allowedConfigVersions"] == ["globex_*"]

    def test_an_admin_is_offered_no_choice(self):
        self._sign_in('["IdP-Admins", "tenant.acme", "tenant.globex"]')
        assert "eligibleTenants" not in self._row()


@pytest.mark.unit
class TestSelectionOffRecordsNothing:
    """Without TenantSelection=UserSelect the sign-in is exactly as before."""

    @pytest.fixture(autouse=True)
    def _load(self, monkeypatch):
        from moto import mock_aws

        for key, value in GRANT_ENV.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("TENANT_SELECTION", raising=False)
        with mock_aws():
            self.users = _grant_tables()
            self.mod = load_standalone_copy(GRANT_ENV)
            self.mock_cognito = MagicMock()
            self.mock_cognito.admin_get_user.return_value = _admin_get_user_response()
            self.mock_cognito.admin_list_groups_for_user.return_value = {"Groups": []}
            monkeypatch.setattr(self.mod, "cognito", self.mock_cognito)
            yield

    def test_two_tenants_grant_none_and_record_no_list(self):
        self.mod.handler(
            _make_event(
                idp_groups='["IdP-Viewers", "tenant.acme", "tenant.globex"]',
                extra_attrs={"email": "testuser@example.com", "sub": "sub-1"},
            ),
            None,
        )
        row = self.users.get_item(Key=USER_ROW_KEY)["Item"]
        assert row["allowedConfigVersions"] == ["!no-tenant-granted"]
        assert "eligibleTenants" not in row
