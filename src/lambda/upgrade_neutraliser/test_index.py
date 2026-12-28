# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""UpgradeNeutraliserFunction: shim the previous release's functions, and undo it exactly.

The fakes in ``conftest.py`` validate every call against botocore's service model and
run the shim the neutraliser published, so the probe and a Delete sent to a shimmed
function go through the real shim code.
"""

from __future__ import annotations

import io
import json

import index
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from botocore.stub import Stubber

from conftest import OLD_EVENTS, PATTERN_ID, ROOT, ROOT_ID
from conftest import summary as summary_of
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing, upgrade_shim

pytestmark = pytest.mark.unit

ROLLBACK_CLEANUP = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"


def _event(world, request_type="Create", **extra):
    extra.setdefault("stack_id", ROOT_ID)
    return testing.event(
        request_type,
        world.properties(**extra.pop("props", {})),
        logical_id="UpgradeNeutraliser",
        resource_type="Custom::IdpUpgradeNeutraliser",
        **extra,
    )


def _shim_layer(world, name):
    return [a for a in world.lam.layers_of(name) if "-idp-upgrade-shim:" in a]


def _calls(world, operation):
    return [p for op, p in world.lam.calls if op == operation]


# --- the forward run ----------------------------------------------------------------


def test_create_shims_exactly_the_old_target_functions(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(index.handler, _event(world))
    assert response.status == cr.SUCCESS, response.reason
    shimmed = sorted(n for n, c in world.lam.functions.items() if index.is_shimmed(c))
    assert shimmed == sorted(world.old)
    for name in world.old:
        before = world.before[name]
        after = world.lam.functions[name]
        assert after["Handler"] == "idp_upgrade_shim." + upgrade_shim.encode(
            before["Handler"]
        )
        # The original layers keep their order, and the shim comes last.
        assert world.lam.layers_of(name)[:-1] == [
            layer["Arn"] for layer in before["Layers"]
        ]
        assert world.lam.layers_of(
            name
        )[
            -1
        ].startswith(
            f"arn:aws:lambda:us-east-1:123456789012:layer:{ROOT}-idp-upgrade-shim:"  # arn-partition-ok: a test fixture
        )
        assert after["CodeSha256"] == before["CodeSha256"]
    # Nothing else changed: the images, the bootstrap, a runtime function and the
    # other stack's functions with a target's logical id.
    for name, before in world.before.items():
        if name not in world.old:
            assert world.lam.functions[name] == before, name
    # One layer version, published and deleted; every target probed once.
    assert len(_calls(world, "PublishLayerVersion")) == 1
    assert world.lam.layers[f"{ROOT}-idp-upgrade-shim"] == {}
    assert sorted(p["FunctionName"] for p in _calls(world, "Invoke")) == sorted(
        world.old
    )
    assert "shimmed 3" in response.reason
    assert OLD_EVENTS == [], "the probe must not reach the old handler"


def test_the_layer_carries_the_shim_and_the_pass_list(world, monkeypatch):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    import zipfile

    archive = zipfile.ZipFile(io.BytesIO(world.lam.published[1]))
    assert sorted(archive.namelist()) == [
        "python/idp_upgrade_shim.py",
        "python/idp_upgrade_shim_pass.json",
    ]
    assert json.loads(archive.read("python/idp_upgrade_shim_pass.json")) == [
        "CodeBuildRun"
    ]
    with open(upgrade_shim.__file__, "rb") as handle:
        assert archive.read("python/idp_upgrade_shim.py") == handle.read()


def test_a_shimmed_old_function_answers_the_cleanup_delete_without_acting(
    world, monkeypatch
):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    sent = []
    monkeypatch.setattr(
        upgrade_shim.urllib.request,
        "urlopen",
        lambda req, timeout: sent.append(req) or io.BytesIO(),
    )
    name = f"{ROOT}-UpdateConfigurationFunction-OLD"
    delete = testing.event(
        "Delete", logical_id="UpdateSchemaConfig", physical_id="Schema"
    )
    module = world.lam._shim_module(1)
    monkeypatch.setattr(
        module.urllib.request,
        "urlopen",
        lambda req, timeout: sent.append(req) or io.BytesIO(),
    )
    getattr(module, world.lam.handler_of(name).split(".", 1)[1])(delete, None)
    assert OLD_EVENTS == []
    assert json.loads(sent[0].data)["Status"] == "SUCCESS"
    # A Delete on the pass-through list reaches the old handler.
    passed = testing.event("Delete", logical_id="CodeBuildRun")
    getattr(module, world.lam.handler_of(name).split(".", 1)[1])(passed, None)
    assert OLD_EVENTS == [passed]
    # So does everything that is not a CloudFormation Delete.
    traffic = {"Records": []}
    getattr(module, world.lam.handler_of(name).split(".", 1)[1])(traffic, None)
    assert OLD_EVENTS[-1] == traffic


def test_a_rerun_is_a_no_op(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    harness.invoke(index.handler, _event(world))
    after_first = json.loads(json.dumps(world.lam.functions))
    world.lam.calls.clear()
    response = harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=world.properties()),
    )
    assert response.status == cr.SUCCESS
    assert world.lam.functions == after_first
    assert _calls(world, "PublishLayerVersion") == []
    assert _calls(world, "UpdateFunctionConfiguration") == []
    assert "3 already shimmed" in response.reason


def test_a_new_stack_has_nothing_to_do(world, monkeypatch):
    for name in world.old:
        world.lam.functions.pop(name)
    response = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert _calls(world, "PublishLayerVersion") == []
    assert _calls(world, "UpdateFunctionConfiguration") == []


def test_legacy_buckets_are_emptied(world, monkeypatch):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert world.s3.buckets["idpstack-engineartifactbucket-abc"] == []


def test_a_legacy_bucket_already_gone_is_not_an_error(world, monkeypatch):
    world.s3.buckets.clear()
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS


def _deleted_groups(world):
    return [p["logGroupName"] for op, p in world.logs.calls if op == "DeleteLogGroup"]


def test_the_old_build_projects_codebuild_log_groups_are_deleted(world, monkeypatch):
    """Exactly the groups named by this tree's older build projects: another stack's
    group with the same shape stays, and so does the generated-name project's, which
    is reported for deleting by hand."""
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert sorted(_deleted_groups(world)) == [
        f"/aws/codebuild/{ROOT}-PATTERNSTACK-ABC-docker-build",
        f"/aws/codebuild/{ROOT}-webui-build",
    ]
    assert world.logs.groups == {
        "/aws/codebuild/GeneratedBuildProject-AbCdEf123456",
        f"/aws/codebuild/{ROOT}x-webui-build",
        "/aws/codebuild/unrelated-webui-build",
    }
    assert f"deleted /aws/codebuild/{ROOT}-" in response.reason
    assert (
        "delete by hand /aws/codebuild/GeneratedBuildProject-AbCdEf123456"
        in response.reason
    )


GENERATED_GROUP = "/aws/codebuild/GeneratedBuildProject-AbCdEf123456"


def test_a_group_to_delete_by_hand_that_does_not_exist_is_not_reported(
    world, monkeypatch
):
    """A stack built from a development commit can carry a generated-name project that
    never wrote to CodeBuild's own group, so the group is not there and must not be
    named for an operator to look for (#2796)."""
    world.logs.groups.discard(GENERATED_GROUP)
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert "GeneratedBuildProject" not in response.reason
    checked = [p for op, p in world.logs.calls if op == "DescribeLogGroups"]
    assert checked == [{"logGroupNamePrefix": GENERATED_GROUP}]


def test_only_an_exact_name_counts_as_the_group_existing(world):
    """The prefix query also returns longer names that start with the group's."""
    world.logs.groups.discard(GENERATED_GROUP)
    world.logs.groups.add(GENERATED_GROUP + "-other")
    report = index.Report()
    index.report_left_group(world.logs, GENERATED_GROUP, report)
    assert report.log_groups_left == [] and report.log_groups_unverified == []


def test_an_absent_group_is_decided_only_after_every_page(world):
    """Three longer names, one a page: absent only once the last page is read."""
    world.logs.page_size = 1
    world.logs.groups.discard(GENERATED_GROUP)
    world.logs.groups |= {GENERATED_GROUP + s for s in ("-a", "-b", "-c")}
    assert index.log_group_exists(world.logs, GENERATED_GROUP) == (False, "")
    pages = [p for op, p in world.logs.calls if op == "DescribeLogGroups"]
    assert [p.get("nextToken") for p in pages] == [None, "1", "2"]
    world.logs.groups.add(GENERATED_GROUP)
    assert index.log_group_exists(world.logs, GENERATED_GROUP) == (True, "")


def test_a_reply_that_never_ends_is_bounded():
    class Endless:
        calls = 0

        def describe_log_groups(self, **kwargs):
            Endless.calls += 1
            return {"logGroups": [], "nextToken": "more"}

    exists, why = index.log_group_exists(Endless(), GENERATED_GROUP)
    assert exists is None and "pages" in why
    assert Endless.calls == index.DESCRIBE_LOG_GROUPS_MAX_PAGES


@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "op"
        ),
        EndpointConnectionError(endpoint_url="https://logs.example"),
    ],
    ids=["refused", "unreachable"],
)
def test_a_group_that_could_not_be_checked_is_reported_as_not_checked(
    world, monkeypatch, error
):
    """Not as a leftover that was seen, and without failing the upgrade."""
    world.logs.describe_error = error
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert f"delete by hand {GENERATED_GROUP}" not in response.reason
    assert (
        f"delete by hand if it exists (not checked) {GENERATED_GROUP}: "
        in response.reason
    )


