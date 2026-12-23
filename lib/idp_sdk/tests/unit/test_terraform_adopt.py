# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Adopting an upgraded deployment's awscc resources as hashicorp/aws ones.

Pinned here: which state instances an upgrade adopts and at which addresses
(the instance key of a counted module carried over, and a resource's own key taken from
the new module's `instanceKind`; `MANIFEST` below has no `instanceKind`, so the
tests on it pin the fallback for a manifest without it), how import ids
are filled from the old resource's state, that the adoption file survives an
interrupted deploy and merges with a later one, and that the plan guard refuses
a plan that skips an import or replaces an adopted resource.
"""

from __future__ import annotations

import json

import pytest

from idp_sdk._core import terraform_adopt as adopt
from idp_sdk.exceptions import IDPConfigurationError

pytestmark = pytest.mark.unit

MANIFEST = {
    "adoptions": [
        {
            "logicalId": "Queue",
            "cfnType": "AWS::SQS::Queue",
            "from": "awscc_sqs_queue.queue",
            "to": [{"address": "aws_sqs_queue.queue", "importId": "{queue_url}"}],
        },
        {
            "logicalId": "Method",
            "cfnType": "AWS::ApiGateway::Method",
            "from": "module.apistack.awscc_apigateway_method.get",
            "to": [
                {
                    "address": "module.apistack.aws_api_gateway_method.get",
                    "importId": "{rest_api_id}/{resource_id}/{http_method}",
                },
                {
                    "address": "module.apistack.aws_api_gateway_method_response.get_200",
                    "importId": "{rest_api_id}/{resource_id}/{http_method}/200",
                },
            ],
        },
        {
            "logicalId": "Version",
            "cfnType": "AWS::Lambda::Version",
            "from": "awscc_lambda_version.version",
            "to": [],
        },
    ]
}

QUEUE_URL = "https://sqs.us-west-2.amazonaws.com/123456789012/idp-Queue-abc"


def _state(*resources):
    return {"version": 4, "resources": list(resources)}


def _res(module, rtype, name, *instances):
    out = {"mode": "managed", "type": rtype, "name": name, "instances": list(instances)}
    if module:
        out["module"] = module
    return out


def test_adopts_each_instance_at_its_new_address_with_its_import_id():
    state = _state(
        _res(
            "module.idp",
            "awscc_sqs_queue",
            "queue",
            {"attributes": {"id": QUEUE_URL, "queue_url": QUEUE_URL}},
        ),
        _res(
            "module.idp.module.apistack[0]",
            "awscc_apigateway_method",
            "get",
            {
                "attributes": {
                    "rest_api_id": "a1",
                    "resource_id": "r1",
                    "http_method": "GET",
                }
            },
        ),
        _res("module.idp", "aws_s3_bucket", "kept", {"attributes": {"id": "b"}}),
    )
    got = adopt.plan_adoptions(state, MANIFEST)
    assert [(a.old, [(i.to, i.id) for i in a.imports]) for a in got] == [
        (
            "module.idp.awscc_sqs_queue.queue",
            [("module.idp.aws_sqs_queue.queue", QUEUE_URL)],
        ),
        (
            "module.idp.module.apistack[0].awscc_apigateway_method.get",
            [
                (
                    "module.idp.module.apistack[0].aws_api_gateway_method.get",
                    "a1/r1/GET",
                ),
                (
                    "module.idp.module.apistack[0].aws_api_gateway_method_response.get_200",
                    "a1/r1/GET/200",
                ),
            ],
        ),
    ]


def test_a_counted_resource_keeps_its_instance_key():
    state = _state(
        _res(
            "module.idp",
            "awscc_sqs_queue",
            "queue",
            {"index_key": 0, "attributes": {"queue_url": QUEUE_URL}},
        )
    )
    (only,) = adopt.plan_adoptions(state, MANIFEST)
    assert only.old == "module.idp.awscc_sqs_queue.queue[0]"
    assert only.imports[0].to == "module.idp.aws_sqs_queue.queue[0]"


def _keyed_manifest(kind):
    return {
        "adoptions": [
            {
                "logicalId": "Key",
                "cfnType": "AWS::KMS::Key",
                "from": "awscc_kms_key.key",
                "to": [
                    {
                        "address": "aws_kms_key.key",
                        "importId": "{key_id}",
                        "instanceKind": kind,
                    }
                ],
            }
        ]
    }


def _key_state(*instance_keys):
    return _state(
        _res(
            "module.idp",
            "awscc_kms_key",
            "key",
            *(
                {
                    **({} if k is None else {"index_key": k}),
                    "attributes": {"key_id": "k1"},
                }
                for k in instance_keys
            ),
        )
    )


@pytest.mark.parametrize(
    "kind, old_key, new_suffix",
    [
        # The case found live: 0.6.15's awscc key had no count, 0.7.0's has.
        ("count", None, "[0]"),
        ("count", 0, "[0]"),
        # A resource that lost its count since the earlier release.
        ("single", 0, ""),
        ("single", None, ""),
        ("for_each", "a", '["a"]'),
    ],
)
def test_the_new_module_s_keying_decides_the_import_address(kind, old_key, new_suffix):
    (only,) = adopt.plan_adoptions(_key_state(old_key), _keyed_manifest(kind))
    assert only.imports[0].to == f"module.idp.aws_kms_key.key{new_suffix}"
    # The old address is the state's, keyed as the state keys it.
    assert only.old == "module.idp.awscc_kms_key.key" + adopt._key_suffix(old_key)


@pytest.mark.parametrize(
    "kind, old_key, needle",
    [
        ("count", 1, "only the instance \\[0\\]"),
        ("for_each", None, "no string key"),
        ("for_each", 0, "no string key"),
        ("ordered", None, "does not know"),
    ],
)
def test_an_instance_the_new_module_cannot_hold_is_refused(kind, old_key, needle):
    with pytest.raises(IDPConfigurationError, match=needle):
        adopt.plan_adoptions(_key_state(old_key), _keyed_manifest(kind))


#: As a live upgrade from 0.6.15 printed it, frame and wrapping kept.
VANISHED = (
    "\u2577\n"
    "\u2502 Error: Cannot import non-existent remote object\n"
    "\u2502 \n"
    "\u2502 While attempting to import an existing object to\n"
    '\u2502 "module.idp.aws_sns_topic_subscription.alerts_topic_admin_email_subscription[0]",\n'
    "\u2502 the provider detected that no object exists with the given id. Only\n"
    "\u2575\n"
    "\u2577\n"
    "\u2502 Error: Cannot import non-existent remote object\n"
    "\u2502 \n"
    "\u2502 While attempting to import an existing object to\n"
    '\u2502 "module.idp.module.documentkb[0].aws_scheduler_schedule.s[0]", the\n'
    "\u2502 provider detected that no object exists with the given id.\n"
    "\u2575\n"
)


def test_vanished_import_addresses_are_read_from_the_plan_output():
    assert adopt.missing_import_addresses(VANISHED) == [
        "module.idp.aws_sns_topic_subscription.alerts_topic_admin_email_subscription[0]",
        "module.idp.module.documentkb[0].aws_scheduler_schedule.s[0]",
    ]
    assert adopt.missing_import_addresses("Error: Cycle: a, b") == []


def test_only_a_stateful_or_retained_resource_counts_as_holding_data():
    manifest = {
        "statefulAddresses": ["aws_s3_bucket.input", "module.kb.aws_x.store"],
        "retainedAddresses": ["aws_kms_key.key"],
    }
    holds = [
        "module.idp.aws_s3_bucket.input",
        "module.idp.aws_kms_key.key[0]",
        "module.idp.module.kb[0].aws_x.store",
    ]
    for address in holds:
        assert adopt.keeps_data(address, manifest, "module.idp"), address
    assert not adopt.keeps_data(
        "module.idp.aws_sns_topic_subscription.sub[0]", manifest, "module.idp"
    )


def test_only_a_type_aws_deletes_on_its_own_counts_as_vanished():
    assert adopt.vanishes_on_its_own(
        "module.idp.aws_sns_topic_subscription.alerts_topic_admin_email_subscription[0]"
    )
    assert not adopt.vanishes_on_its_own("module.idp.aws_sqs_queue.queue")
    assert not adopt.vanishes_on_its_own(
        "module.idp.module.documentkb[0].aws_scheduler_schedule.s[0]"
    )


def test_a_vanished_import_is_dropped_from_the_adoption_file(tmp_path):
    imports = [
        adopt.Import(to="module.idp.aws_sqs_queue.queue", id=QUEUE_URL),
        adopt.Import(to="module.idp.aws_sns_topic_subscription.sub[0]", id="arn:s"),
    ]
    adopt.write_adoption_file(tmp_path, [adopt.Adoption(old="x", imports=imports)])
    adopt.drop_imports(tmp_path, ["module.idp.aws_sns_topic_subscription.sub[0]"])
    assert [i.to for i in adopt.read_adoption_file(tmp_path)] == [
        "module.idp.aws_sqs_queue.queue"
    ]


def test_a_counted_target_is_named_where_the_settings_can_leave_it_out():
    imports = [
        adopt.Import(to="module.idp.aws_kms_key.key[0]", id="k1"),
        adopt.Import(to="module.idp.aws_sqs_queue.queue", id=QUEUE_URL),
    ]
    message = adopt.absent_target_message(imports)
    assert "module.idp.aws_kms_key.key[0]" in message
    assert "aws_sqs_queue" not in message
    assert adopt.ADOPTION_TARGET_ABSENT_MARKER in message
    assert "state rm" in message


def test_a_resource_with_no_counterpart_is_forgotten_not_imported():
    state = _state(
        _res("module.idp", "awscc_lambda_version", "version", {"attributes": {}})
    )
    (only,) = adopt.plan_adoptions(state, MANIFEST)
    assert only.old == "module.idp.awscc_lambda_version.version"
    assert only.imports == []


def test_nothing_is_adopted_from_a_state_that_holds_no_awscc_resource():
    state = _state(
        _res("module.idp", "aws_sqs_queue", "queue", {"attributes": {"id": QUEUE_URL}})
    )
    assert adopt.plan_adoptions(state, MANIFEST) == []


def test_a_module_called_elsewhere_is_matched_by_its_own_address():
    state = _state(
        _res(
            "module.platform.module.docs",
            "awscc_sqs_queue",
            "queue",
            {"attributes": {"queue_url": QUEUE_URL}},
        )
    )
    assert adopt.plan_adoptions(state, MANIFEST) == []
    (only,) = adopt.plan_adoptions(state, MANIFEST, "module.platform.module.docs")
    assert only.imports[0].to == "module.platform.module.docs.aws_sqs_queue.queue"


def test_an_import_id_needing_an_attribute_the_state_lacks_is_refused():
    state = _state(
        _res("module.idp", "awscc_sqs_queue", "queue", {"attributes": {"id": "x"}})
    )
    with pytest.raises(IDPConfigurationError, match="queue_url"):
        adopt.plan_adoptions(state, MANIFEST)


def test_nested_attributes_and_numbers_fill_a_template():
    assert adopt.fill_import_id("{a.b}:{n}", {"a": {"b": "x"}, "n": 7}, "w") == "x:7"


def test_the_adoption_file_round_trips_and_keeps_an_unfinished_deploys_imports(
    tmp_path,
):
    first = [
        adopt.Adoption(
            old="module.idp.awscc_sqs_queue.a",
            imports=[adopt.Import(to="module.idp.aws_sqs_queue.a", id='u"1')],
        )
    ]
    adopt.write_adoption_file(tmp_path, first)
    second = [
        adopt.Adoption(
            old="module.idp.awscc_sqs_queue.b",
            imports=[adopt.Import(to="module.idp.aws_sqs_queue.b", id="u2")],
        )
    ]
    adopt.write_adoption_file(tmp_path, second)
    assert {(i.to, i.id) for i in adopt.read_adoption_file(tmp_path)} == {
        ("module.idp.aws_sqs_queue.a", 'u"1'),
        ("module.idp.aws_sqs_queue.b", "u2"),
    }
    adopt.remove_adoption_file(tmp_path)
    assert not (tmp_path / adopt.ADOPTION_FILE).exists()


def test_a_foreign_file_of_that_name_is_refused(tmp_path):
    (tmp_path / adopt.ADOPTION_FILE).write_text("# mine\n")
    with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
        adopt.read_adoption_file(tmp_path)


def _change(address, actions, importing=True):
    body = {"actions": actions}
    if importing:
        body["importing"] = {"id": "x"}
    return {"address": address, "change": body}


IMPORTS = [adopt.Import(to="module.idp.aws_sqs_queue.a", id="u1")]


def test_a_plan_that_imports_with_an_in_place_update_is_accepted():
    plan = {"resource_changes": [_change("module.idp.aws_sqs_queue.a", ["update"])]}
    assert adopt.adoption_findings(plan, IMPORTS) == []


@pytest.mark.parametrize(
    "plan,needle",
    [
        ({"resource_changes": []}, "does not import it"),
        (
            {
                "resource_changes": [
                    _change("module.idp.aws_sqs_queue.a", ["create"], importing=False)
                ]
            },
            "not as an import",
        ),
        (
            {
                "resource_changes": [
                    _change("module.idp.aws_sqs_queue.a", ["delete", "create"])
                ]
            },
            "must not recreate it",
        ),
    ],
)
def test_a_plan_that_does_not_adopt_exactly_is_refused(plan, needle):
    findings = adopt.adoption_findings(plan, IMPORTS)
    assert any(needle in f for f in findings), findings


def test_an_empty_state_needs_no_adoption():
    assert adopt.raw_state("") is None
    assert adopt.raw_state(json.dumps({"version": 4})) == {"version": 4}


def test_awscc_resources_left_after_the_adoption_are_listed():
    state = _state(
        _res("module.idp", "awscc_sqs_queue", "queue", {"attributes": {}}),
        _res(
            "module.idp.module.api[0]",
            "awscc_apigateway_deployment",
            "deployment68deae9794",
            {"attributes": {}},
        ),
        _res("module.idp", "aws_sqs_queue", "other", {"attributes": {}}),
    )
    assert adopt.leftover_awscc_addresses(
        state, ["module.idp.awscc_sqs_queue.queue"]
    ) == ["module.idp.module.api[0].awscc_apigateway_deployment.deployment68deae9794"]


def test_the_leftover_provider_file_is_written_and_removed(tmp_path):
    adopt.write_leftover_provider(tmp_path, 'provider "awscc" {\n  region = "x"\n}\n')
    text = (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).read_text()
    assert 'provider "awscc"' in text and adopt.LEFTOVER_MARKER in text
    adopt.write_leftover_provider(tmp_path, None)
    assert not (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).exists()


def test_a_foreign_leftover_file_is_refused(tmp_path):
    (tmp_path / adopt.LEFTOVER_PROVIDER_FILE).write_text("# mine\n")
    with pytest.raises(IDPConfigurationError, match="not written by idp-cli"):
        adopt.write_leftover_provider(tmp_path, 'provider "awscc" {}\n')


SAM_MANIFEST = {
    "adoptions": [
        {
            "logicalId": "ApiGatewayDeploymentaaaaaaaaaa",
            "cfnType": "AWS::ApiGateway::Deployment",
            "from": "awscc_apigateway_deployment.api_gateway_deploymentaaaaaaaaaa",
            "to": [
                {
                    "address": "aws_api_gateway_deployment.api_gateway_deploymentaaaaaaaaaa",
                    "importId": "{rest_api_id}/{deployment_id}",
                },
                {
                    "address": "aws_api_gateway_stage.api_gateway_deployment_stage_stage",
                    "importId": "{rest_api_id}/Stage",
                },
            ],
        },
        {
            "logicalId": "ApiGatewayDeploymentaaaaaaaaaa",
            "cfnType": "AWS::ApiGateway::Deployment",
            "fallbackFor": "awscc_apigateway_deployment.api_gateway_deploymentaaaaaaaaaa",
            "fromPattern": r"awscc_apigateway_deployment\.api_gateway_deployment[0-9a-f]{10}",
            "to": [
                {
                    "address": "aws_api_gateway_stage.api_gateway_deployment_stage_stage",
                    "importId": "{rest_api_id}/Stage",
                }
            ],
        },
    ]
}


def _deployment(name, module="module.idp"):
    return _res(
        module,
        "awscc_apigateway_deployment",
        name,
        {"index_key": 0, "attributes": {"rest_api_id": "a1", "deployment_id": "d1"}},
    )


def test_a_deployment_under_its_own_hash_is_adopted_with_its_stage():
    state = _state(_deployment("api_gateway_deploymentaaaaaaaaaa"))
    (only,) = adopt.plan_adoptions(state, SAM_MANIFEST)
    assert [i.id for i in only.imports] == ["a1/d1", "a1/Stage"]


def test_a_deployment_under_an_earlier_hash_gives_up_only_its_stage():
    state = _state(_deployment("api_gateway_deploymentbbbbbbbbbb"))
    (only,) = adopt.plan_adoptions(state, SAM_MANIFEST)
    assert only.old == (
        "module.idp.awscc_apigateway_deployment.api_gateway_deploymentbbbbbbbbbb[0]"
    )
    assert [(i.to, i.id) for i in only.imports] == [
        (
            "module.idp.aws_api_gateway_stage.api_gateway_deployment_stage_stage[0]",
            "a1/Stage",
        )
    ]


def test_two_earlier_deployments_matching_the_fallback_are_refused():
    state = _state(
        _deployment("api_gateway_deploymentbbbbbbbbbb"),
        _deployment("api_gateway_deploymentcccccccccc"),
    )
    with pytest.raises(IDPConfigurationError, match="only one can be adopted"):
        adopt.plan_adoptions(state, SAM_MANIFEST)


def test_the_fallback_does_not_reach_into_another_module():
    state = _state(
        _deployment("api_gateway_deploymentbbbbbbbbbb", "module.idp.module.other")
    )
    assert adopt.plan_adoptions(state, SAM_MANIFEST) == []


def test_only_api_gateway_deployments_are_forgotten():
    leftovers = [
        "module.idp.awscc_apigateway_deployment.d0123456789[0]",
        "module.idp.awscc_cloudwatch_alarm.a",
    ]
    assert adopt.forgettable_leftovers(leftovers) == leftovers[:1]


class TestAdoptAwsccOperation:
    """``IDPClient().terraform.adopt_awscc``: the same adoption for a root
    configuration the user wrote, run against the real runner with
    ``subprocess.run`` faked."""

    def _run(self, monkeypatch, tmp_path, state, apply):
        import subprocess

        from idp_sdk import IDPClient
        from idp_sdk._core import terraform_deploy as tf

        manifest = tmp_path / "idp-terraform.json"
        manifest.write_text(json.dumps(MANIFEST))
        root = tmp_path / "root"
        root.mkdir()
        cmds = []

        def run(cmd, **kwargs):
            cmds.append(cmd[1:])
            out = json.dumps(state) if cmd[1:] == ["state", "pull"] else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")

        monkeypatch.setattr(tf.shutil, "which", lambda b: f"/usr/bin/{b}")
        monkeypatch.setattr(tf.subprocess, "run", run)
        result = IDPClient(region="us-west-2").terraform.adopt_awscc(
            str(root), str(manifest), apply=apply
        )
        return result, cmds, root

    STATE = _state(
        _res(
            "module.idp",
            "awscc_sqs_queue",
            "queue",
            {"attributes": {"queue_url": QUEUE_URL}},
        ),
        _res(
            "module.idp",
            "awscc_apigateway_deployment",
            "old0123456789",
            {"attributes": {}},
        ),
        _res("module.idp", "awscc_cloudwatch_alarm", "removed", {"attributes": {}}),
    )

    def test_a_dry_run_removes_nothing_and_names_no_api_spelling(
        self, monkeypatch, tmp_path
    ):
        """The note reaches the CLI too, which prints its own --apply line, so it
        names neither apply=True nor --apply."""
        result, cmds, _ = self._run(monkeypatch, tmp_path, self.STATE, apply=False)
        assert not any(c[:2] == ["state", "rm"] for c in cmds)
        assert not result.applied and result.ok
        (note,) = [n for n in result.notes if "dry run" in n]
        assert "apply=True" not in note and "--apply" not in note
        assert "terraform state rm" in note

    def test_apply_removes_adopted_and_forgotten_and_lists_the_rest(
        self, monkeypatch, tmp_path
    ):
        result, cmds, root = self._run(monkeypatch, tmp_path, self.STATE, apply=True)
        assert [
            "state",
            "rm",
            "module.idp.awscc_sqs_queue.queue",
            "module.idp.awscc_apigateway_deployment.old0123456789",
        ] in cmds
        text = (root / adopt.ADOPTION_FILE).read_text()
        assert "to = module.idp.aws_sqs_queue.queue" in text
        assert result.applied and result.ok
        assert result.details["leftoversDestroyed"] == [
            "module.idp.awscc_cloudwatch_alarm.removed"
        ]
        assert any("keep an awscc provider" in n for n in result.notes)

    def test_a_dry_run_writes_the_imports_and_removes_nothing(
        self, monkeypatch, tmp_path
    ):
        result, cmds, root = self._run(monkeypatch, tmp_path, self.STATE, apply=False)
        assert not [c for c in cmds if c[:2] == ["state", "rm"]]
        assert (root / adopt.ADOPTION_FILE).exists()
        assert not result.applied
        # No import here has [0], so nothing is named as a setting-dependent one.
        assert not any(adopt.ADOPTION_TARGET_ABSENT_MARKER in n for n in result.notes)

    def test_an_import_a_setting_can_leave_out_is_named(self, monkeypatch, tmp_path):
        state = _state(
            _res(
                "module.idp",
                "awscc_sqs_queue",
                "queue",
                {"index_key": 0, "attributes": {"queue_url": QUEUE_URL}},
            )
        )
        result, _, _ = self._run(monkeypatch, tmp_path, state, apply=False)
        (note,) = [n for n in result.notes if adopt.ADOPTION_TARGET_ABSENT_MARKER in n]
        assert "module.idp.aws_sqs_queue.queue[0]" in note


URL = "module.idp.aws_lambda_function_url.chat_url"
FN = "module.idp.aws_lambda_function.chat"
URL_IMPORT = [adopt.Import(to=URL, id="idp-Chat-1")]


def _scoped(address, rtype, paths, function="idp-Chat-1", importing=True):
    change = _change(address, ["delete", "create"], importing=importing)
    change["type"] = rtype
    change["change"]["before"] = {"function_name": function}
    if paths is not None:
        change["change"]["replace_paths"] = paths
    return change


def _function_deleted(name="idp-Chat-1"):
    return {
        "address": FN,
        "type": "aws_lambda_function",
        "change": {"actions": ["create", "delete"], "before": {"function_name": name}},
    }


def test_a_function_scoped_resource_follows_its_replaced_function():
    """The upgrade to the image release replaces every function under a new name,
    so a function URL or asynchronous-invoke configuration adopted from awscc is
    replaced along with its function, and only because ``function_name`` changed."""
    plan = {
        "resource_changes": [
            _function_deleted(),
            _scoped(URL, "aws_lambda_function_url", [["function_name"]]),
        ]
    }
    assert adopt.adoption_findings(plan, URL_IMPORT) == []


def test_an_alias_follows_its_replaced_function():
    """The workflows stack's DMN engine alias is adopted from awscc and replaced
    with its function on the upgrade from 0.6.17, forced by ``function_name``."""
    alias = "module.idp.module.workflowsstack[0].aws_lambda_alias.dmn_alias"
    plan = {
        "resource_changes": [
            _function_deleted(),
            _scoped(alias, "aws_lambda_alias", [["function_name"]]),
        ]
    }
    assert (
        adopt.adoption_findings(plan, [adopt.Import(to=alias, id="idp-Chat-1/live")])
        == []
    )


@pytest.mark.parametrize(
    "rtype,paths,function,deleted",
    [
        (
            "aws_lambda_function_url",
            [["function_name"], ["qualifier"]],
            "idp-Chat-1",
            True,
        ),
        ("aws_lambda_function_url", [["authorization_type"]], "idp-Chat-1", True),
        ("aws_lambda_function_url", [], "idp-Chat-1", True),
        ("aws_lambda_function_url", None, "idp-Chat-1", True),
        ("aws_lambda_function_url", [["function_name"]], "idp-Chat-1", False),
        ("aws_lambda_function_url", [["function_name"]], "idp-Other-1", True),
        ("aws_cloudwatch_log_group", [["function_name"]], "idp-Chat-1", True),
    ],
    ids=[
        "another-path-too",
        "another-path",
        "no-paths",
        "paths-absent",
        "function-kept",
        "another-function-deleted",
        "not-function-scoped",
    ],
)
def test_any_other_replacement_of_an_adopted_resource_is_refused(
    rtype, paths, function, deleted
):
    changes = [_scoped(URL, rtype, paths, function)]
    if deleted:
        changes.append(_function_deleted())
    findings = adopt.adoption_findings({"resource_changes": changes}, URL_IMPORT)
    assert any("must not recreate it" in f for f in findings), findings


def _prior(**ids):
    return {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "address": "module.idp",
                        "resources": [
                            {"address": a, "values": {"id": i}} for a, i in ids.items()
                        ],
                    }
                ]
            }
        }
    }


QUEUE = "module.idp.aws_sqs_queue.a"


def test_an_import_an_earlier_failed_apply_made_is_not_asked_again():
    """The adoption file outlives an apply that failed after importing, so the next
    deploy plans those resources as already in state. The object in state under the
    import id is the adoption done."""
    plan = {
        "prior_state": _prior(**{QUEUE: "u1"}),
        "resource_changes": [_change(QUEUE, ["no-op"], importing=False)],
    }
    assert adopt.adoption_findings(plan, IMPORTS) == []


def test_another_object_at_the_address_is_not_the_adoption():
    plan = {
        "prior_state": _prior(**{QUEUE: "u-other"}),
        "resource_changes": [_change(QUEUE, ["no-op"], importing=False)],
    }
    findings = adopt.adoption_findings(plan, IMPORTS)
    assert any("not as the object the import names" in f for f in findings), findings


def test_a_resource_in_state_is_still_refused_a_replacement():
    plan = {
        "prior_state": _prior(**{QUEUE: "u1"}),
        "resource_changes": [_change(QUEUE, ["delete", "create"], importing=False)],
    }
    findings = adopt.adoption_findings(plan, IMPORTS)
    assert any("must not recreate it" in f for f in findings), findings
    assert not any("not as an import" in f for f in findings), findings


def test_a_resource_not_in_state_and_not_imported_is_still_refused():
    plan = {
        "prior_state": _prior(**{"module.idp.aws_sqs_queue.other": "u1"}),
        "resource_changes": [_change(QUEUE, ["create"], importing=False)],
    }
    findings = adopt.adoption_findings(plan, IMPORTS)
    assert any("not as an import" in f for f in findings), findings


def test_a_url_whose_function_is_only_updated_is_refused_its_replacement():
    updated = _function_deleted()
    updated["change"]["actions"] = ["update"]
    plan = {
        "resource_changes": [
            updated,
            _scoped(URL, "aws_lambda_function_url", [["function_name"]]),
        ]
    }
    findings = adopt.adoption_findings(plan, URL_IMPORT)
    assert any("must not recreate it" in f for f in findings), findings


@pytest.mark.parametrize(
    "state_id,import_id",
    [
        ("u1", "u1"),
        ("3abc", "us-west-2_POOL/3abc"),
        ("agm-rest1-res1-POST", "rest1/res1/POST"),
        ("aggr-rest1-DEFAULT_4XX", "rest1/DEFAULT_4XX"),
        ("fn-1:$LATEST", "fn-1:$LATEST"),
    ],
    ids=["equal", "user-pool-client", "api-method", "gateway-response", "qualified"],
)
def test_the_provider_s_id_shapes_are_the_object_the_import_names(state_id, import_id):
    """Shapes the provider stores for adopted types (measured on a 0.6.18
    deployment's adoption, where every import matched and plain equality missed
    15)."""
    assert adopt.same_object(state_id, import_id)


@pytest.mark.parametrize(
    "state_id,import_id",
    [
        ("u-other", "u1"),
        ("3xyz", "us-west-2_POOL/3abc"),
        ("agm-rest1-res2-POST", "rest1/res1/POST"),
        (None, "u1"),
        ("", "u1"),
    ],
    ids=["other", "other-client", "other-resource", "no-id", "empty-id"],
)
def test_another_object_is_not_the_one_the_import_names(state_id, import_id):
    assert not adopt.same_object(state_id, import_id)
