"""The safety tripwire for the CloudFormation YAML loaders listed in `_LOADERS`.

Each one derives from `yaml.CSafeLoader` where PyYAML has libyaml and from
`yaml.SafeLoader` otherwise. Both build plain data only, and each registers a
multi-constructor for `!`-prefixed intrinsics. That is safe — `python/object`,
`python/name` and `python/object/apply` are never registered, so a document
cannot instantiate an object or import a module — but nothing *enforced* it.

Until recently the enforcement was accidental: the `yaml.load(..., Loader=...)`
call shape made Bandit B506 and ACAT fire on these files, so a base-class change
would at least have drawn a scanner's attention. Those call shapes are now gone
(they were false positives that had to be hand-triaged on every scan), which
removes the accidental tripwire — so this file is the deliberate one.

The failure mode it guards is concrete and tempting: a developer hits
`could not determine a constructor for the tag '!Foo'` while parsing a template
and "fixes" it by changing `yaml.SafeLoader` to `yaml.Loader`. In
`validate_service_role_permissions.py` — which takes a template path as a CLI
argument and runs in CI — that single word is a real remote-code-execution
primitive. These tests fail if anyone does it.
"""

import importlib
import sys
from pathlib import Path

import pytest
import yaml

# conftest.py puts scripts/sdlc and this directory on sys.path, but not scripts/tests.
_GATES_DIR = str(Path(__file__).resolve().parents[2] / "tests")
if _GATES_DIR not in sys.path:
    sys.path.append(_GATES_DIR)

# The base classes that build plain data only. `yaml.CSafeLoader` is not a subclass of
# `yaml.SafeLoader`. Both derive from `SafeConstructor`, but so does the unsafe
# `yaml.Loader`, so that class cannot tell them apart.
_SAFE_BASES = (yaml.SafeLoader, getattr(yaml, "CSafeLoader", yaml.SafeLoader))

# A genuine RCE payload: under yaml.Loader/FullLoader/UnsafeLoader this imports
# os and calls it. `true` is chosen so a regression is visible via the assertions
# rather than by damaging the checkout.
_PAYLOAD = "a: !!python/object/apply:os.system ['true']"

# (module, loader attribute) for every CFN loader in the SDLC harness, and for the
# shared loader of the gates in scripts/tests.
_LOADERS = [
    ("validate_service_role_permissions", "CFNLoader"),
    # The same module's second loader, which PRESERVES intrinsic operand text so
    # the hardening checks can see a `!Sub` ARN. It must satisfy exactly the same
    # safety properties as the collapse-to-None one: preserving more of the
    # document is only acceptable while every value it yields is plain data.
    ("validate_service_role_permissions", "PatternCFNLoader"),
    ("test_iam_trust_policy_partitions", "CfnLoader"),
    # The ConfigSchema sweeps (sibling `order` uniqueness, and the IDPConfig <->
    # UI-schema parity gate that reuses this loader) parse both full templates.
    ("test_config_schema_order", "_CfnSafeLoader"),
    # The CodeBuild Cognito grant sweep, which parses the SDLC pipeline template
    # to read the RBAC test role's `Action` lists.
    ("test_codebuild_cognito_grants", "CfnLoader"),
    # scripts/sdlc/edge_sweep.py parses the main template with this one too.
    ("gate_premises", "CfnLoader"),
]


def _loader(module_name: str, attr: str):
    return getattr(importlib.import_module(module_name), attr)


@pytest.mark.parametrize(("module_name", "attr"), _LOADERS)
def test_loader_subclasses_safeloader(module_name, attr):
    loader_cls = _loader(module_name, attr)
    assert issubclass(loader_cls, _SAFE_BASES), (
        f"{module_name}.{attr} no longer derives from a safe YAML loader — it can "
        "construct arbitrary Python objects from any template it parses"
    )


