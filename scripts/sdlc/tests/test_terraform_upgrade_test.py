# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for the Terraform in-place upgrade test driver.

`terraform_upgrade_test.py` deploys a real release and upgrades it, so what can be
checked without AWS is what decides whether a green run means anything:

  * the pair of module URLs really is an upgrade (two different versions of one
    variant), because a run given the same URL twice would apply nothing and pass;
  * a replaced bucket, table, user pool or key is reported, and a resource a
    ``moved`` block relocated is not -- that distinction is the whole point of the
    tier, and it is made on physical identity rather than on Terraform address;
  * the upgrade deploy passes neither the stateful-replace override nor the
    parameters of the first deploy, so a refusal fails the run and the remembered
    parameters are actually exercised;
  * a refused plan's addresses reach the failure message rather than only a log;
  * a failed phase still tears down, and a preflight that refused tears nothing
    down, because the sweep deletes by name;
  * the real preflight, inherited sweep included, runs with this driver's own
    ``Settings`` against fake clients, so a setting only the migration test
    defined fails here rather than on the first live step;
  * the Makefile target refuses to run without the four values it needs.
"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
import terraform_migration_test as tmt
import terraform_upgrade_test as tut
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
PUBLISHED = "https://s3.us-west-2.amazonaws.com/b/p/0.6.14/terraform"


# -- the module pair ---------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        (f"{PUBLISHED}/idp-terraform-0.6.14.zip", ("0.6.14", None)),
        (f"{PUBLISHED}/idp-terraform-headless-0.6.14.zip", ("0.6.14", "headless")),
        (
            "s3::https://s3-us-west-2.amazonaws.com/b/p/idp-terraform-1.0.zip",
            ("1.0", None),
        ),
        ("./modules/idp-0.6.14", (None, None)),
        ("https://example.com/not-the-module.zip", (None, None)),
    ],
)
def test_module_coordinates_read_the_version_and_variant(url, expected):
    assert tut.module_coordinates(url) == expected


def test_the_same_url_twice_is_not_an_upgrade():
    """A run given one URL twice would apply nothing and report PASS, which is the
    most expensive way for this tier to be useless."""
    url = f"{PUBLISHED}/idp-terraform-0.6.14.zip"
    assert tut.module_pair_problems(url, url) == [
        "the two module URLs are the same, so there is no upgrade"
    ]


def test_two_versions_of_the_standard_module_are_accepted():
    assert (
        tut.module_pair_problems(
            f"{PUBLISHED}/idp-terraform-0.6.14.zip",
            "https://s3.us-west-2.amazonaws.com/b/p/0.6.15/terraform/idp-terraform-0.6.15.zip",
        )
        == []
    )


def test_crossing_variants_is_refused():
    problems = tut.module_pair_problems(
        f"{PUBLISHED}/idp-terraform-0.6.14.zip",
        f"{PUBLISHED}/idp-terraform-headless-0.6.15.zip",
    )
    assert any("different variants" in p for p in problems)


def test_a_variant_pair_is_refused_because_the_seeding_assumes_the_standard_module():
    problems = tut.module_pair_problems(
        f"{PUBLISHED}/idp-terraform-headless-0.6.14.zip",
        f"{PUBLISHED}/idp-terraform-headless-0.6.15.zip",
    )
    assert any("not covered by this test" in p for p in problems)


def test_a_url_that_names_no_version_is_refused():
    problems = tut.module_pair_problems(
        "https://example.com/module.zip", f"{PUBLISHED}/idp-terraform-0.6.15.zip"
    )
    assert any("does not end in" in p for p in problems)


# -- names -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["tfup1", "idp-tf-upgrade", "a1"])
def test_a_usable_stack_name_passes(name):
    assert tut.validate_stack_name(name) == []


@pytest.mark.parametrize("name", ["TFUP", "1tf", "tf_up", "tf-", "", "t" * 26])
def test_an_unusable_stack_name_is_refused(name):
    assert tut.validate_stack_name(name)


def test_a_name_that_differs_from_the_work_directorys_run_is_refused():
    """The teardown deletes by this name, so a mismatch must refuse rather than
    overwrite the recorded one."""
    assert tut.stored_name_problems({"stackName": "tfup1"}, "tfup2")
    assert tut.stored_name_problems({"stackName": "tfup1"}, "tfup1") == []
    assert tut.stored_name_problems({}, "tfup1") == []


def test_one_deployment_owns_one_name_for_the_sweep(tmp_path):
    """The inherited sweep takes the run's names from ``old_name``/``new_name``;
    an upgrade run has one deployment, so both are its stack name."""
    settings = _settings(tmp_path)
    assert (settings.old_name, settings.new_name) == ("tfup1", "tfup1")


# -- the plan and the guard --------------------------------------------------


def test_plan_summary_reads_the_last_plan_line():
    text = (
        "Plan: 1 to add, 0 to change, 0 to destroy.\n"
        "...\n"
        "Plan: 9 to add, 131 to change, 9 to destroy.\n"
    )
    assert tut.plan_summary(text) == {"add": 9, "change": 131, "destroy": 9}


def test_plan_summary_reads_a_plan_that_imports_and_forgets():
    # The upgrade from 0.6.18 imports the awscc adoptions and forgets the renamed
    # custom resources, so its plan line leads with imports and ends with forgets
    # (OpenTofu 1.13.9's wording; Terraform 1.7.5 prints the same leading clause).
    text = (
        "\x1b[1mPlan:\x1b[0m 110 to import, 351 to add, 200 to change, "
        "317 to destroy, 31 to forget.\n"
    )
    assert tut.plan_summary(text) == {
        "import": 110,
        "add": 351,
        "change": 200,
        "destroy": 317,
        "forget": 31,
    }
    assert tut.plan_summary(
        "Plan: 2 to import, 0 to add, 1 to change, 0 to destroy."
    ) == {
        "import": 2,
        "add": 0,
        "change": 1,
        "destroy": 0,
    }


def test_the_summary_names_imports_and_forgets():
    text = tut.summarise(
        {
            "status": "PASSED",
            "stackName": "tfup1",
            "region": "us-west-2",
            "upgradePlan": {
                "import": 110,
                "add": 351,
                "change": 200,
                "destroy": 317,
                "forget": 31,
            },
        }
    )
    assert (
        "Upgrade plan: 110 to import, 351 to add, 200 to change, 317 to destroy, "
        "31 to forget"
    ) in text


def test_plan_summary_is_none_when_the_log_holds_no_plan():
    assert tut.plan_summary("Apply complete!") is None


def test_a_refused_plans_addresses_reach_the_failure_message():
    text = (
        "✗ Error: The plan would delete or replace 2 resource(s) that hold data:\n"
        "  - module.idp.aws_s3_bucket.evaluation_baseline_bucket[0] (CloudFormation retains it)\n"
        "  - module.idp.module.apiresolverstack.aws_iam_role.api_gateway_cloud_watch_role[0]\n"
        "Nothing was applied.\n"
    )
    assert tut.refused_addresses(text) == [
        "module.idp.aws_s3_bucket.evaluation_baseline_bucket[0]",
        "module.idp.module.apiresolverstack.aws_iam_role.api_gateway_cloud_watch_role[0]",
    ]
    assert tut.refused_addresses("Apply complete!") == []


# -- identity --------------------------------------------------------------


def test_a_replaced_data_holding_resource_is_reported():
    before = {
        "buckets": ["idp-input", "idp-output"],
        "tables": ["idp-tracking"],
        "user_pools": ["us-west-2_aaa"],
        "kms_keys": ["key-1"],
    }
    after = {
        "buckets": ["idp-input", "idp-output-2"],
        "tables": ["idp-tracking"],
        "user_pools": ["us-west-2_bbb"],
        "kms_keys": ["key-1"],
    }
    losses = tut.identity_losses(before, after)
    assert losses == ["bucket idp-output", "user_pool us-west-2_aaa"]


def test_a_resource_a_moved_block_relocated_is_not_a_loss():
    """Its Terraform address changed and its physical identity did not, which is
    what a ``moved`` block is for; matching by address would report it."""
    state_before = {
        "resources": [
            {
                "mode": "managed",
                "module": "module.idp",
                "type": "aws_dynamodb_table",
                "name": "tracking_table",
                "instances": [{"attributes": {"name": "idp-tracking"}}],
            }
        ]
    }
    state_after = {
        "resources": [
            {
                "mode": "managed",
                "module": "module.idp.module.patternstack",
                "type": "aws_dynamodb_table",
                "name": "tracking",
                "instances": [{"attributes": {"name": "idp-tracking"}}],
            }
        ]
    }
    before = tmt.physical_names(state_before)
    after = tmt.physical_names(state_after)
    assert tut.identity_losses(before, after) == []


def test_a_new_resource_and_a_renamed_role_are_not_losses():
    """A release may add a bucket and rename a role; neither loses data, and
    CloudFormation replaces an unnamed role on an update too."""
    before = {"buckets": ["idp-input"], "roles": ["idp-old-role"]}
    after = {"buckets": ["idp-input", "idp-new"], "roles": ["idp-new-role"]}
    assert tut.identity_losses(before, after) == []


def test_table_kinds_come_from_the_deployments_own_state():
    state = {
        "resources": [
            {
                "mode": "managed",
                "module": "module.idp",
                "type": "aws_dynamodb_table",
                "name": "configuration_table",
                "instances": [{"attributes": {"name": "idp-config"}}],
            },
            {
                "mode": "managed",
                "module": "module.idp",
                "type": "aws_dynamodb_table",
                "name": "tracking_table",
                "instances": [{"attributes": {"name": "idp-tracking"}}],
            },
            {
                "mode": "managed",
                "module": "module.idp",
                "type": "aws_dynamodb_table",
                "name": "concurrency_table",
                "instances": [{"attributes": {"name": "idp-concurrency"}}],
            },
        ]
    }
    assert tut.table_kinds(state) == {
        "idp-config": "configuration",
        "idp-tracking": "tracking_table",
        "idp-concurrency": "unknown",
    }