def test_the_deadline_is_checked_before_every_page(world, monkeypatch):
    """A slow reply must not carry the check far past the deadline: the second
    page is not requested once the deadline has passed."""
    world.logs.page_size = 1
    world.logs.groups.discard(GENERATED_GROUP)
    world.logs.groups |= {GENERATED_GROUP + s for s in ("-a", "-b")}
    # Before the first page, then past the deadline from the second check on.
    readings = []

    def clock():
        readings.append(None)
        return 0.0 if len(readings) == 1 else 10.0

    monkeypatch.setattr(index.time, "monotonic", clock)
    exists, why = index.log_group_exists(world.logs, GENERATED_GROUP, until=5.0)
    assert (exists, why) == (None, "not reached in time")
    assert len([op for op, _ in world.logs.calls if op == "DescribeLogGroups"]) == 1


def test_a_group_to_check_after_the_deadline_is_reported_as_not_checked(world):
    report = index.Report()
    index.report_left_group(world.logs, GENERATED_GROUP, report, until=0.0)
    assert report.log_groups_unverified == [f"{GENERATED_GROUP}: not reached in time"]
    assert not [op for op, _ in world.logs.calls if op == "DescribeLogGroups"]


def test_a_build_project_the_properties_do_not_name_is_left_alone(world, monkeypatch):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler,
        _event(world, props={"LegacyBuildProjects": ["UICodeBuildProject"]}),
    )
    assert _deleted_groups(world) == [f"/aws/codebuild/{ROOT}-webui-build"]


