"""Which resources of a nested template a CloudFormation deployment can create.

A nested stack's parameter that `template.yaml` never passes keeps its default
on every CloudFormation deployment. A resource whose condition compares such a
parameter with another value is therefore created only where something other
than CloudFormation sets that parameter. The feature platform's
`HostDeploymentTool` is the case today: only the Terraform module fixes it to
`terraform`, so the extension runner's resources exist on a Terraform host and
never on a stack CloudFormation deploys.

Only two condition shapes are read, because they are the two that can prove a
condition false: an `Equals` of such a parameter with another literal, and an
`And` holding a condition that is false. Anything else is read as possibly true,
so a shape this module does not understand keeps a resource in, never out.

Templates may be loaded with short-form tags kept as `{"!Tag": value}` or as
`{"Fn::Tag": value}`; both spellings, and the long form, are accepted.
"""

from pathlib import Path

import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[3]
ROOT_TEMPLATE = REPO_ROOT / "template.yaml"


class _Loader(_YamlLoaderBase):
    """Reads a CloudFormation template, keeping each `!Tag` as `{"!Tag": value}`."""


def _keep_tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"!{suffix}": value}


_Loader.add_multi_constructor("!", _keep_tag)


def load(path):
    """The template at `path`, short-form tags kept as data."""
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_Loader)


def _intrinsic(value, name):
    """The argument of intrinsic `name` in `value`, in any spelling, or None."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    for key in (f"!{name}", f"Fn::{name}", name):
        if key in value:
            return value[key]
    return None


def passed_parameters(nested_template, root=ROOT_TEMPLATE):
    """The Parameters the root template passes to the stack built from that path."""
    document = load(root)
    directory = (
        Path(nested_template).resolve().parent.relative_to(Path(root).resolve().parent)
    )
    for resource in (document.get("Resources") or {}).values():
        properties = resource.get("Properties") or {}
        if (
            str(properties.get("TemplateURL", ""))
            == f"./{directory.as_posix()}/.aws-sam/packaged.yaml"
        ):
            return properties.get("Parameters") or {}
    raise AssertionError(f"{root} deploys no stack from {directory}")


def condition_is_false(conditions, name, fixed):
    """Whether condition `name` is false whatever is passed, given `fixed` values.

    `fixed` maps each parameter the root never passes to its default.
    """
    expression = conditions.get(name)
    equals = _intrinsic(expression, "Equals")
    if isinstance(equals, list) and len(equals) == 2:
        left, right = equals
        reference = _intrinsic(left, "Ref")
        if isinstance(reference, str) and reference in fixed and isinstance(right, str):
            return fixed[reference] != right
        return False
    terms = _intrinsic(expression, "And")
    if isinstance(terms, list):
        return any(
            isinstance(_intrinsic(term, "Condition"), str)
            and condition_is_false(conditions, _intrinsic(term, "Condition"), fixed)
            for term in terms
        )
    return False


def unreachable_resources(nested_template, document=None, root=ROOT_TEMPLATE):
    """Logical ids of the nested template's resources CloudFormation never creates."""
    if document is None:
        document = load(nested_template)
    passed = passed_parameters(nested_template, root)
    fixed = {
        name: parameter.get("Default")
        for name, parameter in (document.get("Parameters") or {}).items()
        if name not in passed and isinstance(parameter.get("Default"), str)
    }
    conditions = document.get("Conditions") or {}
    return {
        logical_id
        for logical_id, resource in (document.get("Resources") or {}).items()
        if isinstance(resource, dict)
        and isinstance(resource.get("Condition"), str)
        and condition_is_false(conditions, resource["Condition"], fixed)
    }


def is_nested_template(path, root=ROOT_TEMPLATE):
    """Whether the root template deploys a stack from `path`."""
    try:
        passed_parameters(path, root)
    except (AssertionError, ValueError):
        return False
    return True