# -- the module manifest ----------------------------------------------------


def test_read_manifest_follows_the_installed_modules_entry(tmp_path):
    module = tmp_path / ".terraform" / "modules" / "idp"
    module.mkdir(parents=True)
    (module / "idp-terraform.json").write_text(json.dumps({"version": "0.6.15"}))
    (tmp_path / ".terraform" / "modules" / "modules.json").write_text(
        json.dumps(
            {
                "Modules": [
                    {"Key": "", "Dir": "."},
                    {"Key": "idp", "Dir": ".terraform/modules/idp"},
                ]
            }
        )
    )
    assert read_version(tmp_path) == "0.6.15"


def test_read_manifest_is_empty_when_nothing_is_installed(tmp_path):
    assert tut.read_manifest(tmp_path) == {}


def read_version(directory):
    return tut.read_manifest(directory).get("version")


# -- the deploy commands ----------------------------------------------------


class _Recording(tut.Run):
    """A Run whose ``idp-cli`` calls are recorded instead of made."""

    def __init__(
        self, settings, log_text="Plan: 0 to add, 0 to change, 0 to destroy.\n"
    ):
        super().__init__(settings)
        self.commands = []
        self.code = 0
        self.log_text = log_text

    def idp_cli(self, *args, log, timeout=0, check=True):
        self.commands.append(list(args))
        (self.work / "logs" / log).write_text(self.log_text)
        return self.code, ""


def test_the_upgrade_never_allows_replacing_a_stateful_resource(tmp_path):
    """The guard's refusal is the finding this tier exists to surface, so the run
    must not hand it the override."""
    run = _Recording(_settings(tmp_path))
    run.deploy(run.s.to_module_url, "upgrade.log", first=False)
    assert "--terraform-allow-replace-stateful" not in run.commands[0]
    assert "--terraform-allow-replace-retained" not in run.commands[0]


def test_the_upgrade_repeats_neither_the_admin_email_nor_the_parameters(tmp_path):
    """idp-cli remembers the first deploy's parameters by CloudFormation name; an
    upgrade that repeated them would not be testing that."""
    run = _Recording(_settings(tmp_path, parameters="LogLevel=INFO"))
    run.deploy(run.s.from_module_url, "deploy-from.log", first=True)
    run.deploy(run.s.to_module_url, "upgrade.log", first=False)
    first, upgrade = run.commands
    assert first[first.index("--parameters") + 1] == "LogLevel=INFO"
    assert "--admin-email" in first
    assert "--parameters" not in upgrade
    assert "--admin-email" not in upgrade
    assert upgrade[upgrade.index("--terraform-module-url") + 1] == run.s.to_module_url


def test_a_refused_upgrade_fails_the_phase_naming_the_addresses(tmp_path):
    run = _Recording(
        _settings(tmp_path),
        log_text=(
            "Plan: 1 to add, 2 to change, 3 to destroy.\n"
            "✗ Error: The plan would delete or replace 1 resource(s):\n"
            "  - module.idp.aws_s3_bucket.input_bucket (holds data)\n"
        ),
    )
    run.code = 1
    run.ctx.update(fromVersion="0.6.14", toVersion="0.6.15")
    with pytest.raises(tut.PhaseFailed) as e:
        run.phase_upgrade()
    assert "module.idp.aws_s3_bucket.input_bucket" in str(e.value)
    # The plan is recorded even though the apply never ran, so the report says what
    # the upgrade would have done.
    assert run.ctx["upgradePlan"] == {"add": 1, "change": 2, "destroy": 3}


# -- unattended processing ----------------------------------------------------


def test_review_routing_is_switched_off_in_the_profile_documents_use(tmp_path):
    """A 0.6.16+ deployment holds a low-confidence document for a reviewer, so
    an unattended run uploads the shared review-off configuration to the
    ``default`` profile, which is the one the seed documents name."""
    run = _Recording(_settings(tmp_path))
    run.switch_off_review_routing("review-routing-off.log")
    (args,) = run.commands
    assert args[0] == "config-upload"
    assert args[args.index("--stack-name") + 1] == "tfup1"
    assert args[args.index("--config-version") + 1] == tmt.SCOPED_CONFIG_VERSION
    config = Path(args[args.index("--config-file") + 1])
    assert config == REPO_ROOT / "scripts/sdlc/config/review-routing-off.yaml"
    assert "enabled: false" in config.read_text()


def test_a_failed_switch_off_fails_the_phase(tmp_path):
    run = _Recording(_settings(tmp_path))
    run.code = 1
    with pytest.raises(tut.PhaseFailed, match="Review Routing"):
        run.switch_off_review_routing("review-routing-off.log")


def test_a_failed_switch_off_after_the_upgrade_keeps_the_other_findings(tmp_path):
    """A failed config upload after the upgrade is one more finding: raising it
    on its own would hide a data loss found earlier in the same phase."""

    class Verify(_Recording):
        def check_new_document(self, handles, findings):
            raise AssertionError("no document is uploaded after a failed switch-off")

    run = Verify(_settings(tmp_path))
    run.code = 1
    findings = ["bucket b: 3 objects missing, 0 changed"]
    run.verify_processing({}, findings)
    assert findings[0] == "bucket b: 3 objects missing, 0 changed"
    assert "no document was processed after the upgrade" in findings[1]
    assert run.ctx["newDocument"]["status"] == "NOT RUN"


def test_the_document_is_checked_once_review_routing_is_off(tmp_path):
    calls = []

    class Verify(_Recording):
        def check_new_document(self, handles, findings):
            calls.append(("document", list(self.commands)))

    run = Verify(_settings(tmp_path))
    run.verify_processing({}, [])
    assert [c[0] for c in calls] == ["document"]
    assert calls[0][1][0][0] == "config-upload"


class _Exists(Exception):
    pass


class _Cognito:
    class exceptions:  # noqa: N801 - boto3's attribute name
        UsernameExistsException = _Exists
        UserNotFoundException = _Exists

    def __getattr__(self, name):
        return lambda **_kw: {}


class _Uploads:
    def __init__(self, order):
        self.order = order

    def upload_file(self, *args, **kwargs):
        self.order.append("upload")
        raise RuntimeError("stop after the first upload")


def test_the_seed_switches_review_routing_off_before_its_first_upload(tmp_path):
    order = []

    class Seed(_Recording):
        def idp_cli(self, *args, log, timeout=0, check=True):
            order.append(args[0])
            return 0, ""

        def sign_in(self, *args):
            return "token"

        def api(self, *args):
            return {}

    run = Seed(_settings(tmp_path))
    run.ctx["handles"] = {
        "pool": "p",
        "client": "c",
        "api": "https://api",
        "inputBucket": "in",
        "trackingTable": "t",
    }
    run._boto_cache.update({"cognito-idp": _Cognito(), "s3": _Uploads(order)})
    with pytest.raises(RuntimeError, match="first upload"):
        run.phase_seed()
    assert order == ["config-upload", "upload"]


def test_the_post_upgrade_document_is_processed_unattended_too():
    """The check after the upgrade switches it off again after the marker check
    and before the document, so a reset of that one setting cannot hide behind,
    or be hidden by, the check that the profile's edits survived."""
    import inspect

    source = inspect.getsource(tut.Run.phase_verify)
    marker = source.index('self.ctx["configMarker"]')
    processing = source.index("self.verify_processing(")
    assert marker < processing


# -- the driver's control flow ----------------------------------------------


class _Scripted(tut.Run):
    """A Run whose phases are stubs: each records itself, one may fail."""

    def __init__(self, settings, fail=None):
        super().__init__(settings)
        self.calls = []
        self.fail = fail

    def __getattribute__(self, name):
        if name.startswith("phase_"):
            phase = name[len("phase_") :].replace("_", "-")
            calls = object.__getattribute__(self, "calls")
            fail = object.__getattribute__(self, "fail")

            def stub():
                calls.append(phase)
                # The real phase_deploy_from marks the run as having created
                # something BEFORE it applies, so a failure inside it must still
                # tear down; the stub keeps that order. preflight sets its flag
                # only on success, as the real one does.
                if phase == "deploy-from":
                    self.ctx["created"] = True
                    self.ctx["deployStarted"] = True
                if phase == fail:
                    raise tut.PhaseFailed(f"{phase} broke")
                if phase == "preflight":
                    object.__setattr__(self, "preflight_passed", True)
                return "ok"

            return stub
        return object.__getattribute__(self, name)

    def _attempt(self, name, fn=None):
        try:
            self.run_phase(name)
        except Exception:  # noqa: BLE001 - keep tearing down
            pass


def _settings(tmp_path, **kw):
    base = dict(
        stack_name="tfup1",
        admin_email="admin@example.com",
        region="us-west-2",
        work_dir=tmp_path,
        terraform_bin="terraform",
        from_module_url=f"{PUBLISHED}/idp-terraform-0.6.14.zip",
        to_module_url=f"{PUBLISHED}/idp-terraform-0.6.15.zip",
    )
    base.update(kw)
    return tut.Settings(**base)


def test_a_clean_run_executes_every_phase_in_order(tmp_path):
    run = _Scripted(_settings(tmp_path))
    assert run.execute() == 0
    assert run.calls == list(tut.PHASES)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "PASS"
    assert result["fromModuleUrl"].endswith("idp-terraform-0.6.14.zip")
    assert "PASS" in (tmp_path / "summary.txt").read_text()


def test_a_failed_verification_still_destroys_and_sweeps(tmp_path):
    run = _Scripted(_settings(tmp_path), fail="verify")
    assert run.execute() == 1
    after = run.calls[run.calls.index("verify") + 1 :]
    assert after == ["destroy", "sweep", "leftover-check"]
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "FAIL"
    assert any("verify broke" in f for f in result["findings"])