def test_a_listed_project_named_outside_the_stacks_prefix_is_not_deleted(
    world, monkeypatch
):
    """The role names only the legacy projects' groups under this stack's name; a
    project the list names whose physical name does not start with the stack's is
    reported, never attempted."""
    world.cfn.stacks[ROOT_ID].append(
        summary_of("Renamed", "AWS::CodeBuild::Project", "elsewhere-webui-build")
    )
    world.logs.groups.add("/aws/codebuild/elsewhere-webui-build")
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler,
        _event(world, props={"LegacyBuildProjects": ["Renamed"]}),
    )
    assert response.status == cr.SUCCESS
    assert _deleted_groups(world) == []
    assert "/aws/codebuild/elsewhere-webui-build" in world.logs.groups
    assert "delete by hand /aws/codebuild/elsewhere-webui-build" in response.reason


def test_a_name_that_only_extends_the_stacks_name_is_not_deleted(world, monkeypatch):
    """The guard is the stack's name and a dash: <stack>x-... is another stack's."""
    world.cfn.stacks[ROOT_ID].append(
        summary_of("Sibling", "AWS::CodeBuild::Project", f"{ROOT}x-webui-build")
    )
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler,
        _event(world, props={"LegacyBuildProjects": ["Sibling"]}),
    )
    assert response.status == cr.SUCCESS
    assert _deleted_groups(world) == []
    assert f"/aws/codebuild/{ROOT}x-webui-build" in world.logs.groups


