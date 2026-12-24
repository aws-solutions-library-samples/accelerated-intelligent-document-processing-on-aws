# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared fixtures for the ``idp_sdk`` unit suite.

The fixtures here exist for one reason: **CI has neither AWS credentials nor a
region, and a developer machine has both.** A test that builds a boto3 client at
run time therefore passes locally and fails in CI with `NoRegionError`, and the
repository's hermeticity gate does not catch it — that gate only checks that a
suite *collects* without a region, which happens long before any client is
constructed.

`aws_credentials` pins a region and dummy static credentials for the duration of
one test, and also neutralises the ambient profile and config files so a
developer's real `~/.aws` cannot be consulted. Request it from any test that
constructs a boto3 client or resource, whether or not the call is wrapped in
`moto.mock_aws`: moto needs the credentials to be present, and code that builds a
client *outside* a moto context needs the region.

The fixture is deliberately **not** autouse. Several files in this suite predate
it and define an equivalent fixture of their own, and an autouse fixture here
would silently change the environment every existing test in the directory runs
under.
"""

import sys

# Imported for its side effect: this binds the real distribution in
# `sys.modules` before any test can stub it, which is what makes the snapshot
# below able to restore it. See `restore_stubbed_top_level_modules`.
import boto3  # noqa: F401
import pytest

# The region every fixture below pins. us-east-1 is the one region for which S3
# rejects a `CreateBucketConfiguration`, so tests that create buckets should use
# `us-west-2` (or the `aws_region` value) and pass the location constraint.
AWS_TEST_REGION = "us-east-1"

# Modules in this suite that a test replaces in `sys.modules` wholesale, so the
# replacement can be undone. See `restore_stubbed_top_level_modules` below.
_STUBBABLE_MODULES = ("boto3", "cfnresponse")
# `cfnresponse` exists only inside a Lambda runtime, so it is legitimately absent
# here; `_ABSENT` records that so the restore removes the stub rather than
# installing it permanently.
_ABSENT = object()
_REAL_MODULES = {name: sys.modules.get(name, _ABSENT) for name in _STUBBABLE_MODULES}


@pytest.fixture(autouse=True)
def restore_stubbed_top_level_modules():
    """Undo a test's wholesale replacement of `boto3` in `sys.modules`.

    `test_webui_oauth_urls_handler.py` (now src/lambda/webui_client_oauth_urls/test_index.py) execed an inline CloudFormation handler
    outside Lambda, and to do that it assigns a `types.ModuleType` stub over
    `sys.modules["boto3"]` (and `["cfnresponse"]`) without restoring either. The
    stub has no `DEFAULT_SESSION`, which is precisely the attribute
    `moto.mock_aws.start()` patches, so **every** later `mock_aws` test in the
    same process fails with `AttributeError: <module 'boto3'> does not have the
    attribute 'DEFAULT_SESSION'` — a message that names moto and says nothing
    about the cause.

    Nothing surfaces today only because `test_webui_*` happens to sort last in
    this directory, so no moto test follows it. That is an ordering accident, not
    a property: it breaks under `-p randomly`, under a hand-picked selection, or
    as soon as a file sorting after `test_w` uses moto. Restoring the real module
    after every test makes the ordering irrelevant.

    Restoring *after* the test is safe for the leaking test itself: the handler
    module it builds captures the stub at `exec` time and keeps its own
    reference, so putting the real `boto3` back once the test has finished
    affects nothing it still depends on.
    """
    yield
    for name, module in _REAL_MODULES.items():
        if sys.modules.get(name, _ABSENT) is module:
            continue
        if module is _ABSENT:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


@pytest.fixture
def aws_credentials(monkeypatch):
    """Pin a region and dummy credentials, and detach from any real AWS config.

    A failure of a test that forgot this fixture looks like `NoRegionError` or
    `NoCredentialsError` in CI only, so the fixture is the difference between a
    suite that means the same thing in both places and one that does not.
    """
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", AWS_TEST_REGION)
    monkeypatch.setenv("AWS_REGION", AWS_TEST_REGION)
    # A developer machine has a populated ~/.aws; CI does not. Point both files at
    # os.devnull so the two environments resolve identically.
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/dev/null")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    return AWS_TEST_REGION


@pytest.fixture
def aws_region():
    """The region `aws_credentials` pins, for tests that must name it."""
    return AWS_TEST_REGION


RESOLVER_FUNCTION_ARN = (
    "arn:aws:lambda:us-east-1:111122223333:function:idp-ApiResolverFunction"
)


class _ResolverStack:
    """The nested API resolver stack's outputs, as ``invoke_api_resolver`` reads them.

    ``outputs`` maps (nested stack pattern, output key) to a value; ``lookups``
    records every (stack, pattern, output key) asked for. ``function_arn`` is the
    function the ``api_resolver`` fixture answers for.
    """

    function_arn = RESOLVER_FUNCTION_ARN

    def __init__(self):
        self.outputs: dict = {}
        self.lookups: list = []

    def has(self, output_key, pattern="apiresolver"):
        """Give the stack the output, holding the resolver function's ARN."""
        self.outputs[(pattern, output_key)] = self.function_arn

    def stack_info_class(self):
        owner = self

        class FakeStackInfo:
            """The nested-stack output lookup, and nothing else of ``StackInfo``."""

            def __init__(self, stack_name, region=None):
                self.stack_name = stack_name
                self.region = region

            def contract_values(self, names, min_revision=3, optional=()):
                """A host that publishes no Parameter Store contract, so the
                outputs are read from the stack (``get_nested_stack_output``)."""
                return None

            def get_nested_stack_output(self, nested_stack_pattern, output_key):
                owner.lookups.append(
                    (self.stack_name, nested_stack_pattern, output_key)
                )
                try:
                    return owner.outputs[(nested_stack_pattern, output_key)]
                except KeyError:
                    raise ValueError(
                        f"Output '{output_key}' not found in nested stack matching "
                        f"'{nested_stack_pattern}'"
                    ) from None

        return FakeStackInfo