@pytest.mark.skipif(
    not hasattr(yaml, "CSafeLoader"), reason="PyYAML was built without libyaml"
)
@pytest.mark.parametrize(("module_name", "attr"), _LOADERS)
def test_loader_uses_the_c_parser_when_pyyaml_has_one(module_name, attr):
    """Speed, not safety: parsing in pure Python made these tests several times slower.

    `scripts/tests/test_c_yaml_loader_safety.py` requires the same base of every loader
    under `scripts/`, from the source; this checks the classes as imported.
    """
    assert issubclass(_loader(module_name, attr), yaml.CSafeLoader), (
        f"{module_name}.{attr} should derive from "
        'getattr(yaml, "CSafeLoader", yaml.SafeLoader)'
    )


@pytest.mark.parametrize(("module_name", "attr"), _LOADERS)
def test_loader_does_not_register_python_object_constructors(module_name, attr):
    loader_cls = _loader(module_name, attr)
    registered = loader_cls.yaml_constructors
    for tag in list(registered) + list(loader_cls.yaml_multi_constructors):
        assert "python/" not in str(tag), (
            f"{module_name}.{attr} registers {tag!r}, which can execute code"
        )


@pytest.mark.parametrize(("module_name", "attr"), _LOADERS)
def test_loader_cannot_execute_a_python_tag(module_name, attr):
    """End-to-end: the payload must either be refused or parse to inert data.

    Both outcomes are safe. These loaders register the `!` prefix, so the
    `tag:yaml.org,2002:python/...` tag reaches SafeLoader and is refused; a
    loader registering the catch-all `""` prefix would instead return plain data.
    Accept either, and fail on anything that actually constructed an object.
    """
    loader_cls = _loader(module_name, attr)
    loader = loader_cls(_PAYLOAD)
    try:
        result = loader.get_single_data()
    except yaml.constructor.ConstructorError:
        return  # refused outright
    finally:
        loader.dispose()

    assert isinstance(result["a"], (str, list, dict, type(None))), (
        f"{module_name}.{attr} constructed a {type(result['a']).__name__} from a "
        "python/object/apply payload — it is no longer inert"
    )


# Every shape these loaders meet in a template: each kind of intrinsic node, nested
# intrinsics, anchors, block and folded scalars, timestamps, booleans and numbers.
_TEMPLATE_SHAPES = """\
AWSTemplateFormatVersion: "2010-09-09"
Description: >-
  A folded
  description
Parameters:
  Env: {Type: String, Default: dev, AllowedValues: [dev, prod]}
Conditions:
  IsProd: !Equals [!Ref Env, prod]
Resources:
  Role:
    Type: AWS::IAM::Role
    Condition: IsProd
    Properties:
      RoleName: !Sub "${AWS::StackName}-role"
      Arn: !GetAtt Bucket.Arn
      Path: !If [IsProd, /prod/, !Ref AWS::NoValue]
      Included: !Transform {Name: AWS::Include, Parameters: {Location: s3://b/k}}
      Policy: &policy
        Version: 2012-10-17
        Statement:
          - Effect: Allow
            Resource: !Sub
              - arn:${AWS::Partition}:s3:::${Name}/*
              - Name: !Ref Bucket
      Copy: *policy
      Code: |
        line one
        line two
      Enabled: true
      Count: 3
      Ratio: 0.5
"""


@pytest.mark.skipif(
    not hasattr(yaml, "CSafeLoader"), reason="PyYAML was built without libyaml"
)
@pytest.mark.parametrize(("module_name", "attr"), _LOADERS)
def test_loader_parses_the_same_on_either_parser(module_name, attr):
    """The C parser must build exactly what the pure-Python one does from a template.

    The twin keeps the loader's own constructors and swaps only the base. `repr`
    compares types and key order as well as values.
    """
    loader_cls = _loader(module_name, attr)
    twin = type(
        f"{attr}OnSafeLoader",
        (yaml.SafeLoader,),
        {
            "yaml_constructors": dict(loader_cls.yaml_constructors),
            "yaml_multi_constructors": dict(loader_cls.yaml_multi_constructors),
        },
    )
    parsed = {}
    for cls in (loader_cls, twin):
        loader = cls(_TEMPLATE_SHAPES)
        try:
            parsed[cls] = repr(loader.get_single_data())
        finally:
            loader.dispose()
    assert parsed[loader_cls] == parsed[twin], (
        f"{module_name}.{attr} parses differently under the C parser than under the "
        "pure-Python one"
    )