def test_the_logs_client_gives_up_inside_the_reserve():
    """An unreachable CloudWatch Logs endpoint must cost less than the reserve the
    neutraliser keeps for answering: at most 4 attempts of 5 s to connect and 15 s to
    read, about 80 s per call. The deadline is checked before each call."""
    index._CLIENTS.clear()
    request = cr.Request(
        testing.event(
            "Update",
            {"ServiceToken": "x"},
            logical_id="UpgradeNeutraliser",
            stack_id=ROOT_ID,
        ),
        None,
    )
    config = index._logs_client(request).meta.config
    index._CLIENTS.clear()
    assert config.connect_timeout <= 5
    assert config.read_timeout <= 15
    assert config.retries["total_max_attempts"] <= 4
    attempts = config.retries["total_max_attempts"]
    assert attempts * (config.connect_timeout + config.read_timeout) < (
        index.RESERVE_SECONDS
    )


def test_a_deadline_already_passed_deletes_nothing_and_says_so(world):
    tree = index.walk(world.cfn, ROOT_ID)
    report = index.Report()
    index.legacy_build_log_groups(
        world.logs, tree, ["UICodeBuildProject"], [], report, until=0.0
    )
    assert _deleted_groups(world) == []
    assert report.log_group_errors == [
        f"/aws/codebuild/{ROOT}-webui-build: not reached in time"
    ]


def test_a_group_that_never_existed_is_not_an_error(world, monkeypatch):
    """A project that always had a LogsConfig group, or never built, has none."""
    world.logs.groups.clear()
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert len(_deleted_groups(world)) == 2
    assert "could not delete" not in response.reason
    assert f"deleted /aws/codebuild/{ROOT}" not in response.reason


@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "op"
        ),
        EndpointConnectionError(endpoint_url="https://logs.example"),
    ],
    ids=["refused", "unreachable"],
)
def test_a_group_that_cannot_be_deleted_does_not_fail_the_upgrade(
    world, monkeypatch, error
):
    """Old build logs are not worth rolling an upgrade back for: the failure is in
    the reason and the log, every function stays shimmed, and the other group still
    goes."""
    world.logs.errors[f"/aws/codebuild/{ROOT}-webui-build"] = error
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert f"could not delete /aws/codebuild/{ROOT}-webui-build" in response.reason
    assert all(index.is_shimmed(world.lam.functions[n]) for n in world.old)
    assert f"/aws/codebuild/{ROOT}-PATTERNSTACK-ABC-docker-build" not in (
        world.logs.groups
    )


def test_a_rollback_deletes_no_log_group(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    harness.status = "UPDATE_ROLLBACK_IN_PROGRESS"
    harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=world.properties()),
    )
    harness.status = ROLLBACK_CLEANUP
    harness.invoke(index.handler, _event(world, "Delete", physical_id="p"))
    assert _deleted_groups(world) == []