class _ApiResolver:
    """An API resolver function as the SDK sees it: queued answers to ``Invoke``.

    A real botocore Lambda client behind a ``Stubber``, so an ``Invoke`` parameter
    the service does not have fails the test, and each expected request is
    compared with the one the SDK sends.
    """

    def __init__(self, monkeypatch, function_arn):
        from botocore.stub import Stubber

        from idp_sdk._core import resolver_invoke

        self.function_arn = function_arn
        self.client = boto3.client("lambda", region_name=AWS_TEST_REGION)
        self.stubber = Stubber(self.client)
        self.stubber.activate()
        self.regions: list = []
        monkeypatch.setattr(resolver_invoke, "_lambda_client", self._client)

    def _client(self, region):
        self.regions.append(region)
        return self.client

    def respond(self, expected_payload, body, function_error=""):
        import io
        import json

        from botocore.response import StreamingBody

        data = json.dumps(body).encode()
        response = {
            "StatusCode": 200,
            "Payload": StreamingBody(io.BytesIO(data), len(data)),
        }
        if function_error:
            response["FunctionError"] = function_error
        self.stubber.add_response(
            "invoke",
            response,
            {
                "FunctionName": self.function_arn,
                "InvocationType": "RequestResponse",
                "Payload": json.dumps(expected_payload),
            },
        )

    def answers(self, field, arguments, body):
        self.respond({"info": {"fieldName": field}, "arguments": arguments}, body)

    def raises(self, field, arguments, error_type, message):
        self.respond(
            {"info": {"fieldName": field}, "arguments": arguments},
            {"errorType": error_type, "errorMessage": message},
            function_error="Unhandled",
        )

    def done(self):
        self.stubber.assert_no_pending_responses()