def test_a_preflight_failure_runs_no_teardown_at_all(tmp_path):
    """A refusing preflight refuses exactly the cases where a sweep would reach
    another deployment: an unusable name, a clash with existing resources, the
    wrong account."""
    run = _Scripted(_settings(tmp_path), fail="preflight")
    assert run.execute() == 1
    assert run.calls == ["preflight"]


def test_a_failed_first_deploy_still_tears_down_what_it_created(tmp_path):
    """A half-applied deploy has created resources, and phase_deploy_from records
    that before the apply, so the teardown runs."""
    run = _Scripted(_settings(tmp_path), fail="deploy-from")
    assert run.execute() == 1
    assert run.calls == [
        "preflight",
        "deploy-from",
        "destroy",
        "sweep",
        "leftover-check",
    ]


def test_a_stored_created_marker_alone_does_not_permit_teardown(tmp_path):
    run = _Scripted(_settings(tmp_path), fail="preflight")
    run.ctx["created"] = True
    run.ctx["deployStarted"] = True
    assert run.execute() == 1
    assert run.calls == ["preflight"]


def test_keep_skips_the_teardown(tmp_path):
    run = _Scripted(_settings(tmp_path, keep=True), fail="seed")
    assert run.execute() == 1
    assert run.calls == ["preflight", "deploy-from", "seed"]


def test_stop_after_stops_without_tearing_down(tmp_path):
    run = _Scripted(_settings(tmp_path, stop_after="seed"))
    assert run.execute() == 0
    assert run.calls == ["preflight", "deploy-from", "seed"]
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "STOPPED"


def test_resume_skips_what_is_done_but_always_reruns_preflight(tmp_path):
    first = _Scripted(_settings(tmp_path, stop_after="seed"))
    first.execute()
    second = _Scripted(_settings(tmp_path, resume=True))
    assert second.execute() == 0
    assert second.calls[0] == "preflight"
    assert "seed" not in second.calls


def test_a_resumed_run_under_another_name_is_refused(tmp_path):
    first = _Scripted(_settings(tmp_path, stop_after="preflight"))
    first.execute()
    second = _Scripted(_settings(tmp_path, stack_name="tfup2", resume=True))
    assert second.execute() == 2
    assert second.calls == []


# -- the real preflight -----------------------------------------------------


class _Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_kw):
        return self.pages


class _Client:
    """One fake AWS client: each method name answers with a fixed value, each
    paginator name with fixed pages, and anything else is an error, so a call the
    preflight was not expected to make fails the test."""

    def __init__(self, answers=None, pages=None):
        self.answers = answers or {}
        self.pages = pages or {}

    def get_paginator(self, name):
        return _Pages(self.pages[name])

    def __getattr__(self, name):
        answers = object.__getattribute__(self, "answers")
        if name not in answers:
            raise AttributeError(name)
        answer = answers[name]

        def call(**_kw):
            if isinstance(answer, Exception):
                raise answer
            return answer

        return call


def _preflight_clients(account="123456789012", roles=None, buckets=()):
    return {
        "sts": _Client({"get_caller_identity": {"Account": account}}),
        "iam": _Client(
            {"get_account_summary": {"SummaryMap": {"RolesQuota": 1000, "Roles": 10}}},
            {"list_roles": [{"Roles": [{"RoleName": r} for r in roles or ()]}]},
        ),
        "cloudformation": _Client(
            {
                "describe_stacks": ClientError(
                    {
                        "Error": {
                            "Code": "ValidationError",
                            "Message": "Stack with id x does not exist",
                        }
                    },
                    "DescribeStacks",
                )
            }
        ),
        "s3": _Client({"list_buckets": {"Buckets": [{"Name": b} for b in buckets]}}),
        "dynamodb": _Client(pages={"list_tables": [{"TableNames": []}]}),
        "logs": _Client(pages={"describe_log_groups": [{"logGroups": []}]}),
        "cognito-idp": _Client(pages={"list_user_pools": [{"UserPools": []}]}),
        # Bound by the sweep even with nothing recorded, so a real client is
        # never built: every service the preflight touches is a fake.
        "kms": _Client(),
        "bedrock-data-automation": _Client(),
        "ec2": _Client({"describe_network_interfaces": {"NetworkInterfaces": []}}),
    }


class _Preflight(tut.Run):
    """The real Run with its AWS clients and the terraform binary replaced, so
    phase_preflight runs every check it makes, inherited ones included."""

    def __init__(self, settings, clients):
        super().__init__(settings)
        self._boto_cache.update(clients)

    def terraform_capture(self, directory, *args):
        assert args == ("version", "-json")
        return json.dumps({"terraform_version": "1.15.0"})


def test_the_real_preflight_runs_with_the_drivers_own_settings(tmp_path):
    """The preflight reaches the migration test's sweep, which reads a setting
    only the migration test defined (its variant, in ``Sweeper._gateways``).
    Every other test here stubs the phases, so a Settings missing it passed them
    all while the driver failed on its first live step with an AttributeError."""
    settings = tut.parse_args(
        [
            "--stack-name",
            "tfup1",
            "--admin-email",
            "admin@example.com",
            "--region",
            "us-west-2",
            "--work-dir",
            str(tmp_path),
            "--from-module-url",
            f"{PUBLISHED}/idp-terraform-0.6.14.zip",
            "--to-module-url",
            f"{PUBLISHED}/idp-terraform-0.6.15.zip",
            # A path, so parse_args does not look for terraform on PATH; the
            # binary is never run (terraform_capture is replaced below).
            "--terraform-bin",
            str(tmp_path / "bin" / "terraform"),
        ]
    )
    run = _Preflight(settings, _preflight_clients())
    assert run.identity_problems() == []
    detail = run.phase_preflight()
    assert run.preflight_passed
    assert "0.6.14 -> 0.6.15" in detail
    assert run.ctx["account"] == "123456789012"


def test_the_real_preflight_refuses_a_name_something_else_already_holds(tmp_path):
    """The same path, with the sweep's inventory finding a bucket under the run's
    name: the refusal comes from the inherited check, so it is reached and read."""
    run = _Preflight(
        _settings(tmp_path), _preflight_clients(buckets=["tfup1-inputbucket-x"])
    )
    with pytest.raises(tut.PhaseFailed, match="bucket tfup1-inputbucket-x"):
        run.phase_preflight()
    assert not run.preflight_passed


def test_the_real_preflight_refuses_another_account(tmp_path):
    run = _Preflight(
        _settings(tmp_path, expected_account="111122223333"), _preflight_clients()
    )
    with pytest.raises(tut.PhaseFailed, match="not 111122223333"):
        run.phase_preflight()


# -- the summary ------------------------------------------------------------


def test_the_summary_leads_with_the_findings():
    text = tut.summarise(
        {
            "status": "FAIL",
            "stackName": "tfup1",
            "region": "us-west-2",
            "fromModuleUrl": "a.zip",
            "toModuleUrl": "b.zip",
            "fromVersion": "0.6.14",
            "toVersion": "0.6.15",
            "findings": ["verify: bucket idp-input was replaced"],
            "upgradePlan": {"add": 1, "change": 2, "destroy": 3},
            "phases": [{"phase": "verify", "status": "FAIL", "seconds": 60}],
            "leftovers": [],
        }
    )
    lines = text.splitlines()
    assert lines[0] == "Terraform upgrade test: FAIL"
    assert "0.6.14 -> 0.6.15" in lines[1]
    assert lines.index("Findings:") < lines.index("Phases:")
    assert "Leftovers after teardown: 0" in text


# -- the Makefile target ----------------------------------------------------