def test_without_the_properties_no_logs_client_is_used(world, monkeypatch):
    """An extension stack's neutraliser carries neither list."""

    def no_client(request):
        raise AssertionError("the logs client was built")

    monkeypatch.setattr(index, "_logs_client", no_client)
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler,
        _event(world, props={"LegacyBuildProjects": [], "UnscopedBuildProjects": []}),
    )
    assert response.status == cr.SUCCESS


def test_the_walk_paginates_and_skips_a_deleted_nested_stack(world, monkeypatch):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    walked = [p["StackName"] for op, p in world.cfn.calls if op == "ListStackResources"]
    assert walked == [ROOT_ID, PATTERN_ID]


def test_update_conflicts_are_retried(world, monkeypatch):
    world.lam.conflict_once.add(world.old[0])
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert index.is_shimmed(world.lam.functions[world.old[0]])


# --- fail closed ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "setup, message",
    [
        (
            lambda w: w.lam.functions[w.old[0]].update(
                Layers=[{"Arn": f"l{i}"} for i in range(5)]
            ),
            "already has 5 layers",
        ),
        (lambda w: w.lam.signing.update({w.old[1]: "Enforce"}), "enforces signatures"),
        (
            lambda w: w.lam.functions[w.old[2]].update(Handler="m." + "x" * 120),
            "characters",
        ),
    ],
    ids=["five-layers", "code-signing-enforced", "handler-too-long"],
)
def test_a_target_that_cannot_be_shimmed_refuses_before_any_change(
    world, monkeypatch, setup, message
):
    setup(world)
    before = json.loads(json.dumps(world.lam.functions))
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.FAILED
    assert message in response.reason
    assert world.lam.functions == before
    assert _calls(world, "PublishLayerVersion") == []


def test_code_signing_that_only_warns_is_shimmed(world, monkeypatch):
    world.lam.signing[world.old[1]] = "Warn"
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert index.is_shimmed(world.lam.functions[world.old[1]])


def test_a_non_python_target_is_skipped_not_refused(world, monkeypatch):
    world.lam.functions[world.old[2]]["Runtime"] = "java21"
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(world)
    )
    assert response.status == cr.SUCCESS
    assert not index.is_shimmed(world.lam.functions[world.old[2]])
    assert index.is_shimmed(world.lam.functions[world.old[0]])


@pytest.mark.parametrize("failure", ["probe", "update"])
def test_a_failed_shim_fails_the_create_and_its_rollback_undoes_every_shim(
    world, monkeypatch, failure
):
    if failure == "probe":
        world.lam.probe_error.add(world.old[1])
    else:
        world.lam.fail_update[world.old[1]] = 1
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(index.handler, _event(world))
    assert response.status == cr.FAILED
    assert world.old[1] in response.reason
    # The Create said what it may have made: the id carries no "failed" record, so
    # the rollback Delete removes what it created.
    _base, companion = cr.split_physical_id(response.physical_id)
    assert not companion.get("failed")
    assert world.lam.layers[f"{ROOT}-idp-upgrade-shim"] == {}
    harness.status = ROLLBACK_CLEANUP
    undo = harness.invoke(
        index.handler, _event(world, "Delete", physical_id=response.physical_id)
    )
    assert undo.status == cr.SUCCESS
    # A failed update leaves LastUpdateStatus Failed, as Lambda does; what the shim
    # changes is the handler and the layers, and the code must never change.
    assert _shape(world.lam.functions) == _shape(world.before)


def _shape(functions):
    return {
        n: (
            c.get("Handler"),
            [layer["Arn"] for layer in c.get("Layers") or []],
            c.get("CodeSha256"),
        )
        for n, c in functions.items()
    }