@pytest.fixture
def resolver_stack(monkeypatch, aws_credentials):
    """The stack an SDK call looks its resolver function up in (no outputs yet)."""
    from idp_sdk._core import resolver_invoke

    stack = _ResolverStack()
    resolver_invoke.forget_stack_lookups()
    monkeypatch.setattr(resolver_invoke, "StackInfo", stack.stack_info_class())
    yield stack
    resolver_invoke.forget_stack_lookups()


@pytest.fixture
def api_resolver(monkeypatch, resolver_stack):
    """The resolver function behind ``RESOLVER_FUNCTION_ARN``, answering in order."""
    return _ApiResolver(monkeypatch, RESOLVER_FUNCTION_ARN)


# --------------------------------------------------------------------------- #
# The root template as the transforms receive it
# --------------------------------------------------------------------------- #


def _stand_in(token: str) -> str:
    """A lint-valid value for a publish token other than an image digest."""
    return token.strip("<>").lower().replace("_", "-")


def fake_image_digest(key: str) -> str:
    """A distinct, well-formed manifest digest per image key."""
    import hashlib

    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()


@pytest.fixture(scope="session")
def stamped_main_template(tmp_path_factory):
    """``template.yaml`` as ``idp-main.yaml`` reaches the transforms.

    The publisher stamps every ``<IMAGE_DIGEST:key>`` with the image's digest and
    substitutes every other publish token before the transforms run, and ``sam
    package`` writes the intrinsics in long form, which is all the transforms'
    ``yaml.safe_load`` can read. This writes the same thing: a fake digest per
    image key (:func:`fake_image_digest`), a stand-in for every other token, long
    form. Returns the file's path.
    """
    from pathlib import Path

    import yaml

    from idp_sdk._core import image_publish

    cfnlint_decode = pytest.importorskip("cfnlint.decode.cfn_yaml")
    repo = Path(__file__).resolve().parents[4]
    text = (repo / "template.yaml").read_text(encoding="utf-8")
    keys = set(image_publish.DIGEST_TOKEN.findall(text))
    assert keys, "template.yaml names no image digest token"
    text, _ = image_publish.stamp_image_digests(
        text, {key: fake_image_digest(key) for key in keys}
    )
    text = image_publish.UNRESOLVED_TOKEN.sub(lambda m: _stand_in(m.group(0)), text)
    assert image_publish.unresolved_tokens(text) == []

    work = tmp_path_factory.mktemp("stamped-main")
    short_form = work / "template.yaml"
    short_form.write_text(text, encoding="utf-8")

    def plain(node):
        if isinstance(node, dict):
            return {str(k): plain(v) for k, v in node.items()}
        if isinstance(node, list):
            return [plain(v) for v in node]
        if isinstance(node, str):
            return str(node)
        return node

    loaded = cfnlint_decode.load(str(short_form))
    template = plain(loaded[0] if isinstance(loaded, tuple) else loaded)
    long_form = work / "idp-main.yaml"
    long_form.write_text(yaml.safe_dump(template), encoding="utf-8")
    return long_form


@pytest.fixture(scope="session")
def transformed_variant(stamped_main_template, tmp_path_factory):
    """``variant -> (output template, output text)``, made by each transformer's
    file entry point (``transform``, what the publisher calls) from
    :func:`stamped_main_template`. Each variant is made once per session."""
    import yaml

    from idp_sdk._core import template_transform as tt

    made = {}
    work = tmp_path_factory.mktemp("transformed")

    def get(variant):
        if variant not in made:
            out = work / f"idp-{variant}.yaml"
            if variant == "govcloud":
                ok = tt.GovCloudTemplateTransformer().transform(
                    str(stamped_main_template), str(out)
                )
            else:
                ok = tt.HeadlessTemplateTransformer().transform(
                    str(stamped_main_template),
                    str(out),
                    update_govcloud_config=variant == "headless-govcloud-config",
                )
            assert ok, f"the {variant} transform failed its own validation"
            text = out.read_text(encoding="utf-8")
            made[variant] = (yaml.safe_load(text), text)
        return made[variant]

    return get