def _make(*args):
    return subprocess.run(
        ["make", "--dry-run", "stacktest-terraform-upgrade", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_target_refuses_to_run_without_the_values_it_needs():
    for missing, args in (
        ("STACK_NAME", []),
        ("ADMIN_EMAIL", ["STACK_NAME=tfup1"]),
        ("FROM_MODULE_URL", ["STACK_NAME=tfup1", "ADMIN_EMAIL=a@example.com"]),
        (
            "TO_MODULE_URL",
            ["STACK_NAME=tfup1", "ADMIN_EMAIL=a@example.com", "FROM_MODULE_URL=x.zip"],
        ),
    ):
        proc = _make(*args)
        assert proc.returncode != 0, f"{missing} was not required"
        assert missing in proc.stderr


def test_the_target_passes_every_value_to_the_driver():
    proc = _make(
        "STACK_NAME=tfup1",
        "ADMIN_EMAIL=a@example.com",
        f"FROM_MODULE_URL={PUBLISHED}/idp-terraform-0.6.14.zip",
        f"TO_MODULE_URL={PUBLISHED}/idp-terraform-0.6.15.zip",
        "REGION=us-east-1",
        "PARAMETERS=LogLevel=INFO",
        "KEEP=1",
    )
    assert proc.returncode == 0, proc.stderr
    cmd = proc.stdout
    assert "scripts/sdlc/terraform_upgrade_test.py" in cmd
    for expected in (
        "--stack-name tfup1",
        "--admin-email a@example.com",
        "--from-module-url " + f"{PUBLISHED}/idp-terraform-0.6.14.zip",
        "--to-module-url " + f"{PUBLISHED}/idp-terraform-0.6.15.zip",
        "--region us-east-1",
        "--parameters LogLevel=INFO",
        "--keep",
    ):
        assert expected in cmd, expected


# -- what the snapshot covers ------------------------------------------------


def _bucket_state(*pairs):
    return {
        "resources": [
            {
                "mode": "managed",
                "module": "module.idp",
                "type": "aws_s3_bucket",
                "name": name,
                "instances": [{"attributes": {"bucket": bucket}}],
            }
            for name, bucket in pairs
        ]
    }


class _StateOnly(tut.Run):
    def __init__(self, settings, state):
        super().__init__(settings)
        self._state = state

    def state(self):
        return self._state


def test_the_snapshot_covers_the_data_buckets_but_not_the_access_log_bucket(tmp_path):
    """S3 delivers access logs on its own schedule, so an object landing during the
    settle loop or between the two snapshots is not the upgrade's doing. The
    identity check still covers the bucket."""
    run = _StateOnly(
        _settings(tmp_path),
        _bucket_state(
            ("input_bucket", "idp-input"),
            ("output_bucket", "idp-output"),
            ("logging_bucket", "idp-logs"),
        ),
    )
    targets = run.snapshot_targets()
    assert targets["buckets"] == ["idp-input", "idp-output"]
    identity = {
        k: v
        for k, v in __import__("terraform_migration_test")
        .physical_names(run._state)
        .items()
        if k in tut.IDENTITY_KINDS
    }
    assert "idp-logs" in identity["buckets"]
    assert tut.identity_losses(identity, {"buckets": ["idp-input", "idp-output"]}) == [
        "bucket idp-logs"
    ]


def test_the_snapshot_targets_are_recorded_once(tmp_path):
    """The comparison after the upgrade must cover what was snapshotted before it,
    even if the upgrade added a bucket."""
    run = _StateOnly(_settings(tmp_path), _bucket_state(("input_bucket", "idp-input")))
    assert run.snapshot_targets()["buckets"] == ["idp-input"]
    run._state = _bucket_state(("input_bucket", "idp-input"), ("new_bucket", "idp-new"))
    assert run.snapshot_targets()["buckets"] == ["idp-input"]


# -- what an upgrade is expected to rewrite -----------------------------------
#
# The fixture is the part of a live 0.6.16 -> develop run's before/after snapshots
# that its verify phase reported: the bridge buckets, the configuration bucket's
# library copy beside its stored revisions, the web UI's entry page, and the
# configuration-table rows of `default` and of one stack-managed profile. The
# stored configurations are replaced by short stand-ins that differ where the real
# ones did, and the deployment name is shortened. The run predates the seed's
# move to a profile of its own, so its `default` rows carry the test's edit as a
# user revision; the custom-profile rules (settings filled in by `system`) have no
# recorded row behind them and are covered by the synthetic `_custom_row` tests.

FIXTURE = json.loads(
    (
        Path(__file__).parent / "fixtures" / "terraform_upgrade_0616_verify.json"
    ).read_text()
)


def _bucket(label):
    entry = FIXTURE["buckets"][label]
    return (
        entry["role"],
        json.loads(json.dumps(entry["before"])),
        json.loads(json.dumps(entry["after"])),
    )


#: The recorded run's records of the CodeBuild run resources. The fixture holds
#: each object's ETag and size, not the id inside it, so the run's verify phase is
#: what found these to be crhelper-generated ids (``tut.crhelper_generated_id``):
#: on both sides of that run, ``src/lambda/start_codebuild``'s poller finished with
#: ``return True``, which is what makes crhelper generate one.
RECORDED_GENERATED_ID_RECORDS = (
    "state/tfup/CodeBuildRun.json",
    "state/tfup-PATTERNSTACK/DockerBuildRun.json",
    "state/tfup-MULTIDOCDISCOVERYSTACK/DockerBuildRun.json",
)


def _defaulted(before):
    return [k for k in RECORDED_GENERATED_ID_RECORDS if k in before]


@pytest.mark.parametrize("label", sorted(FIXTURE["buckets"]))
def test_the_recorded_upgrades_bucket_rewrites_are_each_accounted_for(label):
    role, before, after = _bucket(label)
    cmp = tut.compare_bucket(role, before, after, _defaulted(before))
    assert (cmp["missing"], cmp["changed"]) == ([], [])


def test_the_recorded_build_run_records_are_the_ones_that_changed():
    """Non-vacuity for ``RECORDED_GENERATED_ID_RECORDS``: each one changed."""
    changed = [
        k
        for label in FIXTURE["buckets"]
        for k in tmt.compare_objects(*_bucket(label)[1:])["changed"]
    ]
    assert set(RECORDED_GENERATED_ID_RECORDS) <= set(changed)


def test_without_the_rules_the_recorded_run_reports_what_it_reported():
    reported = {
        label: tmt.compare_objects(*_bucket(label)[1:]) for label in FIXTURE["buckets"]
    }
    assert reported["cfn_bridge:root"]["missing"] == [
        "terraform/label-template-3bae6279dc2713ba04b97025870c67b2.json"
    ]
    assert len(reported["cfn_bridge:root"]["changed"]) == 5
    assert reported["web_ui_bucket"]["changed"] == ["index.html"]
    assert all(
        k.startswith(("config_library/", "samples/"))
        for k in reported["configuration_bucket"]["changed"]
    )


def test_each_rewrite_is_reported_under_the_rule_that_accounts_for_it():
    role, before, after = _bucket("cfn_bridge:root")
    rules = {
        (e["key"], e["kind"]): e["rule"]
        for e in tut.compare_bucket(role, before, after)["expectedRewrites"]
    }
    assert (
        rules[
            (
                "terraform/label-template-3bae6279dc2713ba04b97025870c67b2.json",
                "missing",
            )
        ]
        == "bridge-label-template"
    )
    assert rules[("state/tfup/CopySampleFiles.json", "changed")] == (
        "bridge-custom-resource-record"
    )


def test_a_changed_or_missing_stored_revision_is_still_reported():
    role, before, after = _bucket("configuration_bucket")
    after["config_revisions/default/000002.json.gz"]["etag"] = '"0"'
    del after["config_revisions/default/000003.json.gz"]
    cmp = tut.compare_bucket(role, before, after)
    assert cmp["changed"] == ["config_revisions/default/000002.json.gz"]
    assert cmp["missing"] == ["config_revisions/default/000003.json.gz"]


def test_a_missing_library_file_is_reported_although_a_changed_one_is_not():
    role, before, after = _bucket("configuration_bucket")
    del after["config_library/catalog.json"]
    assert tut.compare_bucket(role, before, after)["missing"] == [
        "config_library/catalog.json"
    ]


def test_a_label_template_gone_with_no_replacement_is_reported():
    role, before, after = _bucket("cfn_bridge:root")
    for key in [k for k in after if k.startswith("terraform/label-template-")]:
        del after[key]
    assert tut.compare_bucket(role, before, after)["missing"] == [
        "terraform/label-template-3bae6279dc2713ba04b97025870c67b2.json"
    ]


def test_a_missing_custom_resource_record_is_reported():
    role, before, after = _bucket("cfn_bridge:root")
    del after["state/tfup/CodeBuildRun.json"]
    assert tut.compare_bucket(role, before, after)["missing"] == [
        "state/tfup/CodeBuildRun.json"
    ]


def test_a_rule_reaches_only_the_bucket_role_it_names():
    _role, before, after = _bucket("web_ui_bucket")
    assert tut.compare_bucket("output_bucket", before, after)["changed"] == [
        "index.html"
    ]
    assert tut.compare_bucket("unknown", before, after)["changed"] == ["index.html"]


def test_a_changed_record_of_a_custom_resource_that_owns_data_is_reported():
    """The bridge record holds the physical id, so it changes only when the id
    does, and the bridge then deletes the old physical resource."""
    role, before, after = _bucket("cfn_bridge:root")
    key = "state/tfup/S3VectorBucketAndIndex.json"
    before[key] = {"etag": '"1"', "size": 80}
    after[key] = {"etag": '"2"', "size": 80}
    assert tut.compare_bucket(role, before, after, _defaulted(before))["changed"] == [
        key
    ]


def test_one_new_label_template_accounts_for_one_missing_one():
    role, before, after = _bucket("cfn_bridge:root")
    second = "terraform/label-template-" + "0" * 32 + ".json"
    before[second] = {"etag": '"1"', "size": 1}
    assert len(tut.compare_bucket(role, before, after)["missing"]) == 1


def test_a_changed_web_ui_asset_is_reported():
    role, before, after = _bucket("web_ui_bucket")
    after["assets/index-DYzbiiOb.js"]["etag"] = '"0"'
    assert tut.compare_bucket(role, before, after)["changed"] == [
        "assets/index-DYzbiiOb.js"
    ]


def test_bucket_roles_come_from_the_deployments_own_state():
    state = {
        "resources": [
            {
                "mode": "managed",
                "module": module,
                "type": "aws_s3_bucket",
                "name": name,
                "instances": [{"attributes": {"bucket": bucket}}],
            }
            for module, name, bucket in (
                ("module.idp", "cfn_bridge", "b-root"),
                ("module.idp.module.patternstack", "cfn_bridge", "b-pattern"),
                ("module.idp", "web_ui_bucket", "b-ui"),
            )
        ]
    }
    assert tut.bucket_roles(state) == {
        "b-root": "cfn_bridge",
        "b-pattern": "cfn_bridge",
        "b-ui": "web_ui_bucket",
    }


def _rows():
    return {
        json.loads(k)[0]["S"]: (v["before"], v["after"])
        for k, v in json.loads(json.dumps(FIXTURE["configurationTable"])).items()
    }


def test_the_recorded_upgrades_configuration_rows_are_each_accounted_for():
    rows = _rows()
    before = {k: b for k, (b, _a) in rows.items()}
    after = {k: a for k, (_b, a) in rows.items()}
    cmp = tmt.compare_items(
        "configuration", before, after, judge=tut.upgrade_item_change
    )
    assert cmp["changed"] == []
    assert cmp["allowedChanges"] == 3  # default, its index, fake-w2
    # The migration test's rules alone report the three, as this run did.
    assert len(tmt.compare_items("configuration", before, after)["changed"]) == 3


def test_a_revision_dropped_from_the_index_is_reported():
    before, after = _rows()["ConfigRevIndex#default"]
    del after["Revisions"]["L"][2]
    assert not tut.upgrade_item_change("configuration", before, after)


def test_the_published_revisions_stored_hash_may_be_re_recorded():
    # A stack save refreshes the published revision's storedHash under the new
    # release's code (_refresh_published_stored_hash), and that is by design.
    before, after = _rows()["ConfigRevIndex#default"]
    after["Revisions"]["L"][2]["M"]["storedHash"] = {"S": "0"}
    assert tut.upgrade_item_change("configuration", before, after)


def test_a_revision_an_upgrade_rewrote_is_reported():
    before, after = _rows()["ConfigRevIndex#default"]
    after["Revisions"]["L"][2]["M"]["notes"] = {"S": "rewritten"}
    assert not tut.upgrade_item_change("configuration", before, after)


def test_a_stored_hash_rewritten_with_another_attribute_is_reported():
    before, after = _rows()["ConfigRevIndex#default"]
    after["Revisions"]["L"][2]["M"]["storedHash"] = {"S": "0"}
    after["Revisions"]["L"][2]["M"]["pinned"] = {"BOOL": True}
    assert not tut.upgrade_item_change("configuration", before, after)


def test_two_revisions_with_a_rewritten_stored_hash_are_reported():
    # Only one revision of a profile is published, so only one is refreshed.
    before, after = _rows()["ConfigRevIndex#default"]
    after["Revisions"]["L"][1]["M"]["storedHash"] = {"S": "0"}
    after["Revisions"]["L"][2]["M"]["storedHash"] = {"S": "0"}
    assert not tut.upgrade_item_change("configuration", before, after)


def test_a_stored_hash_removed_by_an_upgrade_is_reported():
    before, after = _rows()["ConfigRevIndex#default"]
    del after["Revisions"]["L"][2]["M"]["storedHash"]
    assert not tut.upgrade_item_change("configuration", before, after)


def test_a_revision_added_by_anyone_but_the_deployment_is_reported():
    before, after = _rows()["ConfigRevIndex#default"]
    after["Revisions"]["L"][3]["M"]["createdBy"] = {"S": "someone@example.com"}
    assert not tut.upgrade_item_change("configuration", before, after)


def test_default_may_change_only_what_a_stack_save_writes():
    before, after = _rows()["Config#default"]
    after["Description"] = {"S": "something else"}
    assert not tut.upgrade_item_change("configuration", before, after)


def test_a_managed_profile_that_stops_being_managed_is_reported():
    before, after = _rows()["Config#fake-w2"]
    after["Managed"] = {"BOOL": False}
    assert not tut.upgrade_item_change("configuration", before, after)


def _custom_row(config):
    import base64
    import gzip

    blob = base64.b64encode(gzip.compress(json.dumps(config).encode())).decode()
    return {
        "Configuration": {"S": "Config#mine"},
        "Managed": {"BOOL": False},
        "_compressed_config": {"B": {"base64": blob}},
        "UpdatedAt": {"S": "t"},
    }


def test_a_custom_profile_may_gain_settings_from_default():
    before = _custom_row({"notes": "mine", "ocr": {"backend": "textract"}})
    after = _custom_row(
        {"notes": "mine", "ocr": {"backend": "textract", "new": 1}, "added": {}}
    )
    after["UpdatedAt"] = {"S": "u"}
    assert tut.upgrade_item_change("configuration", before, after)


@pytest.mark.parametrize(
    "after_config",
    [
        {"ocr": {"backend": "textract"}},  # the edit is gone
        {"notes": "default's", "ocr": {"backend": "textract"}},  # replaced
        {"notes": "mine", "ocr": {}},  # a nested setting is gone
    ],
)
def test_a_custom_profile_that_loses_a_setting_is_reported(after_config):
    before = _custom_row({"notes": "mine", "ocr": {"backend": "textract"}})
    assert not tut.upgrade_item_change(
        "configuration", before, _custom_row(after_config)
    )


def test_a_format_move_that_relocates_a_setting_is_not_read_as_a_loss(monkeypatch):
    import idp_common.config.migrations as migrations

    def migrate(config, **_kw):
        out = json.loads(json.dumps(config))
        if "old" in out:
            out["new"] = out.pop("old")
        out["config_format_version"] = "2"
        return out

    monkeypatch.setattr(migrations, "migrate_config", migrate)
    before = _custom_row({"config_format_version": "1", "old": {"notes": "mine"}})
    after = _custom_row({"config_format_version": "2", "new": {"notes": "mine"}})
    assert tut.upgrade_item_change("configuration", before, after)
    lost = _custom_row({"config_format_version": "2", "new": {}})
    assert not tut.upgrade_item_change("configuration", before, lost)


def test_bucket_roles_read_an_awscc_bucket_too():
    state = {
        "resources": [
            {
                "mode": "managed",
                "type": "awscc_s3_bucket",
                "name": "web_ui_bucket",
                "instances": [{"attributes": {"bucket_name": "b-ui"}}],
            }
        ]
    }
    assert tut.bucket_roles(state) == {"b-ui": "web_ui_bucket"}


def test_the_seed_edits_a_profile_of_its_own_and_not_default(tmp_path):
    calls = []

    class _Stop(Exception):
        pass

    class Seed(_Recording):
        def idp_cli(self, *args, log, timeout=0, check=True):
            return 0, ""

        def sign_in(self, *args):
            return "token"

        def wait_documents(self, table, keys):
            return {k: "COMPLETED" for k in keys}

        def api(self, _url, _token, operation, variables):
            calls.append((operation, variables))
            if operation == "updateConfiguration":
                raise _Stop
            return {}

    class _S3:
        def upload_file(self, *args, **kwargs):
            pass

    run = Seed(_settings(tmp_path))
    run.ctx["runId"] = "r1"
    run.ctx["handles"] = {
        "pool": "p",
        "client": "c",
        "api": "https://api",
        "inputBucket": "in",
        "trackingTable": "t",
    }
    run._boto_cache.update({"cognito-idp": _Cognito(), "s3": _S3()})
    with pytest.raises(_Stop):
        run.phase_seed()
    operation, variables = calls[-1]
    assert variables["versionName"] == tut.EDITED_PROFILE != tmt.SCOPED_CONFIG_VERSION
    edit = json.loads(variables["customConfig"])
    assert edit == {"saveAsVersion": True, "notes": "terraform-upgrade-test r1"}


def test_verify_reads_the_edit_back_from_the_profile_the_seed_edited():
    import inspect

    source = inspect.getsource(tut.Run.phase_verify)
    assert '{"versionName": EDITED_PROFILE}' in source
    assert "SCOPED_CONFIG_VERSION" not in source


def test_verify_refuses_a_snapshot_with_no_recorded_bucket_roles(tmp_path):
    class Verify(_Recording):
        def new_handles(self):
            return {}

        def state(self):
            return {}

    run = Verify(_settings(tmp_path))
    run.ctx["handles"] = {}
    run.ctx["toVersion"] = "x"
    run._boto_cache["cloudformation"] = _Client(
        {"describe_stacks": {"Stacks": [{"Description": "x"}]}}
    )
    with pytest.raises(tut.PhaseFailed, match="no bucket roles"):
        run.phase_verify()


def test_verify_judges_with_the_upgrade_rules_and_the_recorded_roles():
    import inspect

    verify = inspect.getsource(tut.Run.phase_verify)
    assert "compare_bucket(" in verify and "tmt.compare_objects(" not in verify
    assert "judge=upgrade_item_change" in verify
    assert 'self.ctx["bucketRoles"]' in inspect.getsource(tut.Run.phase_snapshot_before)


# -- a bridge record whose only change is a per-run physical id ---------------
#
# A custom-resource handler that chooses no physical id gets the invocation's log
# stream name from cfnresponse, so the record changes on every Update. The rule is
# derived from the record's own id before the upgrade rather than from a list of
# names, so a handler that reports a stable id is still held to it.

LOG_STREAM_IDS = (
    "2026/12/13/[$LATEST]" + "0123456789abcdef" * 2,
    "2026/12/13/rv18tfup17-FccDatasetDeployerFunction-AbC123[$LATEST]"
    + "fedcba9876543210" * 2,
    "2026/12/13/[7]" + "a" * 32,
)


@pytest.mark.parametrize("stream", LOG_STREAM_IDS)
def test_a_log_stream_name_is_recognised_as_a_defaulted_id(stream):
    assert tut.LAMBDA_LOG_STREAM_NAME.fullmatch(stream)


@pytest.mark.parametrize(
    "stable",
    [
        "rv18tfup17-FccDatasetDeployment",
        "s3vectors://bucket/index",
        "rv18tfup17-ui-build:0b1c2d3e-0000-4000-8000-000000000000",
        "2026/12/13/[$LATEST]" + "0" * 31,
    ],
)
def test_a_chosen_id_is_not_a_defaulted_one(stable):
    assert not tut.LAMBDA_LOG_STREAM_NAME.fullmatch(stable)


def test_only_a_record_that_held_a_log_stream_name_qualifies():
    key = "state/s/{}.json"
    before = {
        key.format("Fcc"): LOG_STREAM_IDS[1],
        key.format("Stable"): "s-Stable",
        key.format("Same"): LOG_STREAM_IDS[0],
        key.format("Unread"): LOG_STREAM_IDS[2],
    }
    after = {
        key.format("Fcc"): "s-Fcc",
        key.format("Stable"): "s-Stable-2",
        key.format("Same"): LOG_STREAM_IDS[0],
        key.format("Unread"): None,
    }
    assert tut.defaulted_physical_id_keys(before, after) == [key.format("Fcc")]


def test_compare_bucket_accounts_for_a_defaulted_id_in_a_bridge_bucket_only():
    role, before, after = _bucket("cfn_bridge:root")
    key = "state/tfup/FccDatasetDeployment.json"
    before[key] = {"etag": '"1"', "size": 107}
    after[key] = {"etag": '"2"', "size": 52}

    assert tut.compare_bucket(role, before, after, _defaulted(before))["changed"] == [
        key
    ]
    cmp = tut.compare_bucket(role, before, after, [key, *_defaulted(before)])
    assert cmp["changed"] == []
    assert {"key": key, "kind": "changed", "rule": "bridge-defaulted-physical-id"} in (
        cmp["expectedRewrites"]
    )
    assert (
        key
        in tut.compare_bucket("configuration_bucket", before, after, [key])["changed"]
    )


# -- a record whose old id was crhelper's random one -------------------------
#
# Up to 0.6.18 the CodeBuild run resources reported crhelper's generated id,
# ``<stack>_<logical id>_<8 characters>``, which is new on every run. A record
# holding one may change; a stable id may not.


@pytest.mark.parametrize("lid", ["CodeBuildRun", "DockerBuildRun"])
def test_a_crhelper_generated_id_qualifies_and_a_stable_one_does_not(lid):
    key = f"state/rv18-PATTERNSTACK/{lid}.json"
    generated = f"rv18-PATTERNSTACK_{lid}_7UZV3D04"
    assert tut.crhelper_generated_id(key, generated)
    assert tut.defaulted_physical_id_keys(
        {key: generated}, {key: f"rv18-PATTERNSTACK_{lid}_Q2W3E4R5"}
    ) == [key]
    stable = f"rv18-PATTERNSTACK-{lid}"
    assert not tut.crhelper_generated_id(key, stable)
    assert tut.defaulted_physical_id_keys({key: stable}, {key: generated}) == []


@pytest.mark.parametrize(
    "key,physical_id",
    [
        # another resource's generated id
        ("state/s/CodeBuildRun.json", "s_DockerBuildRun_7UZV3D04"),
        # another stack's
        ("state/s/CodeBuildRun.json", "t_CodeBuildRun_7UZV3D04"),
        # the wrong suffix
        ("state/s/CodeBuildRun.json", "s_CodeBuildRun_7uzv3d04"),
        ("state/s/CodeBuildRun.json", "s_CodeBuildRun_7UZV3D0"),
        ("state/s/CodeBuildRun.json", "s_CodeBuildRun"),
        # not a bridge record
        ("terraform/cfn-resource-directory.json", "s_CodeBuildRun_7UZV3D04"),
    ],
)
def test_only_the_records_own_generated_id_is_recognised(key, physical_id):
    assert not tut.crhelper_generated_id(key, physical_id)


def test_the_build_runs_are_no_longer_accepted_by_name():
    """A changed record of either is now judged by its old id, not waved through."""
    assert not {"CodeBuildRun", "DockerBuildRun"} & tut.BRIDGE_PER_RUN_PHYSICAL_IDS
    role, before, after = _bucket("cfn_bridge:root")
    key = "state/tfup/CodeBuildRun.json"
    assert tut.compare_bucket(role, before, after)["changed"] == [key]
    assert tut.compare_bucket(role, before, after, [key])["changed"] == []


class _Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class _RecordStore:
    """An S3 client holding bridge records, recording which keys were read."""

    def __init__(self, ids):
        self.ids = ids
        self.read = []

    def get_object(self, Bucket, Key):
        self.read.append((Bucket, Key))
        if Key not in self.ids:
            raise KeyError(Key)
        return {"Body": _Body(json.dumps({"PhysicalResourceId": self.ids[Key]}))}


def test_the_run_reads_the_records_and_finds_the_defaulted_ones(tmp_path):
    run = tut.Run(_settings(tmp_path))
    run.ctx["bucketRoles"] = {"bridge": "cfn_bridge", "data": "output_bucket"}
    fcc, ui = "state/s/FccDatasetDeployment.json", "state/s/Stable.json"
    snap_before = {
        "buckets": {
            "bridge": {
                fcc: {"etag": '"1"', "size": 1},
                ui: {"etag": '"1"', "size": 1},
                "terraform/cfn-resource-directory.json": {"etag": '"1"', "size": 1},
            },
            "data": {"state/s/X.json": {"etag": '"1"', "size": 1}},
        }
    }
    store = _RecordStore({fcc: LOG_STREAM_IDS[0], ui: "s-Stable"})
    run._boto_cache["s3"] = store
    run.ctx["bridgeRecordIds"] = run.bridge_record_ids(snap_before)
    # Only bridge records, in bridge buckets, are read.
    assert run.ctx["bridgeRecordIds"] == {
        "bridge": {fcc: LOG_STREAM_IDS[0], ui: "s-Stable"}
    }

    snap_after = json.loads(json.dumps(snap_before))
    snap_after["buckets"]["bridge"][fcc]["etag"] = '"2"'
    snap_after["buckets"]["bridge"][ui]["etag"] = '"2"'
    store.ids = {fcc: "s-FccDatasetDeployment", ui: "s-Stable-new"}
    store.read = []
    assert run.defaulted_record_ids(snap_before, snap_after) == {"bridge": [fcc]}
    # After the upgrade it reads back only the records that changed.
    assert sorted(k for _b, k in store.read) == sorted([fcc, ui])


def test_a_snapshot_without_record_ids_accounts_for_no_defaulted_id(tmp_path):
    run = tut.Run(_settings(tmp_path))
    run.ctx["bucketRoles"] = {"bridge": "cfn_bridge"}
    key = "state/s/FccDatasetDeployment.json"
    before = {"buckets": {"bridge": {key: {"etag": '"1"', "size": 1}}}}
    after = {"buckets": {"bridge": {key: {"etag": '"2"', "size": 1}}}}
    run._boto_cache["s3"] = _RecordStore({})
    assert run.defaulted_record_ids(before, after) == {}


def test_verify_and_the_snapshot_use_the_record_ids():
    import inspect

    assert "self.defaulted_record_ids(" in inspect.getsource(tut.Run.phase_verify)
    assert 'self.ctx["bridgeRecordIds"]' in inspect.getsource(
        tut.Run.phase_snapshot_before
    )


def test_a_bridge_bucket_the_release_removes_is_retired_and_no_other():
    """The image release leaves the multi-document stack without a custom resource,
    so its module has no bridge and the bridge's bucket goes with it. That bucket is
    retired from the comparison; a data bucket or a bridge bucket still present is
    not, and a missing data bucket stays a finding."""
    roles = {
        "idp-multidoc-cfnbridge": "cfn_bridge",
        "idp-root-cfnbridge": "cfn_bridge",
        "idp-input": "input_bucket",
    }
    modules = {
        "idp-multidoc-cfnbridge": "module.idp.module.multidocdiscoverystack",
        "idp-root-cfnbridge": "module.idp",
        "idp-input": "module.idp",
    }
    after = _bucket_state(("cfn_bridge", "idp-root-cfnbridge"))
    retired = tut.retired_bridge_buckets(list(roles), roles, modules, after)
    assert retired == ["idp-multidoc-cfnbridge"]
    # The root module's bridge bucket is never retired, nor one no record places.
    assert tut.retired_bridge_buckets(list(roles), roles, modules, _bucket_state()) == [
        "idp-multidoc-cfnbridge"
    ]
    assert tut.retired_bridge_buckets(list(roles), roles, {}, after) == []


@pytest.mark.parametrize(
    "key,covered",
    [
        ("browserconfig.xml", True),
        ("index.html", True),
        ("features/pii-anonymizer/remoteEntry.js", False),
        ("assets/index-abc123.js", False),
    ],
)
def test_the_web_ui_deployer_may_rewrite_only_top_level_bundle_files(key, covered):
    rule = tut.upgrade_rewrite("web_ui_bucket", key, "changed", [])
    assert (rule is not None) == covered, rule


def test_a_replaced_nested_bridge_bucket_is_not_retired():
    """The pattern stack still has custom resources after the upgrade, so its bridge
    bucket being gone and another in its place is a replacement, not a retirement."""
    roles = {"idp-pattern-cfnbridge-old": "cfn_bridge"}
    modules = {"idp-pattern-cfnbridge-old": "module.idp.module.patternstack"}
    after = {
        "resources": [
            {
                "mode": "managed",
                "module": "module.idp.module.patternstack",
                "type": "aws_s3_bucket",
                "name": "cfn_bridge",
                "instances": [{"attributes": {"bucket": "idp-pattern-cfnbridge-new"}}],
            }
        ]
    }
    assert tut.retired_bridge_buckets(list(roles), roles, modules, after) == []


def _module_buckets(*rows):
    """A state holding ``(module, resource name, bucket)`` S3 buckets."""
    return {
        "resources": [
            {
                "mode": "managed",
                "module": module,
                "type": "aws_s3_bucket",
                "name": name,
                "instances": [{"attributes": {"bucket": bucket}}],
            }
            for module, name, bucket in rows
        ]
    }


#: The bridge and data buckets of a 0.6.17 deployment with workflows on, as its
#: state held them before the upgrade (measured on the workflows upgrade run):
#: the workflows stack is a counted module, the multi-document stack is not.
BEFORE_0617 = _module_buckets(
    ("module.idp", "cfn_bridge", "wf-cfnbridge"),
    ("module.idp", "engine_artifact_bucket", "wf-engineartifactbucket"),
    ("module.idp", "input_bucket", "wf-inputbucket"),
    ("module.idp.module.documentkb[0]", "cfn_bridge", "wf-documentk-cfnbridge"),
    (
        "module.idp.module.multidocdiscoverystack",
        "cfn_bridge",
        "wf-multidocd-cfnbridge",
    ),
    ("module.idp.module.patternstack", "cfn_bridge", "wf-patternst-cfnbridge"),
    ("module.idp.module.workflowsstack[0]", "cfn_bridge", "wf-workflows-cfnbridge"),
)
#: After the upgrade: the multi-document and workflows stacks have no custom
#: resource left, so no bridge, and the engine's artifact bucket was deleted (the
#: documented --terraform-allow-replace-stateful step).
AFTER_0617 = _module_buckets(
    ("module.idp", "cfn_bridge", "wf-cfnbridge"),
    ("module.idp", "input_bucket", "wf-inputbucket"),
    ("module.idp.module.documentkb[0]", "cfn_bridge", "wf-documentk-cfnbridge"),
    ("module.idp.module.patternstack", "cfn_bridge", "wf-patternst-cfnbridge"),
)


def test_a_0617_deployments_retired_nested_bridges_are_recognised():
    """Both nested stacks' bridge buckets, the counted module's included, are
    retired; the root, knowledge base and pattern bridges are kept, and the
    deleted artifact bucket, which is no bridge, is not retired."""
    roles = tut.bucket_roles(BEFORE_0617)
    modules = tut.bucket_modules(BEFORE_0617)
    assert tut.retired_bridge_buckets(list(roles), roles, modules, AFTER_0617) == [
        "wf-multidocd-cfnbridge",
        "wf-workflows-cfnbridge",
    ]


def test_a_bucket_the_upgrade_deleted_is_not_listed_again():
    """Verify used to list every non-retired snapshotted bucket after the upgrade,
    so a deleted one ended it with NoSuchBucket before any finding was reported.
    It is now left to the identity check and the data comparison."""
    roles = tut.bucket_roles(BEFORE_0617)
    retired = ["wf-multidocd-cfnbridge", "wf-workflows-cfnbridge"]
    assert tut.buckets_to_read_after(sorted(roles), retired, AFTER_0617) == [
        "wf-cfnbridge",
        "wf-documentk-cfnbridge",
        "wf-inputbucket",
        "wf-patternst-cfnbridge",
    ]


def test_verify_reads_again_only_the_buckets_the_upgraded_state_holds():
    import inspect

    source = inspect.getsource(tut.Run.phase_verify)
    assert "buckets_to_read_after(" in source


# -- the web UI deployment re-encrypting earlier assets, and RequireLambdaHook --
#
# Upgrading 0.6.18 to a release that encrypts the web UI bucket with the
# deployment's key re-encrypts every earlier asset in place (new ETag, same size),
# and every save of a Config row writes RequireLambdaHook, which 0.6.18's rows
# never had.

_KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"
#: Named the way the web UI deployer (src/lambda/webui_deployer) names it.
MARKER_NAME = "assets/.encrypted-" + hashlib.sha256(_KEY_ARN.encode()).hexdigest()[:16]


def test_the_marker_pattern_matches_the_name_the_deployer_writes():
    """Read the web UI deployer's own marker naming, so a rename of the marker fails
    here instead of silently disabling the rule."""
    source = (
        Path(__file__).resolve().parents[3] / "src/lambda/webui_deployer/index.py"
    ).read_text()
    assert 'ENCRYPTION_MARKER_PREFIX = "assets/.encrypted-"' in source
    assert "hashlib.sha256(kms_key_arn.encode()).hexdigest()[:16]" in source
    assert tut.WEB_UI_REENCRYPTION_MARKER.fullmatch(MARKER_NAME)
    assert not tut.UPGRADE_REWRITES[
        [r.name for r in tut.UPGRADE_REWRITES].index("web-ui-asset-reencrypted")
    ].pattern.fullmatch(MARKER_NAME), "the marker itself is not an asset"


def test_a_reencrypted_web_ui_asset_is_expected_and_a_resized_one_is_reported():
    before = {
        "assets/index-abc.js": {"etag": '"1"', "size": 100},
        "assets/index-def.css": {"etag": '"3"', "size": 40},
    }
    after = {
        "assets/index-abc.js": {"etag": '"2"', "size": 100},
        "assets/index-def.css": {"etag": '"4"', "size": 41},
        MARKER_NAME: {"etag": '"5"', "size": 0},
    }
    cmp = tut.compare_bucket("web_ui_bucket", before, after)
    assert cmp["changed"] == ["assets/index-def.css"], "a resize is no re-encryption"
    assert {
        "key": "assets/index-abc.js",
        "kind": "changed",
        "rule": "web-ui-asset-reencrypted",
    } in cmp["expectedRewrites"]


def test_reencryption_is_only_expected_under_assets_in_the_web_ui_bucket():
    marker = MARKER_NAME
    for role, key in (
        ("web_ui_bucket", "extensions/x/bundle.js"),
        ("configuration_bucket", "assets/a.js"),
    ):
        before = {key: {"etag": '"1"', "size": 5}}
        after = {key: {"etag": '"2"', "size": 5}, marker: {"etag": '"9"', "size": 0}}
        assert tut.compare_bucket(role, before, after)["changed"] == [key]


def test_without_the_marker_a_same_size_asset_change_is_still_reported():
    """No re-encryption pass ran, so a same-name asset with new bytes of the same
    length is what corruption looks like, and it stays a finding."""
    before = {"assets/index-abc.js": {"etag": '"1"', "size": 100}}
    after = {"assets/index-abc.js": {"etag": '"2"', "size": 100}}
    assert tut.compare_bucket("web_ui_bucket", before, after)["changed"] == [
        "assets/index-abc.js"
    ]


def test_a_marker_already_there_before_the_upgrade_accounts_for_nothing():
    marker = MARKER_NAME
    before = {
        "assets/index-abc.js": {"etag": '"1"', "size": 100},
        marker: {"etag": '"9"', "size": 0},
    }
    after = {
        "assets/index-abc.js": {"etag": '"2"', "size": 100},
        marker: {"etag": '"9"', "size": 0},
    }
    assert tut.compare_bucket("web_ui_bucket", before, after)["changed"] == [
        "assets/index-abc.js"
    ]


def test_a_stack_save_may_add_require_lambda_hook():
    before, after = _rows()["Config#default"]
    after["RequireLambdaHook"] = {"BOOL": False}
    assert tut.upgrade_item_change("configuration", before, after)


def test_a_custom_profile_gaining_require_lambda_hook_must_still_keep_its_settings():
    """The new attribute is allowed, but a custom profile is still held to keeping
    every setting it had, which is what protects a user's own edits."""
    kept = _custom_row({"classification": {"model": "m"}})
    saved = dict(
        _custom_row({"classification": {"model": "m"}}),
        RequireLambdaHook={"BOOL": False},
    )
    assert tut.upgrade_item_change("configuration", kept, saved)
    lost = dict(_custom_row({}), RequireLambdaHook={"BOOL": False})
    assert not tut.upgrade_item_change("configuration", kept, lost)


def test_the_static_files_come_from_the_ui_source_and_exclude_the_entry_page():
    public = Path(__file__).resolve().parents[3] / "src" / "ui" / "public"
    expected = {
        str(p.relative_to(public))
        for p in public.rglob("*")
        if p.is_file() and p.name != "index.html"
    }
    assert expected, "src/ui/public holds no static files, so the rule is vacuous"
    assert set(tut.WEB_UI_STATIC_FILES) == expected


def test_a_rewritten_static_file_is_expected_and_an_unknown_root_file_is_reported():
    static = sorted(tut.WEB_UI_STATIC_FILES)[0]
    before = {
        static: {"etag": '"1"', "size": 10},
        "unexpected.js": {"etag": '"3"', "size": 10},
    }
    after = {
        static: {"etag": '"2"', "size": 10},
        "unexpected.js": {"etag": '"4"', "size": 10},
    }
    cmp = tut.compare_bucket("web_ui_bucket", before, after)
    assert cmp["changed"] == ["unexpected.js"]
    assert {"key": static, "kind": "changed", "rule": "web-ui-static-file"} in cmp[
        "expectedRewrites"
    ]


def test_static_file_names_are_only_expected_in_the_web_ui_bucket():
    static = sorted(tut.WEB_UI_STATIC_FILES)[0]
    before = {static: {"etag": '"1"', "size": 10}}
    after = {static: {"etag": '"2"', "size": 10}}
    assert tut.compare_bucket("configuration_bucket", before, after)["changed"] == [
        static
    ]


def test_a_failed_review_routing_switch_off_reports_its_log_tail(tmp_path, monkeypatch):
    run = tut.Run(_settings(tmp_path))

    def idp_cli(*args, log, check=True, **kw):
        (run.work / "logs" / log).write_text("Error: configuration refused\n")
        return 1, ""

    monkeypatch.setattr(run, "idp_cli", idp_cli)
    with pytest.raises(tmt.PhaseFailed) as failed:
        run.switch_off_review_routing("review-routing-off.log")
    assert str(failed.value).endswith("Error: configuration refused")


# -- 0.7.0 -> 0.7.1: the image generation record and the web UI re-upload -----
#
# The fixture is the root bridge bucket and the web UI bucket of a live
# 0.7.0 -> 0.7.1 run, whose verify phase reported exactly the two kinds of change
# below and nothing else in either bucket. The bucket names are dropped and the
# deployment name is shortened. The run recorded ImageBootstrap's id before the
# upgrade, not after it (the deployment was torn down), so the id after is a
# stand-in of the same shape: the record's size did not change.

FIXTURE_0710 = json.loads(
    (
        Path(__file__).parent / "fixtures" / "terraform_upgrade_0710_verify.json"
    ).read_text()
)
IMAGE_RECORD = "state/tfup/ImageBootstrap.json"
IMAGE_IDS = [FIXTURE_0710["imageBootstrapIdBefore"], "images-" + "0123456789abcdef"]


def _bucket_0710(label):
    entry = FIXTURE_0710["buckets"][label]
    return (
        entry["role"],
        json.loads(json.dumps(entry["before"])),
        json.loads(json.dumps(entry["after"])),
    )


def test_the_0710_run_reported_what_the_new_rules_account_for():
    """Non-vacuity: without the rules the fixture holds the run's two findings."""
    bridge = tmt.compare_objects(*_bucket_0710("cfn_bridge:root")[1:])
    web = tmt.compare_objects(*_bucket_0710("web_ui_bucket")[1:])
    assert IMAGE_RECORD in bridge["changed"]
    assert {
        ".idp-webui-manifest.json",
        "webui-manifest.json",
        "runtime-config.json",
        "assets/pdf.worker-BgryrOlp.mjs",
    } <= set(web["changed"])
    _role, before, after = _bucket_0710("web_ui_bucket")
    # The re-encryption marker was there before, so that rule does not apply.
    assert not [
        k for k in after if k not in before and tut.WEB_UI_REENCRYPTION_MARKER.match(k)
    ]


def test_the_0710_runs_bridge_bucket_is_accounted_for_with_the_generation_ids():
    role, before, after = _bucket_0710("cfn_bridge:root")
    cmp = tut.compare_bucket(role, before, after, (), {IMAGE_RECORD: IMAGE_IDS})
    assert (cmp["missing"], cmp["changed"]) == ([], [])
    assert {
        "key": IMAGE_RECORD,
        "kind": "changed",
        "rule": "bridge-image-bootstrap-generation",
    } in cmp["expectedRewrites"]


def test_the_0710_runs_web_ui_bucket_is_accounted_for():
    role, before, after = _bucket_0710("web_ui_bucket")
    cmp = tut.compare_bucket(role, before, after)
    assert (cmp["missing"], cmp["changed"]) == ([], [])
    rules = {e["key"]: e["rule"] for e in cmp["expectedRewrites"]}
    assert rules[".idp-webui-manifest.json"] == "web-ui-deployment-record"
    assert rules["webui-manifest.json"] == "web-ui-bundle-manifest"
    assert rules["runtime-config.json"] == "web-ui-runtime-config"
    assert rules["assets/all.en-GB-CIY-xvRn.js"] == "web-ui-hashed-asset-reuploaded"
    assert rules["index.html"] == "web-ui-entry-page"


@pytest.mark.parametrize(
    "ids",
    [
        None,  # no id recorded
        [None, "images-0123456789abcdef"],  # the record could not be read before
        ["images-d4e128d8d7d36d18", None],  # or after
        ["images-d4e128d8d7d36d18", "tfup-ImageBootstrap"],  # not a generation id
        ["tfup-ImageBootstrap", "images-0123456789abcdef"],
        ["images-d4e128d8d7d36d18", "images-0123456789ABCDEF"],  # not lowercase hex
        ["images-d4e128d8d7d36d18", "images-0123456789abcde"],  # 15 hex
    ],
)
def test_the_image_record_is_reported_unless_both_ids_are_generation_ids(ids):
    role, before, after = _bucket_0710("cfn_bridge:root")
    record_ids = {} if ids is None else {IMAGE_RECORD: ids}
    assert tut.compare_bucket(role, before, after, (), record_ids)["changed"] == [
        IMAGE_RECORD
    ]


@pytest.mark.parametrize(
    "key",
    [
        "state/tfup/WebUIDeployment.json",  # another record in the same stack
        "state/tfup/ImageBootstrapPreflight.json",  # a name that starts the same
        "state/tfup/x/ImageBootstrap.json",  # not a bridge record
        "terraform/ImageBootstrap.json",
    ],
)
def test_another_key_holding_generation_ids_is_still_reported(key):
    role, before, after = _bucket_0710("cfn_bridge:root")
    before[key] = {"etag": '"1"', "size": 49}
    after[key] = {"etag": '"2"', "size": 49}
    cmp = tut.compare_bucket(
        role, before, after, (), {IMAGE_RECORD: IMAGE_IDS, key: IMAGE_IDS}
    )
    assert cmp["changed"] == [key]


def test_the_image_rule_reaches_only_a_bridge_bucket():
    role, before, after = _bucket_0710("cfn_bridge:root")
    assert role == "cfn_bridge"
    for other in ("configuration_bucket", "web_ui_bucket", "unknown"):
        cmp = tut.compare_bucket(other, before, after, (), {IMAGE_RECORD: IMAGE_IDS})
        assert IMAGE_RECORD in cmp["changed"]


def test_a_hashed_asset_that_changed_size_is_reported():
    role, before, after = _bucket_0710("web_ui_bucket")
    key = "assets/pdf.worker-BgryrOlp.mjs"
    after[key]["size"] += 1
    assert tut.compare_bucket(role, before, after)["changed"] == [key]


def test_a_rewritten_hashed_asset_is_reported_when_the_deployment_did_not_run():
    role, before, after = _bucket_0710("web_ui_bucket")
    after[tut.WEB_UI_DEPLOYMENT_RECORD] = dict(before[tut.WEB_UI_DEPLOYMENT_RECORD])
    cmp = tut.compare_bucket(role, before, after)
    assert "assets/pdf.worker-BgryrOlp.mjs" in cmp["changed"]
    # The files the deployment writes on every run are reported too.
    assert {"runtime-config.json", "webui-manifest.json"} <= set(cmp["changed"])
    # A record removed by the upgrade does not count as a deployment either.
    del after[tut.WEB_UI_DEPLOYMENT_RECORD]
    cmp = tut.compare_bucket(role, before, after)
    assert "assets/pdf.worker-BgryrOlp.mjs" in cmp["changed"]


@pytest.mark.parametrize(
    "key",
    [
        "assets/vendor.js",  # no content hash in the name
        "assets/main-1234567.js",  # seven characters, not eight
        "assets/sub/main-12345678.js",  # not at the top of assets/
        "main-12345678.js",  # not under assets/
        "monaco/latest/vs/loader.js",  # not under an editor version
        "monaco/vs/loader.js",
    ],
)
def test_a_same_size_rewrite_of_a_file_that_is_not_a_hashed_asset_is_reported(key):
    role, before, after = _bucket_0710("web_ui_bucket")
    before[key] = {"etag": '"1"', "size": 10}
    after[key] = {"etag": '"2"', "size": 10}
    assert tut.compare_bucket(role, before, after)["changed"] == [key]


def test_the_web_ui_rules_reach_only_the_web_ui_bucket():
    _role, before, after = _bucket_0710("web_ui_bucket")
    changed = tut.compare_bucket("output_bucket", before, after)["changed"]
    assert {
        ".idp-webui-manifest.json",
        "webui-manifest.json",
        "runtime-config.json",
        "assets/pdf.worker-BgryrOlp.mjs",
    } <= set(changed)


def test_the_run_pairs_each_changed_records_ids(tmp_path):
    run = tut.Run(_settings(tmp_path))
    run.ctx["bucketRoles"] = {"bridge": "cfn_bridge"}
    snap_before = {
        "buckets": {
            "bridge": {
                IMAGE_RECORD: {"etag": '"1"', "size": 49},
                "state/tfup/Stable.json": {"etag": '"1"', "size": 1},
            }
        }
    }
    store = _RecordStore({IMAGE_RECORD: IMAGE_IDS[0], "state/tfup/Stable.json": "s"})
    run._boto_cache["s3"] = store
    run.ctx["bridgeRecordIds"] = run.bridge_record_ids(snap_before)
    snap_after = json.loads(json.dumps(snap_before))
    snap_after["buckets"]["bridge"][IMAGE_RECORD]["etag"] = '"2"'
    store.ids = {IMAGE_RECORD: IMAGE_IDS[1], "state/tfup/Stable.json": "s"}
    store.read = []
    assert run.changed_record_ids(snap_before, snap_after) == {
        "bridge": {IMAGE_RECORD: IMAGE_IDS}
    }
    assert [k for _b, k in store.read] == [IMAGE_RECORD]


def test_verify_passes_the_record_ids_to_the_comparison():
    import inspect

    source = inspect.getsource(tut.Run.phase_verify)
    assert "self.changed_record_ids(" in source
    assert "record_ids.get(bucket)" in source


# -- the next release: both ship the same editor version ----------------------
#
# 0.7.1 is the release that added the Monaco editor and the third-party notice, so
# in the recorded run both are added keys, which are not judged. An upgrade from
# 0.7.1 to a release with the same editor version re-uploads every one of them.
# The case is the recorded run's state after the upgrade, uploaded again in full.


def _next_release_upload():
    """Every key written again with a new ETag, except the re-encryption marker:
    the deployment skips the pass, and so the marker, once it exists."""
    _role, _before, after_0710 = _bucket_0710("web_ui_bucket")
    before = json.loads(json.dumps(after_0710))
    after = {
        k: dict(v)
        if tut.WEB_UI_REENCRYPTION_MARKER.fullmatch(k)
        else {"etag": '"new-' + k + '"', "size": v["size"]}
        for k, v in before.items()
    }
    return before, after


def test_a_full_re_upload_of_the_same_editor_version_is_accounted_for():
    before, after = _next_release_upload()
    assert any(k.startswith("monaco/0.55.1/") for k in before)
    assert tut.WEB_UI_NOTICE_FILE in before
    cmp = tut.compare_bucket("web_ui_bucket", before, after)
    assert (cmp["missing"], cmp["changed"]) == ([], [])
    rules = {e["key"]: e["rule"] for e in cmp["expectedRewrites"]}
    assert rules["monaco/0.55.1/vs/loader.js"] == "web-ui-editor-file-reuploaded"
    assert rules[tut.WEB_UI_NOTICE_FILE] == "web-ui-notice-file"


def test_a_resized_editor_file_is_reported():
    before, after = _next_release_upload()
    after["monaco/0.55.1/vs/loader.js"]["size"] += 1
    cmp = tut.compare_bucket("web_ui_bucket", before, after)
    assert cmp["changed"] == ["monaco/0.55.1/vs/loader.js"]


def test_the_re_upload_is_reported_when_the_deployment_did_not_run():
    before, after = _next_release_upload()
    after[tut.WEB_UI_DEPLOYMENT_RECORD] = dict(before[tut.WEB_UI_DEPLOYMENT_RECORD])
    changed = set(tut.compare_bucket("web_ui_bucket", before, after)["changed"])
    assert {
        "monaco/0.55.1/vs/loader.js",
        tut.WEB_UI_NOTICE_FILE,
        "runtime-config.json",
        "webui-manifest.json",
        "assets/pdf.worker-BgryrOlp.mjs",
    } <= changed