# --- the undo -----------------------------------------------------------------------------


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
def test_delete_follows_the_contract(world, monkeypatch, row):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    assert created.status == cr.SUCCESS
    harness.status = status
    response = harness.invoke(
        index.handler,
        testing.event(
            "Delete",
            world.properties(),
            physical_id=created.physical_id,
            logical_id="UpgradeNeutraliser",
            stack_id=stack_id if kind is cr.DeleteKind.TERRAFORM else ROOT_ID,
        ),
    )
    assert response.status == cr.SUCCESS
    undoes = kind in (
        cr.DeleteKind.STACK_DELETE,
        cr.DeleteKind.CREATE_ROLLBACK,
        cr.DeleteKind.UPDATE_ROLLBACK,
    )
    if undoes:
        assert world.lam.functions == world.before, kind
    else:
        assert all(index.is_shimmed(world.lam.functions[n]) for n in world.old), kind


def test_the_rollback_restores_handler_layers_and_code_exactly(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    harness.status = ROLLBACK_CLEANUP
    world.lam.calls.clear()
    response = harness.invoke(
        index.handler, _event(world, "Delete", physical_id=created.physical_id)
    )
    assert response.status == cr.SUCCESS, response.reason
    assert "restored 3" in response.reason
    assert world.lam.functions == world.before
    restores = _calls(world, "UpdateFunctionConfiguration")
    assert sorted(p["FunctionName"] for p in restores) == sorted(world.old)
    # The undo sets the original handler and layer list and nothing else.
    for params in restores:
        assert set(params) == {"FunctionName", "Handler", "Layers"}


def test_an_update_during_a_rollback_undoes(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=world.properties()),
    )
    assert all(index.is_shimmed(world.lam.functions[n]) for n in world.old)
    harness.status = "UPDATE_ROLLBACK_IN_PROGRESS"
    response = harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=world.properties()),
    )
    assert response.status == cr.SUCCESS
    assert world.lam.functions == world.before


def test_the_undo_is_idempotent_and_deletes_leftover_layer_versions(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    world.lam.layers[f"{ROOT}-idp-upgrade-shim"][7] = b"leftover"
    harness.status = ROLLBACK_CLEANUP
    delete = _event(world, "Delete", physical_id=created.physical_id)
    harness.invoke(index.handler, delete)
    assert world.lam.layers[f"{ROOT}-idp-upgrade-shim"] == {}
    world.lam.calls.clear()
    again = harness.invoke(index.handler, delete)
    assert again.status == cr.SUCCESS
    assert _calls(world, "UpdateFunctionConfiguration") == []
    assert world.lam.functions == world.before


def test_an_undo_that_cannot_restore_says_so(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    world.lam.fail_update[world.old[0]] = index.UNDO_ATTEMPTS
    harness.status = ROLLBACK_CLEANUP
    response = harness.invoke(
        index.handler, _event(world, "Delete", physical_id=created.physical_id)
    )
    # A rollback must complete, so the contract answers SUCCESS, with the error.
    assert response.status == cr.SUCCESS
    assert "still carries the upgrade shim" in response.reason
    assert world.old[0] in response.reason
    # The others were restored.
    for name in world.old[1:]:
        assert world.lam.functions[name] == world.before[name]
    # And the operator is told, on the stack's alerts topic, with the remedy.
    assert len(world.sns.published) == 1
    message = world.sns.published[0]["Message"]
    assert world.old[0] in message and "idp-cli upgrade restore-shims" in message


def test_a_complete_undo_alerts_nobody(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    harness.status = ROLLBACK_CLEANUP
    harness.invoke(
        index.handler, _event(world, "Delete", physical_id=created.physical_id)
    )
    assert world.sns.published == []


def test_an_undo_retries_a_failed_restore(world, monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(index.handler, _event(world))
    world.lam.fail_update[world.old[0]] = index.UNDO_ATTEMPTS - 1
    harness.status = ROLLBACK_CLEANUP
    response = harness.invoke(
        index.handler, _event(world, "Delete", physical_id=created.physical_id)
    )
    assert "still carries" not in response.reason
    assert (
        world.lam.functions[world.old[0]]["Handler"]
        == world.before[world.old[0]]["Handler"]
    )


def test_terraform_does_nothing(world, monkeypatch):
    harness = testing.Harness(monkeypatch, None)
    event = _event(world, stack_id=testing.TERRAFORM_STACK_ID)
    response = harness.invoke(index.handler, event)
    assert response.status == cr.SUCCESS
    assert world.lam.calls == [] and world.cfn.calls == []


# --- the exact calls, with botocore's Stubber ---------------------------------------


def test_shim_one_makes_exactly_these_calls():
    import boto3

    lam = boto3.client(
        "lambda",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # nosec B106 - AWS's documented example key
    )
    layer = "arn:aws:lambda:us-east-1:123456789012:layer:s-idp-upgrade-shim:4"  # arn-partition-ok: a test fixture
    base = "arn:aws:lambda:us-east-1:123456789012:layer:base:3"  # arn-partition-ok: a test fixture
    config = {
        "FunctionName": "s-F-1",
        "Handler": "index.handler",
        "Layers": [{"Arn": base}],
        "CodeSha256": "abc",
        "CodeSize": 10,
    }
    with Stubber(lam) as stub:
        stub.add_response(
            "update_function_configuration",
            {"FunctionName": "s-F-1"},
            {
                "FunctionName": "s-F-1",
                "Handler": "idp_upgrade_shim.h_index_dhandler",
                "Layers": [base, layer],
            },
        )
        stub.add_response(
            "get_function_configuration",
            {
                "FunctionName": "s-F-1",
                "LastUpdateStatus": "Successful",
                "CodeSha256": "abc",
                "CodeSize": 10,
            },
            {"FunctionName": "s-F-1"},
        )
        stub.add_response(
            "invoke",
            {
                "StatusCode": 200,
                "Payload": io.BytesIO(
                    b'{"idpUpgradeShim": "ok", "original": "index.handler"}'
                ),
            },
            {
                "FunctionName": "s-F-1",
                "Payload": json.dumps({"idpUpgradeShimProbe": True}).encode(),
            },
        )
        record = index.shim_one(lam, index.Candidate("F", "s-F-1", config), layer)
        stub.assert_no_pending_responses()
    assert "error" not in record, record


def test_restore_one_makes_exactly_these_calls():
    import boto3

    lam = boto3.client(
        "lambda",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # nosec B106 - AWS's documented example key
    )
    base = "arn:aws:lambda:us-east-1:123456789012:layer:base:3"  # arn-partition-ok: a test fixture
    shim_layer = "arn:aws:lambda:us-east-1:123456789012:layer:s-idp-upgrade-shim:4"  # arn-partition-ok: a test fixture
    shimmed = {
        "FunctionName": "s-F-1",
        "Handler": "idp_upgrade_shim.h_sub_sold__mod_dlambda__handler",
        "Layers": [{"Arn": base, "CodeSize": 1}, {"Arn": shim_layer, "CodeSize": 1}],
        "CodeSha256": "abc",
        "CodeSize": 10,
    }
    with Stubber(lam) as stub:
        stub.add_response(
            "get_function_configuration", shimmed, {"FunctionName": "s-F-1"}
        )
        stub.add_response(
            "update_function_configuration",
            {"FunctionName": "s-F-1"},
            {
                "FunctionName": "s-F-1",
                "Handler": "sub/old_mod.lambda_handler",
                "Layers": [base],
            },
        )
        stub.add_response(
            "get_function_configuration",
            {
                "FunctionName": "s-F-1",
                "Handler": "sub/old_mod.lambda_handler",
                "LastUpdateStatus": "Successful",
                "CodeSha256": "abc",
                "CodeSize": 10,
            },
            {"FunctionName": "s-F-1"},
        )
        record = index.restore_one(lam, "s-F-1", ":layer:s-idp-upgrade-shim:")
        stub.assert_no_pending_responses()
    assert record["handler"] == "sub/old_mod.lambda_handler"
    assert record["layers"] == [base]


def test_a_restore_that_changed_the_code_is_an_error():
    class Lam:
        def __init__(self):
            self.n = 0

        def get_function_configuration(self, FunctionName):  # noqa: N803 - boto3's names
            self.n += 1
            if self.n == 1:
                return {
                    "Handler": "idp_upgrade_shim.h_index_dhandler",
                    "Layers": [],
                    "CodeSha256": "a",
                    "CodeSize": 1,
                }
            return {
                "Handler": "index.handler",
                "LastUpdateStatus": "Successful",
                "CodeSha256": "b",
                "CodeSize": 1,
            }

        def update_function_configuration(self, **_kw):
            return {}

    with pytest.raises(index.NeutraliserError, match="code changed"):
        index.restore_one(Lam(), "f", ":layer:x:")


def test_a_rollback_update_undoes_what_the_forward_properties_named(world, monkeypatch):
    """CloudFormation sends the previous properties back during a rollback; the undo
    covers the targets of both, so a target only the failed update named is restored."""
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    forward = world.properties()
    harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=forward),
    )
    assert all(index.is_shimmed(world.lam.functions[n]) for n in world.old)
    harness.status = "UPDATE_ROLLBACK_IN_PROGRESS"
    previous = world.properties(Targets=["UpdateConfigurationFunction"])
    event = testing.event(
        "Update",
        previous,
        physical_id="p",
        old_properties=forward,
        logical_id="UpgradeNeutraliser",
        stack_id=ROOT_ID,
    )
    response = harness.invoke(index.handler, event)
    assert response.status == cr.SUCCESS
    assert world.lam.functions == world.before


def test_a_create_whose_time_runs_short_fails_itself_so_the_rollback_undoes(
    world, monkeypatch
):
    """The contract's own deadline answer reads as "made nothing", so the neutraliser
    stops starting updates before it and fails the Create itself."""
    monkeypatch.setattr(
        index, "work_deadline", lambda _context: index.time.monotonic() - 1
    )
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(index.handler, _event(world))
    assert response.status == cr.FAILED
    assert "time ran short" in response.reason
    _base, companion = cr.split_physical_id(response.physical_id)
    assert not companion.get("failed")
    assert _calls(world, "UpdateFunctionConfiguration") == []


def test_the_work_deadline_keeps_the_reserve():
    class Context:
        def get_remaining_time_in_millis(self):
            return 900_000

    now = index.time.monotonic()
    deadline = index.work_deadline(Context())
    assert abs((deadline - now) - (900 - index.RESERVE_SECONDS)) < 1


def test_an_update_whose_status_cannot_be_read_does_nothing(world, monkeypatch):
    harness = testing.Harness(monkeypatch, None)
    response = harness.invoke(
        index.handler,
        _event(world, "Update", physical_id="p", old_properties=world.properties()),
    )
    assert response.status == cr.SUCCESS
    assert "cannot be read" in response.reason
    assert world.lam.calls == []


def test_time_running_short_after_shimming_still_fails_the_create_itself(
    world, monkeypatch
):
    """The deadline is checked after the shimming too (the legacy-bucket cleanup), and
    the rollback of such a Create restores every function it shimmed."""

    def slow_cleanup(s3, bucket, until):
        index.out_of_time(0.0)

    monkeypatch.setattr(index, "empty_bucket", slow_cleanup)
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(index.handler, _event(world))
    assert response.status == cr.FAILED
    assert "time ran short" in response.reason
    assert all(index.is_shimmed(world.lam.functions[n]) for n in world.old)
    _base, companion = cr.split_physical_id(response.physical_id)
    assert not companion.get("failed")
    harness.status = ROLLBACK_CLEANUP
    undo = harness.invoke(
        index.handler, _event(world, "Delete", physical_id=response.physical_id)
    )
    assert undo.status == cr.SUCCESS
    assert world.lam.functions == world.before
