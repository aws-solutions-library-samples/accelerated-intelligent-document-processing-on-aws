# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Utility functions for configuration merging and manipulation.

This module provides utilities for:
- Deep merging of configuration dictionaries
- Loading system defaults from YAML files (packaged within idp_common)
- Merging user configs with system defaults
"""

import logging
import os
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import yaml

from idp_common.bedrock.model_utils import (
    get_model_max_output_tokens,
    resolve_model_id_from_arn,
)
from idp_common.config.retired_models import retirement_of
from idp_common.prompt_comments import strip_prompt_comments_in_config

# Use importlib.resources for Python 3.9+
if sys.version_info >= (3, 9):
    from importlib.resources import (
        files as importlib_files,  # nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
    )
else:
    from importlib_resources import files as importlib_files

logger = logging.getLogger(__name__)

# Valid pattern names
VALID_PATTERNS = ["pattern-1", "pattern-2"]

# Feature sets for the create-config command. Each entry names top-level sections
# of the system defaults; a name a pattern's defaults lack is skipped for that
# pattern (pattern-1 has no ``ocr`` or ``classification``). Confidence scoring is
# not a section of its own: it lives in ``extraction.confidence``, so it comes with
# ``extraction``. tests/unit/config/test_generated_template_validates.py derives the
# sections from the defaults and fails on a name that is not one, and on a section
# that neither ``all`` nor its ``EXCLUDED_FROM_ALL`` set accounts for. Every
# section a set copies is written at its defaults (less the long prompts, unless
# ``include_prompts``), and an upload is merged over the deployment's configuration,
# so every setting written is reset there (``summarization`` and ``evaluation``
# switch back on where a preset turned them off). ``all`` leaves
# out ``hitl``, ``chat`` and ``rule_validation`` on purpose so that reset does not
# also switch those features on or off (issue #1691), and ``routing`` so that it
# does not replace a profile's routing rules with the built-in table.
FEATURE_SETS = {
    "min": ["classification", "extraction", "classes"],
    "core": ["ocr", "classification", "extraction", "classes"],
    "all": [
        "ocr",
        "classification",
        "extraction",
        "summarization",
        "evaluation",
        "discovery",
        "agents",
        "classes",
    ],
}


def deep_update(target: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    """
    Recursively update target dict with source dict.

    Nested dictionaries are merged recursively. Other values are deep copied
    to avoid mutation issues.

    Args:
        target: Target dictionary to update
        source: Source dictionary with updates

    Returns:
        Updated target dictionary (modified in place)
    """
    for key, value in source.items():
        if key in target and isinstance(target[key], dict) and isinstance(value, dict):
            deep_update(target[key], value)
        else:
            target[key] = deepcopy(value)
    return target


def overlay_pricing_rows(
    default_rows: List[Dict[str, Any]], custom_rows: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Lay saved pricing rows over the default rows, per model and per unit.

    The effective pricing table is the defaults with every saved row applied
    on top of them:

    - a saved unit replaces the default unit of the same name on the same entry;
    - a saved unit the default entry lacks is added to that entry;
    - a saved entry the defaults lack is appended;
    - a default entry or unit the saved table does not mention is kept, so a
      model a later release adds to the defaults is priced on a stack that saved
      earlier, and a default row deleted in the editor reappears.

    Entries are matched on ``name`` and units on ``name`` within an entry, the
    keys the cost readers price by. Those readers (``build_pricing_map``, the
    control-plane rollup and the web UI's ``toPricingLookup``) combine the units
    of entries that share a name, the **last** row winning for a unit more than
    one of them lists; a saved row is therefore applied to the last default entry,
    and the last unit within it, of that name, which is the one that prices.
    Saved rows are applied in order, so when a name repeats in them the later row
    wins for each unit it names. A saved entry the defaults lack is added once.

    Neither argument is modified; the stored records keep their shape, because
    only the reader changes.
    """
    merged = deepcopy(default_rows)
    by_name: Dict[Any, Dict[str, Any]] = {}
    for entry in merged:
        by_name[entry.get("name")] = entry  # the last of a repeated name

    for custom_entry in custom_rows:
        name = custom_entry.get("name")
        target = by_name.get(name)
        if target is None:
            added = deepcopy(custom_entry)
            merged.append(added)
            by_name[name] = added
            continue
        units = target.setdefault("units", [])
        for custom_unit in custom_entry.get("units") or []:
            unit_name = custom_unit.get("name")
            # The last unit of that name, the one the readers price by.
            for index in range(len(units) - 1, -1, -1):
                if units[index].get("name") == unit_name:
                    units[index] = deepcopy(custom_unit)
                    break
            else:
                units.append(deepcopy(custom_unit))
    return merged


def apply_delta_with_deletions(
    target: Dict[str, Any], delta: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Apply delta to target with null values treated as deletions.

    This is used for sparse delta updates where:
    - null values in delta mean "delete this field from target"
    - Other values are merged/updated normally
    - Empty parent objects are cleaned up after deletions

    Args:
        target: Target dictionary to update (modified in place)
        delta: Delta dictionary with updates (null = delete)

    Returns:
        Updated target dictionary (modified in place)
    """
    keys_to_delete = []

    for key, value in delta.items():
        if value is None:
            # null means delete this key
            keys_to_delete.append(key)
        elif (
            isinstance(value, dict) and key in target and isinstance(target[key], dict)
        ):
            # Recurse into nested dicts
            apply_delta_with_deletions(target[key], value)
            # Clean up empty parent after deletions
            if len(target[key]) == 0:
                keys_to_delete.append(key)
        else:
            # Normal update
            target[key] = deepcopy(value)

    # Delete keys marked for deletion
    for key in keys_to_delete:
        if key in target:
            del target[key]

    return target


def strip_matching_defaults(
    custom_dict: Dict[str, Any], default_dict: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Remove fields from custom_dict that match their default_dict equivalents.

    This implements "auto-cleanup" for the sparse delta pattern:
    - If a Custom value equals its Default counterpart, remove it from Custom
    - When Custom doesn't have a field, Default is used (by design)
    - This keeps Custom minimal (only true customizations)

    Benefits:
    - Self-healing: automatically cleans up redundant entries
    - Simpler frontend: just send values, backend optimizes
    - Resilient: works even if someone manually edits DynamoDB

    Args:
        custom_dict: Custom config dictionary (modified in place)
        default_dict: Default config dictionary (read-only reference)

    Returns:
        Modified custom_dict with matching defaults removed

    Example:
        custom = {"classification": {"model": "nova-lite", "temperature": 0.0}}
        default = {"classification": {"model": "nova-lite", "temperature": 0.5}}
        # Result: {"classification": {"temperature": 0.0}}
        # (model removed because it matches default)
    """
    keys_to_remove = []

    for key, custom_value in list(custom_dict.items()):
        default_value = default_dict.get(key)

        if isinstance(custom_value, dict) and isinstance(default_value, dict):
            # Recurse into nested dicts
            strip_matching_defaults(custom_value, default_value)
            # Remove empty dicts after cleanup
            if len(custom_value) == 0:
                keys_to_remove.append(key)
        elif custom_value == default_value:
            # Value matches default - remove it (not needed in Custom)
            keys_to_remove.append(key)

    # Remove matching/empty keys
    for key in keys_to_remove:
        del custom_dict[key]

    return custom_dict


def get_diff_dict(base: Dict[str, Any], modified: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get a dictionary containing only the fields that differ between base and modified.

    This creates a "diff dict" that when applied to base (via deep_update) would
    produce modified. Recursively compares nested dictionaries.

    Args:
        base: Base/default dictionary
        modified: Modified/custom dictionary

    Returns:
        Dictionary containing only the differences (values from modified that differ from base)

    Example:
        base = {"a": 1, "b": {"c": 2, "d": 3}}
        modified = {"a": 1, "b": {"c": 5, "d": 3}, "e": 6}
        result = {"b": {"c": 5}, "e": 6}  # Only changed/added fields
    """
    diff = {}

    # Check for added or changed keys in modified
    for key, value in modified.items():
        if key not in base:
            # New key - include it
            diff[key] = deepcopy(value)
        elif isinstance(value, dict) and isinstance(base[key], dict):
            # Both are dicts - recurse
            nested_diff = get_diff_dict(base[key], value)
            if nested_diff:  # Only include if there are differences
                diff[key] = nested_diff
        elif value != base[key]:
            # Value changed
            diff[key] = deepcopy(value)

    # Note: We don't track deletions (keys in base but not in modified)
    # This is intentional - Custom should always be a complete config

    return diff


def pattern_for_config(config: Dict[str, Any]) -> str:
    """The system-defaults pattern a configuration's processing mode selects.

    The one reading of that rule for every caller that has to pick the defaults
    a file is merged over, validated against or diffed against. The mode comes
    from the flag only, never inferred from other sections: an earlier sniff of
    ``classification.classificationMethod == "bda"`` matched a value nothing
    wrote, and was removed in config format 0.8.

    Blueprint mode is ``use_aws_blueprints`` (or ``use_bda``, its former name),
    read through ``flag_is_true`` because a YAML, DynamoDB or UI round-trip can
    deliver it as the string ``"false"``, which plain truthiness reads as True.
    """
    from idp_common.config.flags import blueprint_mode_value, flag_is_true

    uses_blueprints = bool(config) and flag_is_true(blueprint_mode_value(config))
    return "pattern-1" if uses_blueprints else "pattern-2"


def _paths_where_defaults_disagree(
    chosen: Dict[str, Any], other: Dict[str, Any], prefix: Tuple[str, ...] = ()
) -> List[Tuple[str, ...]]:
    """Leaf paths both defaults sets hold with different values.

    A minimal file drops every value equal to the defaults it was diffed against.
    Where the two sets agree, that is harmless whichever set the file is later
    read against; where they disagree, the dropped value comes back as the wrong
    one. A path only one set holds is not listed: where the chosen set lacks it,
    ``get_diff_dict`` keeps it already, and where the other set lacks it, listing
    it would put whole Pipeline-mode sections (``ocr``, ``classification``) back
    into every Pipeline-mode minimal file.
    """
    paths: List[Tuple[str, ...]] = []
    for key, value in chosen.items():
        if key not in other:
            continue
        path = prefix + (key,)
        if isinstance(value, dict) and isinstance(other[key], dict):
            paths.extend(_paths_where_defaults_disagree(value, other[key], path))
        elif value != other[key]:
            paths.append(path)
    return paths


def _get_path(config: Dict[str, Any], path: Tuple[str, ...]) -> Tuple[bool, Any]:
    node: Any = config
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return False, None
        node = node[key]
    return True, node


def _set_path(config: Dict[str, Any], path: Tuple[str, ...], value: Any) -> None:
    node = config
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[path[-1]] = deepcopy(value)


def get_minimal_config(
    config: Dict[str, Any], pattern: Optional[str] = None
) -> Dict[str, Any]:
    """The minimal form of ``config``: what differs from its mode's system defaults.

    This is what ``config download --format minimal`` writes, and the file has to
    upload back to the same configuration. A plain ``get_diff_dict`` against the
    mode's defaults does not: Blueprint mode's defaults already set
    ``use_aws_blueprints: true``, so the diff dropped the flag, and an upload,
    which is merged over the stack's default profile (Pipeline mode), silently
    switched the copy to Pipeline mode (issue #2905). So the result always carries
    the keys that say which defaults the rest of it is a diff against:

    - ``use_aws_blueprints``, as a bool, whatever the defaults hold; a source that
      names it only as ``use_bda`` is written under the current name;
    - ``blueprint_service`` in Blueprint mode, which picks the service it runs on;
    - every value the two defaults sets hold differently (derived, so a key that
      starts differing between them is covered without an edit here). It is
      written whatever its value, so a ``notes`` the profile holds as null is
      written as null, which an upload over an existing profile reads as
      "restore the default".

    Args:
        config: The full configuration, as downloaded.
        pattern: The defaults to diff against (``pattern-1`` or ``pattern-2``).
            Defaults to the pattern ``config``'s processing mode selects. The
            mode keys are written from ``config`` either way.

    Returns:
        A new dict; ``config`` is not modified.
    """
    from idp_common.config.flags import blueprint_mode_value, flag_is_true

    if not config:
        return {}
    pattern = pattern or pattern_for_config(config)
    defaults = load_system_defaults(pattern)
    other = load_system_defaults("pattern-2" if pattern == "pattern-1" else "pattern-1")

    diff = get_diff_dict(defaults, config)

    for path in _paths_where_defaults_disagree(defaults, other):
        present, value = _get_path(config, path)
        if present:
            _set_path(diff, path, value)

    uses_blueprints = flag_is_true(blueprint_mode_value(config))
    diff.pop("use_bda", None)
    diff["use_aws_blueprints"] = uses_blueprints
    if uses_blueprints and "blueprint_service" in config:
        diff["blueprint_service"] = deepcopy(config["blueprint_service"])

    # Keep the source's key order, so the file reads like the configuration it
    # came from; the mode flag leads when the source only had the legacy name.
    ordered: Dict[str, Any] = {}
    if "use_aws_blueprints" not in config:
        ordered["use_aws_blueprints"] = diff.pop("use_aws_blueprints")
    for key in config:
        if key in diff:
            ordered[key] = diff.pop(key)
    ordered.update(diff)
    return ordered


def get_system_defaults_dir() -> Path:
    """
    Get the path to the system_defaults directory.

    The system_defaults directory is now bundled within the idp_common package
    at idp_common/config/system_defaults/. This ensures the defaults are available
    in all environments (Lambda, notebooks, pip-installed, etc.)

    Returns:
        Path to the system_defaults directory

    Priority order:
        1. Package resources (idp_common.config.system_defaults)
        2. Environment variable IDP_SYSTEM_DEFAULTS_DIR
        3. Legacy: config_library/system_defaults from project root
    """
    # Priority 1: Use package resources (works in Lambda, pip installed, etc.)
    try:
        # Get the package resource directory
        defaults_resource = importlib_files("idp_common.config.system_defaults")
        # For directories, we can use the traversable directly as a path
        # This works because the package includes the directory
        defaults_path = Path(str(defaults_resource))
        if defaults_path.exists() and defaults_path.is_dir():
            logger.debug(f"Using package system_defaults: {defaults_path}")
            return defaults_path
    except (ModuleNotFoundError, TypeError, AttributeError) as e:
        logger.debug(f"Package resources not available: {e}")

    # Priority 2: Environment variable override
    env_path = os.environ.get("IDP_SYSTEM_DEFAULTS_DIR")
    if env_path:
        env_defaults_dir = Path(env_path)
        if env_defaults_dir.exists():
            logger.debug(f"Using env var system_defaults: {env_defaults_dir}")
            return env_defaults_dir

    # Priority 3: Legacy - relative to this file or project root
    current_file = Path(__file__)

    # Check relative to this file (system_defaults is sibling directory)
    sibling_dir = current_file.parent / "system_defaults"
    if sibling_dir.exists():
        logger.debug(f"Using sibling system_defaults: {sibling_dir}")
        return sibling_dir

    # Legacy fallback: config_library/system_defaults from various roots
    possible_roots = [
        current_file.parent.parent.parent.parent.parent.parent,  # From package
        Path.cwd(),  # Current working directory
        Path(os.environ.get("IDP_PROJECT_ROOT", "")),  # Environment variable
    ]

    for root in possible_roots:
        defaults_dir = root / "config_library" / "system_defaults"
        if defaults_dir.exists():
            logger.debug(f"Using legacy system_defaults: {defaults_dir}")
            return defaults_dir

    raise FileNotFoundError(
        "Could not locate system_defaults directory. "
        "The idp_common package should include this directory. "
        "If running from source, ensure you're in the project root or set IDP_SYSTEM_DEFAULTS_DIR."
    )


def load_yaml_file(path: Path) -> Dict[str, Any]:
    """
    Load a YAML file and return its contents as a dictionary.

    Args:
        path: Path to the YAML file

    Returns:
        Dictionary containing the YAML contents

    Raises:
        FileNotFoundError: If the file doesn't exist
        yaml.YAMLError: If the file contains invalid YAML
    """
    if not path.exists():
        raise FileNotFoundError(f"YAML file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        content = yaml.safe_load(f)

    return content if content is not None else {}


#: The one key of a ``{_file: <path>}`` mapping in a system defaults file, which
#: stands for the text of ``<path>``. See :func:`_resolve_file_references`.
FILE_REFERENCE_KEY = "_file"

#: Where a defaults file's ``_file`` references may point, relative to the
#: system_defaults directory, and the one suffix they may name. Both are packaged
#: (``pyproject.toml`` ``package-data`` and ``MANIFEST.in``), and
#: ``tests/unit/config/test_default_prompt_files.py`` builds a wheel to prove it.
DEFAULT_PROMPTS_DIR = "prompts"
DEFAULT_PROMPT_SUFFIX = ".txt"


def _read_referenced_file(reference: Any, defaults_dir: Path) -> str:
    """The text a ``{_file: <reference>}`` mapping stands for.

    The file's text with one trailing newline removed, so a prompt file can end
    in a newline like any text file and still resolve to the string the
    ``|-``/``>-`` block it replaced held. Read in text mode, so a CRLF checkout
    (``core.autocrlf``) resolves to the same LF text a YAML scalar would. The
    path is relative to
    ``defaults_dir``, must stay inside its ``prompts/`` directory and must end in
    ``.txt``: those are the files the package ships, so a reference outside them
    would resolve in a checkout and fail in the Lambda layer.
    """
    if not isinstance(reference, str) or not reference:
        raise ValueError(
            f"A {{{FILE_REFERENCE_KEY}: ...}} reference in the system defaults must "
            f"be a non-empty relative path, got {reference!r}"
        )
    prompts_root = (defaults_dir / DEFAULT_PROMPTS_DIR).resolve()
    target = (defaults_dir / reference).resolve()
    # An absolute path, a `..` climb and a symlink out of prompts/ all resolve
    # outside prompts_root; prompts/ itself has no `.txt` suffix.
    if (
        not target.is_relative_to(prompts_root)
        or target.suffix != DEFAULT_PROMPT_SUFFIX
    ):
        raise ValueError(
            f"System defaults file reference {reference!r} must name a "
            f"'{DEFAULT_PROMPT_SUFFIX}' file under '{DEFAULT_PROMPTS_DIR}/'"
        )
    if not target.is_file():
        raise FileNotFoundError(f"Referenced defaults file not found: {target}")
    text = target.read_text(encoding="utf-8")
    return text[:-1] if text.endswith("\n") else text


def _resolve_file_references(node: Any, defaults_dir: Path) -> Any:
    """Replace every ``{_file: <path>}`` mapping in ``node`` with that file's text.

    Applied to each system defaults file as it is read, BEFORE inheritance and
    merging, so everything downstream — the merged defaults, a preset merged
    over them, the stored Default record, an exported or generated configuration
    — carries the prompt text and never the reference (GitHub #1652). Only the
    shipped defaults are resolved: an operator's configuration never is, so no
    configuration can make this read a file.

    A mapping that holds ``_file`` beside any other key is refused rather than
    resolved or merged, because either reading would silently drop something.
    """
    if isinstance(node, dict):
        if FILE_REFERENCE_KEY in node:
            if len(node) != 1:
                raise ValueError(
                    f"A {{{FILE_REFERENCE_KEY}: ...}} mapping in the system defaults "
                    f"must hold no other key, got {sorted(node)}"
                )
            return _read_referenced_file(node[FILE_REFERENCE_KEY], defaults_dir)
        return {
            key: _resolve_file_references(value, defaults_dir)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_resolve_file_references(item, defaults_dir) for item in node]
    return node


def load_system_defaults_file(name: str) -> Dict[str, Any]:
    """One system defaults file, as written but with its file references resolved.

    For a reader that needs a single ``base-*.yaml`` rather than a pattern's
    merged defaults; ``_inherits`` is left in place. Reading the YAML directly
    would return ``{_file: ...}`` mappings where the prompts are.
    """
    defaults_dir = get_system_defaults_dir()
    return _resolve_file_references(load_yaml_file(defaults_dir / name), defaults_dir)


def _resolve_inheritance(
    config: Dict[str, Any],
    defaults_dir: Path,
    resolved_files: Optional[set] = None,
) -> Dict[str, Any]:
    """
    Recursively resolve _inherits directive in a config.

    Supports both string (single file) and list (multiple files) inheritance.

    Args:
        config: Configuration with potential _inherits directive
        defaults_dir: Directory containing the defaults files
        resolved_files: Set of already resolved files (to prevent cycles)

    Returns:
        Merged configuration with all inheritance resolved
    """
    if resolved_files is None:
        resolved_files = set()

    # Get _inherits directive (can be string or list)
    inherits = config.pop("_inherits", None)

    if inherits is None:
        return config

    # Normalize to list
    if isinstance(inherits, str):
        inherits_list = [inherits]
    else:
        inherits_list = inherits

    # Start with empty config
    result: Dict[str, Any] = {}

    # Process each inherited file in order
    for inherit_file in inherits_list:
        if inherit_file in resolved_files:
            logger.warning(f"Circular inheritance detected: {inherit_file}")
            continue

        resolved_files.add(inherit_file)
        inherit_path = defaults_dir / inherit_file

        if not inherit_path.exists():
            raise FileNotFoundError(f"Inherited file not found: {inherit_path}")

        # Load inherited config and recursively resolve its inheritance
        inherited_config = _resolve_file_references(
            load_yaml_file(inherit_path), defaults_dir
        )
        inherited_config = _resolve_inheritance(
            inherited_config, defaults_dir, resolved_files.copy()
        )

        # Merge inherited config into result
        deep_update(result, inherited_config)

    # Finally, merge the current config on top (it has highest priority)
    deep_update(result, config)

    return result


def load_system_defaults(pattern: str = "pattern-2") -> Dict[str, Any]:
    """
    Load system defaults for a specific pattern.

    This function loads the pattern file and recursively resolves all
    inheritance directives. Patterns can inherit from:
    - A single base file: _inherits: base.yaml
    - Multiple modules: _inherits: [base-notes.yaml, base-classes.yaml, base-ocr.yaml, ...]

    Args:
        pattern: Pattern name (pattern-1, pattern-2)

    Returns:
        Dictionary containing the merged system defaults

    Raises:
        ValueError: If pattern is not valid
        FileNotFoundError: If defaults files don't exist
    """
    if pattern not in VALID_PATTERNS:
        raise ValueError(
            f"Invalid pattern '{pattern}'. Valid patterns: {VALID_PATTERNS}"
        )

    defaults_dir = get_system_defaults_dir()

    # Load pattern-specific defaults
    pattern_path = defaults_dir / f"{pattern}.yaml"
    pattern_config = _resolve_file_references(
        load_yaml_file(pattern_path), defaults_dir
    )

    # Recursively resolve all inheritance
    result = _resolve_inheritance(pattern_config, defaults_dir)

    return result


def merge_config_with_defaults(
    user_config: Dict[str, Any],
    pattern: str = "pattern-2",
    validate: bool = False,
    migrate: bool = True,
) -> Dict[str, Any]:
    """
    Merge a user's config with system defaults.

    User values take precedence over defaults. Missing fields in user config
    are populated from system defaults.

    Args:
        user_config: User's configuration dictionary (may be partial)
        pattern: Pattern to use for defaults (pattern-1, pattern-2)
        validate: If True, validate the merged config with Pydantic
        migrate: If True (default), migrate ``user_config`` to the current config
            format (e.g. v0.5 -> v0.6) BEFORE merging onto the defaults.

    Returns:
        Complete configuration dictionary with defaults applied

    Example:
        user_config = {
            "classification": {"combined": {"llm": {"model": "us.amazon.nova-lite-v1:0"}}},
            "classes": [...]
        }
        result = merge_config_with_defaults(user_config, "pattern-2")
        # Result has all fields populated from defaults, with user's model override

    IMPORTANT -- migrate BEFORE merge:
        The v0.8 case is the sharpest one and it is worth stating first:
        ``classification.granularity`` has a NON-EMPTY default (``page``). So a
        legacy delta carrying ``classificationMethod:
        textbasedHolisticClassification`` and no ``granularity``, merged first,
        arrives at the migration with ``page`` already present -- as if the
        operator had chosen it -- and the "an explicit setting wins" rule keeps
        it. The config then runs page classification while asking for packet,
        with no error anywhere. ``ConfigurationReader.simple_merge`` was removed
        rather than left in the tree for this reason.

        The same shape, with an earlier format: the system defaults are already
        in the current (v0.6) shape. If a v0.5-shaped
        ``user_config`` (e.g. a top-level ``assessment`` block, or
        ``extraction.assessment_integration``) is merged onto the v0.6 defaults FIRST,
        the merged dict carries BOTH the v0.6 default keys and the legacy keys. A later
        migration then applies its "explicit v0.6 keys win over migrated legacy values"
        rule and the v0.6 DEFAULTS silently beat the user's migrated legacy
        customizations (a pinned assessment model / list_batch_size / geometry_mode
        reverts to default). Migrating ``user_config`` first keeps the merge a clean
        v0.6-over-v0.6 deep_update where user values win. The migration is idempotent,
        so this is a no-op for already-v0.6 input.
    """
    # Migrate the user config to the current format BEFORE merging (see docstring).
    if migrate:
        from idp_common.config.migrations import migrate_config

        user_config = migrate_config(deepcopy(user_config))

    # Load system defaults
    defaults = load_system_defaults(pattern)

    # Deep merge user config on top of defaults
    result = deepcopy(defaults)
    deep_update(result, user_config)

    if validate:
        # Import here to avoid circular imports
        from idp_common.config.models import IDPConfig

        IDPConfig.model_validate(result)

    return result


# Sections the ``min`` set writes as a one-key ``enabled: false`` stub rather than
# copying, so that leaving them out switches them off instead of keeping whatever
# the configuration underneath has. Confidence scoring is not among them: it is
# ``extraction.confidence``, which ``min`` copies, so it stays on.
MIN_DISABLED_SECTIONS = ["summarization", "evaluation"]


def template_sections(pattern: str = "pattern-2") -> List[str]:
    """The section names ``generate_config_template`` accepts for ``pattern``.

    A section is a top-level key of the pattern's system defaults holding a mapping
    or a list, in the order the defaults declare them. The scalar top-level keys,
    ``notes``, ``use_aws_blueprints`` and ``blueprint_service``, are settings and
    not sections. The list is derived by type rather than named, so a scalar the
    defaults gain is left out without a code change; this docstring's list of
    scalars is pinned by a test and has to be updated with it.
    """
    return [
        key
        for key, value in load_system_defaults(pattern).items()
        if isinstance(value, (dict, list))
    ]


def _resolve_sections(features: Union[str, List[str]], pattern: str) -> List[str]:
    """The section list a preset name or an explicit list stands for.

    A preset may name a section a pattern's defaults lack (pattern-1 has no ``ocr``
    or ``classification``), and those are skipped. An explicit list is the caller's
    own request, so a name that is not a section of ``pattern`` is refused rather
    than dropped: dropping it turned a one-letter typo into a template missing the
    section, reported as a success.
    """
    if isinstance(features, str):
        if features not in FEATURE_SETS:
            raise ValueError(
                f"Invalid feature set '{features}'. Valid: {list(FEATURE_SETS.keys())}"
            )
        return FEATURE_SETS[features]

    if not features:
        raise ValueError(
            "No sections requested. Give a feature set "
            f"({', '.join(FEATURE_SETS)}) or one or more section names."
        )
    valid = template_sections(pattern)
    unknown = [name for name in features if name not in valid]
    if unknown:
        message = (
            f"Unknown configuration section(s) for {pattern}: "
            f"{', '.join(repr(n) for n in unknown)}. "
            f"Valid sections: {', '.join(valid)}. "
            f"Feature sets, used on their own: {', '.join(FEATURE_SETS)}."
        )
        if any(name in FEATURE_SETS for name in unknown):
            message += " A feature set cannot be combined with section names."
        raise ValueError(message)
    return list(dict.fromkeys(features))


def _template_header(
    features: Union[str, List[str]],
    pattern: str,
    written: List[str],
    disabled: List[str],
    include_prompts: bool,
    confidence_mode: Optional[str],
    empty: Optional[List[str]] = None,
) -> str:
    """The comment block that opens a generated template, describing that file."""
    label = features if isinstance(features, str) else ", ".join(features)
    omitted = [s for s in template_sections(pattern) if s not in written + disabled]

    lines = [
        "# IDP Configuration Template",
        f"# Generated for: {pattern}",
        f"# Feature set: {label}",
        "#",
        f"# Sections copied from the system defaults: {', '.join(written)}.",
    ]
    if pattern == "pattern-1":
        lines.append("# Processing mode: Blueprint mode (use_aws_blueprints: true).")
    if disabled:
        lines.append(f"# Sections switched off: {', '.join(disabled)}.")
    if confidence_mode and confidence_mode != "off":
        lines.append(
            "# Confidence scoring stays on (extraction.confidence.mode: "
            f"{confidence_mode})."
        )
    if omitted:
        lines.append(f"# Sections not in this file: {', '.join(omitted)}.")
    if empty:
        lines.append(
            f"# Empty in the system defaults, so left out: {', '.join(empty)}."
        )
        lines.append("# Written empty, it would replace the profile's own on upload;")
        lines.append("# add yours under that top-level key.")
    if not include_prompts:
        lines.append(
            "# Long system_prompt, task_prompt and user_prompt values are left out;"
        )
        lines.append("# other prompt fields are written in full.")
    lines += [
        "#",
        "# Anything not in this file keeps the value of the configuration it is",
        "# merged over: the system defaults when validating or deploying, or the",
        "# stack's default configuration (or the profile's current one) when",
        "# uploading.",
        "# Edit only the values you need to customize.",
        "#",
        "# Documentation: https://github.com/aws-solutions-library-samples/"
        "accelerated-intelligent-document-processing-on-aws/blob/main/docs/"
        "configuration.md",
    ]
    return "\n".join(lines) + "\n\n"


def _without_empty_lists(value: Any) -> Any:
    """``value`` with every dictionary key that holds an empty list left out.

    Applied at any depth, inside dictionaries and inside the items of a list.
    A template must not carry an empty list: an uploaded file is merged over a
    profile's configuration, and a list there is replaced rather than merged.
    """
    if isinstance(value, dict):
        return {
            key: _without_empty_lists(item) for key, item in value.items() if item != []
        }
    if isinstance(value, list):
        return [_without_empty_lists(item) for item in value]
    return value


def generate_config_template(
    features: Union[str, List[str]] = "min",
    pattern: str = "pattern-2",
    include_prompts: bool = False,
    include_comments: bool = True,
) -> str:
    """
    Generate a configuration template YAML string.

    Args:
        features: Feature set name ("min", "core", "all") or a list of section
            names (see ``template_sections``). An unknown name in a list raises
            ``ValueError``, as does a request whose sections are all empty in
            the defaults (``["classes"]``), which has nothing to write.
        pattern: Pattern to base the template on
        include_prompts: If True, include full prompt templates
        include_comments: If True, include helpful comments

    Returns:
        YAML string for the configuration template
    """
    sections = _resolve_sections(features, pattern)

    # Load full defaults
    defaults = load_system_defaults(pattern)

    # Build template with only requested sections
    template: Dict[str, Any] = {}

    # Always include notes
    template["notes"] = "My IDP Configuration - customize as needed"
    # A Blueprint-mode template has to say so. An upload, a deploy's custom
    # configuration and validation all pick the defaults from that flag
    # (`pattern_for_config`), so without it the template is read and stored as
    # Pipeline mode, the same silent mode switch as a minimal download without
    # the flag (#2905). A Pipeline-mode template leaves the flag out, so
    # uploading it over a Blueprint-mode profile keeps that profile's mode.
    if pattern == "pattern-1":
        template["use_aws_blueprints"] = True

    written: List[str] = []
    empty: List[str] = []
    for section in sections:
        if section in defaults:
            # A list the defaults leave empty (``classes: []``) has nothing to
            # copy, and writing it is not neutral: an uploaded file is merged over
            # the profile's current configuration, and a list there is replaced
            # rather than merged, so ``classes: []`` emptied the profile's document
            # classes (issue #1720). Leaving the key out keeps them.
            if defaults[section] == []:
                empty.append(section)
                continue
            # The same holds for a list the defaults leave empty inside a
            # section (a routing table's default outcome has ``actions: []``):
            # the key is left out, and the reader's default is that empty list.
            section_data = _without_empty_lists(deepcopy(defaults[section]))

            # Optionally strip prompts for cleaner output
            if not include_prompts:
                section_data = _strip_prompts(section_data)

            template[section] = section_data
            written.append(section)

    if not written:
        # Only empty sections were requested, so the file would hold nothing but
        # ``notes`` (and, in Blueprint mode, the mode flag), and uploading it would
        # only overwrite the profile's notes.
        raise ValueError(
            f"Nothing to generate: {', '.join(empty)} "
            f"{'is' if len(empty) == 1 else 'are'} empty in the system defaults. "
            "Write your document classes under a top-level 'classes:' key in your "
            "own file, or request a section that has defaults."
        )

    # Add disabled flags for sections not in the template
    disabled: List[str] = []
    if features == "min":
        for section in MIN_DISABLED_SECTIONS:
            template[section] = {"enabled": False}
            disabled.append(section)

    # Convert to YAML
    yaml_str = yaml.dump(
        template,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        width=120,
    )

    # Add header comments if requested
    if include_comments:
        confidence_mode = (
            (template.get("extraction") or {}).get("confidence") or {}
        ).get("mode")
        yaml_str = (
            _template_header(
                features,
                pattern,
                written,
                disabled,
                include_prompts,
                confidence_mode,
                empty,
            )
            + yaml_str
        )

    return yaml_str


def _strip_prompts(data: Any) -> Any:
    """
    Recursively strip prompt fields from a config section.

    A long prompt is omitted rather than replaced: the template is a delta that
    ``merge_config_with_defaults`` lays over the system defaults, so an absent key
    is what "use the default prompt" means. Any string left in its place would be
    read as the prompt itself -- by ``validate_config``'s placeholder checks, which
    then refuse the file, and at runtime by every prompt field no check covers.
    """
    if isinstance(data, dict):
        result = {}
        for key, value in data.items():
            # Deliberately narrower than prompt_comments.is_prompt_key: this
            # decides which keys a generated template may OMIT to inherit the
            # default, and only these three have a shipped default to fall back
            # to. is_prompt_key decides which values comments are stripped from.
            if key in ("system_prompt", "task_prompt", "user_prompt"):
                # Omit long prompts so the system default applies
                if not (value and len(str(value)) > 50):
                    result[key] = value
            else:
                result[key] = _strip_prompts(value)
        return result
    elif isinstance(data, list):
        return [_strip_prompts(item) for item in data]
    else:
        return data


def validate_config(
    config: Dict[str, Any],
    pattern: str = "pattern-2",
    region: Optional[str] = None,
    *,
    stored_patterns: Sequence[Any] = (),
) -> Dict[str, Any]:
    """
    Validate a configuration against system defaults and Pydantic models.

    Args:
        config: Configuration dictionary to validate
        pattern: Pattern to validate against
        region: The Region of the stack the configuration is for. When given, a
            model ID whose cross-Region inference-profile prefix that Region cannot
            call (an ``eu.`` profile for ``us-east-1``) is an error; see
            ``model_region_findings``. When omitted that check does not run,
            because nothing says where the configuration will be used.
        stored_patterns: The document name and page-content patterns the
            profile the configuration is for, and the default profile, already
            store (``stored_patterns.stored_pattern_values``). A pattern one of
            them holds on the same entry under the same key is not an error,
            as it is not refused when the profile is saved. Empty when nothing
            says which profile the configuration is for, so every pattern is
            checked.

    Returns:
        Dictionary with validation results:
        - valid: bool - whether config is valid
        - errors: List[str] - validation errors if any
        - warnings: List[str] - validation warnings
        - merged_config: Dict - the merged config (if valid)
        - ignored_keys: List[Dict] - one {path, kind, suggestion} per key the
          configuration models will not read, at any depth. The same findings the
          warnings above describe in prose, in the form a caller can act on: this is
          what `idp-cli config-validate --strict` keys on, and what the SDK's
          `deprecated_fields` / `unknown_fields` are built from.

    Raises:
        ImportError: when a component the checks themselves need is not importable.
            The configuration is then not examined at all, so it is reported as the
            environment problem it is rather than as a finding about the document —
            see the note above the merge step. `idp_sdk`'s
            `ConfigOperation.validate` turns this into a result whose
            `validation_available` is False.
    """
    result = {
        "valid": True,
        "errors": [],
        "warnings": [],
        "merged_config": None,
        "ignored_keys": [],
    }

    # Check pattern is valid
    if pattern not in VALID_PATTERNS:
        result["valid"] = False
        result["errors"].append(
            f"Invalid pattern '{pattern}'. Valid patterns: {VALID_PATTERNS}"
        )
        return result

    # Keys the models will drop, at every depth. Reported against the config as
    # SUBMITTED rather than against `merged`, so every path named is one the author
    # actually wrote and can go and fix — which is the whole value of catching it
    # here, while they are still present, rather than in a Lambda log later.
    #
    # ⚠️ Above the two failure returns below, and that position is the point. This
    # asks a question about the submitted document alone: it needs neither `merged`
    # nor a successful `model_validate`, and it is the ONLY reporter of an unread key
    # that `idp-cli config-validate` and `idp_sdk`'s `validate` have — both consume
    # `ignored_keys` rather than computing a set difference of their own. Called after
    # those returns, it produced nothing whenever validation failed, so neither of
    # them said anything at all about an unread key for an invalid configuration.
    # That is the reader who needs it most: a key at the wrong depth is accepted in
    # silence while its correctly-nested sibling raises (`ocr.dpi: "abc"` versus
    # `ocr.image.dpi: "abc"`), so "the models will not read `ocr.dpi`, did you mean
    # `ocr.image.dpi`?" is frequently the explanation for the error printed beside it.
    #
    # The pattern check stays above this one: a bad pattern name is a fault in the
    # call rather than in the document, and there is no document question worth
    # answering until it names a real pattern.
    _validate_ignored_keys(config, result)

    # A file in the pre-0.9 classification layout is converted silently on read;
    # say so, and name the one conversion that changes behaviour.
    from idp_common.config.migrations.v08_to_v09 import conversion_notices

    result["warnings"].extend(conversion_notices(config))

    # Try to merge with defaults
    #
    # ⚠️ An ImportError is re-raised rather than described, in both blocks below. The
    # steps here import lazily — the merge reaches `idp_common.config.migrations`, and
    # `IDPConfig.model_validate` reaches `idp_common.schema.multi_instance` for a
    # multi-instance class — so a component missing from the
    # installation arrives at these handlers as an ordinary exception and was
    # reported as a finding about the document: "Pydantic validation failed: No
    # module named 'idp_common.schema.multi_instance'" is a verdict on a
    # configuration nothing examined, which is the one answer worse than no answer.
    # Nothing about the submitted document can produce an ImportError, so the
    # exception type is a sufficient test, and letting it out is what lets a caller
    # tell "this configuration is wrong" from "this installation cannot check it" —
    # `idp_sdk`'s `ConfigOperation.validate` catches it and reports the second as
    # such.
    try:
        merged = merge_config_with_defaults(config, pattern, validate=False)
        result["merged_config"] = merged
    except ImportError:
        raise
    except Exception as e:
        result["valid"] = False
        result["errors"].append(f"Failed to merge with defaults: {str(e)}")
        return result

    # Validate with Pydantic
    try:
        from idp_common.config.models import IDPConfig

        validated = IDPConfig.model_validate(merged)
    except ImportError:
        raise
    except Exception as e:
        result["valid"] = False
        result["errors"].append(f"Pydantic validation failed: {str(e)}")
        return result

    # Check for common issues (warnings)
    if not config.get("classes"):
        result["warnings"].append(
            "No document classes defined - you must add at least one class"
        )

    # Enhanced validation checks
    _validate_model_ids(merged, result)
    if region:
        # Judged against the file as submitted, in the current format, so a field
        # the file names under a pre-0.9 key is still the file's own.
        from idp_common.config.migrations import migrate_config

        _validate_model_regions(
            merged, result, region, migrate_config(deepcopy(config))
        )
    _validate_max_tokens(merged, result)
    # The prompt checks judge what is sent: prompt comments ({# ... #}) are removed
    # before a prompt reaches a model, so a placeholder or <<CACHEPOINT>> written
    # only inside a comment must not count. The stored text is not changed.
    sent_prompts = strip_prompt_comments_in_config(merged)
    _validate_task_prompt_placeholders(sent_prompts, result)
    _validate_class_extraction_prompt_placeholders(sent_prompts, result)
    _validate_confidence_prompt_as_sent(validated, merged, result)
    _validate_document_image_placeholders(validated, sent_prompts, result)
    _validate_schema_fields(config.get("classes", []), result)
    _validate_fallback_class(validated, result)
    _validate_page_order(validated, result)
    _validate_agentic_flag_against_mode(config, validated, result)
    # The extraction path is decided by the validated model, never by re-reading the
    # merged dict: `reconcile_mode_and_agentic` makes `extraction.mode` authoritative,
    # and the runtime reads `config.extraction.agentic.enabled` off this same model.
    # Escalation is read off the same model, which is what the runtime reads,
    # including a pre-0.7 `extraction.agentic.validation` block once migrated.
    vcfg = validated.extraction.validation
    _validate_agentic_openai(
        merged,
        result,
        agentic=validated.extraction.agentic.enabled,
        escalates=vcfg.enabled and vcfg.fail_action == "escalate",
        escalation_model=vcfg.escalation_model,
    )
    _validate_simple_integrated_lists(merged, result)
    _validate_prompt_cache_prefix(sent_prompts, result)
    _validate_discovery_openai(merged, result)
    _validate_multi_doc_discovery_forced_tool(merged, result)
    _validate_multi_doc_analysis_not_hook(merged, result)
    _validate_stored_patterns(config, result, stored_patterns)
    _validate_pipeline_hook_reachability(merged, result)
    _validate_hook_only(validated, result)

    return result


def _validate_ignored_keys(config: Dict[str, Any], result: Dict[str, Any]) -> None:
    """Warn about every key in a submitted config that the models will not read.

    A warning rather than an error, matching what ``IDPConfig`` does with the same
    keys: they are dropped, not rejected, so a configuration that deploys today
    still validates. What changes is that the author is told, at the one moment
    fixing a typo is cheap, and told *where* — the dotted path, plus the declared
    field the key most plausibly meant when there is one.

    **Every depth, and this is now the only reporter at any of them.** ``idp_cli``'s
    ``config-validate`` and ``idp_sdk``'s ``ConfigOperation.validate`` each used to
    compute their own top-level extras as
    ``set(config) - set(IDPConfig.model_fields)``, which put two differently-worded
    warnings about one key in front of the same reader and — because a raw set
    difference knows nothing about the tree — told the operator that two keys the
    loader honours would be ignored: ``description``, which
    ``update_configuration`` pops and stores, and ``rule_classes``, which is renamed
    to ``policy_classes`` on load. Both now consume these findings instead, so the
    knowledge that fixes those two lives in one place that production code can read.

    The findings are also returned structurally as ``result["ignored_keys"]``, which
    is what ``--strict`` keys on: its contract is about top-level fields and is left
    exactly as it was, deliberately, because widening it would fail configurations
    that pass today.

    The migration chain runs first, on a copy — defensively: measured today,
    ``migrate_config`` returns new containers and mutates nothing, so dropping the
    copy changes no behaviour and no input can tell the difference. The property
    worth keeping is that a caller's configuration dict is an input rather than
    scratch space, and that is what the test asserts. A legacy-shaped key is relocated on
    load rather than dropped — ``extraction.agentic.validation`` becomes
    ``extraction.validation`` — so reporting it against the pre-migration shape
    would name a key that works as one that does not. The cost is one duplicated
    ``Migrated config ...`` line at INFO on this path for a legacy config, since the
    validation above migrates the merged copy for its own purposes; the alternative
    is asking this question of the merged configuration, which would attribute a
    system default's key to the author.
    """
    from idp_common.config.migrations import migrate_config
    from idp_common.config.models import IDPConfig, collect_ignored_config_keys

    findings = collect_ignored_config_keys(
        migrate_config(deepcopy(config)), IDPConfig, include_top_level=True
    )
    result["ignored_keys"] = [
        {"path": f.path, "kind": f.kind, "suggestion": f.suggestion} for f in findings
    ]
    for finding in findings:
        if finding.kind == "deprecated":
            result["warnings"].append(
                f"Deprecated configuration key '{finding.path}' is no longer used "
                "and will be ignored"
            )
        else:
            hint = (
                f" Did you mean '{finding.suggestion}'?" if finding.suggestion else ""
            )
            result["warnings"].append(
                f"Unknown configuration key '{finding.path}' is not defined in the "
                "configuration model and will be ignored, leaving the default in "
                f"force.{hint}"
            )


def _validate_pipeline_hook_reachability(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Reject a pipeline hook that gates at a point this mode never reaches.

    `postOcr`, `postClassification` and `postExtraction` exist only on the
    Pipeline branch of the state machine — BDA does OCR, classification and
    extraction in one invocation, so there is no separate step to hook after. A
    config with ``use_aws_blueprints: true`` and a hook at one of those points describes a
    hook that never runs: the dispatcher is not invoked there, so nothing
    executes, nothing fails, and nothing reaches the execution history (#982).

    An ``onError: fail`` registration is an ERROR, because that policy is a
    declared gate and this configuration cannot honour it. Any other policy is
    advisory, so it is a WARNING — a config may legitimately carry an observing
    hook for the mode it will be switched to later.
    """
    from .hook_reachability import unreachable_hook_registrations

    for finding in unreachable_hook_registrations(merged_config):
        if finding["gating"]:
            result["valid"] = False
            result["errors"].append(finding["message"])
        else:
            result["warnings"].append(finding["message"])


def _validate_hook_only(validated: Any, result: Dict[str, Any]) -> None:
    """Reject a hook-only profile that selects a model call with no hook path.

    One error per offending setting, from the same rules the save path refuses by
    (``idp_common.config.hook_only``). Nothing is checked unless the profile
    sets ``model_routing.require_lambda_hook``.
    """
    from .hook_only import hook_only_violations

    violations = hook_only_violations(validated)
    if not violations:
        return
    result["valid"] = False
    for violation in violations:
        result["errors"].append(f"Hook-only profile: {violation.message}")


def _load_valid_bedrock_models() -> set:
    """
    Load valid Bedrock model IDs from pricing.yaml.

    Returns:
        Set of valid model IDs, or empty set if pricing.yaml not found
    """
    try:
        # Try to find pricing.yaml relative to this file
        # merge_utils.py is at: lib/idp_common_pkg/idp_common/config/merge_utils.py
        # Need to walk up 5 parents to reach repo root
        pricing_paths = [
            # Development: from lib/idp_common_pkg/idp_common/config/ (5 parents to repo root)
            Path(__file__).parent.parent.parent.parent.parent
            / "config_library"
            / "pricing.yaml",
            # Fallback: use IDP_PROJECT_ROOT or current working directory
            Path(os.environ.get("IDP_PROJECT_ROOT", "."))
            / "config_library"
            / "pricing.yaml",
        ]

        pricing_file = None
        for path in pricing_paths:
            if path.exists():
                pricing_file = path
                break

        if not pricing_file:
            logger.warning(
                "pricing.yaml not found - model ID validation disabled. "
                "Ensure idp-cli is run from repository root or set IDP_PROJECT_ROOT environment variable."
            )
            return set()

        with open(pricing_file) as f:
            pricing_config = yaml.safe_load(f)

        model_ids = set()
        for entry in pricing_config.get("pricing", []):
            name = entry.get("name", "")
            if name.startswith("bedrock/"):
                model_id = name.replace("bedrock/", "")
                model_ids.add(model_id)

        # Add special cases
        model_ids.add("LambdaHook")

        # Also add base model IDs (without region prefix) for GovCloud compatibility
        # e.g., "us.amazon.nova-pro-v1:0" -> also allow "amazon.nova-pro-v1:0"
        base_models = set()
        for model_id in list(model_ids):
            if "." in model_id:
                # Extract base model (remove region prefix)
                parts = model_id.split(".", 1)
                if len(parts) == 2:
                    base_model = parts[1]
                    base_models.add(base_model)

        model_ids.update(base_models)

        logger.debug(
            "Loaded %d valid Bedrock model IDs from pricing.yaml", len(model_ids)
        )
        return model_ids

    except Exception as e:
        logger.warning("Could not load pricing.yaml for model validation: %s", e)
        return set()


# Every model-ID field outside classification that names a Bedrock model
# ``config_library/pricing.yaml`` prices, as a dotted path into the merged config.
# Classification is read per call by ``_classification_calls``, and the per-class
# overrides are read in ``_validate_model_ids``. Four model fields are deliberately
# absent, each for its own reason:
#
# - ``classification.split_then_classify.section_classification.embeddings.model``
#   and ``discovery.multi_document.embedding_model_id`` name embedding models.
#   pricing.yaml prices the Cohere Embed v4 profiles the defaults resolve to, but
#   both fields also take Titan Multimodal Embeddings, which the embeddings client
#   supports and pricing.yaml does not list, so checking either would refuse a
#   supported configuration. ``evaluation.semantic_method.model_id`` names the
#   SEMANTIC fields' embedding model, whose default is a Titan Text Embeddings
#   model pricing.yaml does not list either.
# - The per-class ``x-aws-idp-evaluation-model-name`` is the name of the Stickler
#   model class the evaluator builds, not a Bedrock model.
#
# ``tests/unit/config/test_model_id_catalog_coverage.py`` walks ``IDPConfig`` and
# fails on a model field that is in neither this tuple nor its list of the above.
_CATALOG_MODEL_FIELDS: Tuple[str, ...] = (
    "ocr.model_id",
    "extraction.model",
    "extraction.agentic.review_agent_model",
    "extraction.agentic.correction_pass.model_id",
    "extraction.confidence.model",
    "extraction.confidence.escalation_model",
    "extraction.validation.escalation_model",
    "summarization.model",
    "chat.model",
    "rule_validation.fact_extraction.model",
    "rule_validation.rule_validation_orchestrator.model",
    "rule_validation.z3_rule_translator.model",
    "rule_validation.z3_value_extraction.model",
    "agents.error_analyzer.model_id",
    "agents.chat_companion.model_id",
    "discovery.without_ground_truth.model_id",
    "discovery.with_ground_truth.model_id",
    "discovery.auto_split.model_id",
    "discovery.multi_document.analysis_model_id",
    "discovery.rules.model",
    "discovery.rules.agentic.review_agent_model",
    "evaluation.llm_method.model",
)


def _model_id_targets(merged_config: Dict[str, Any]) -> List[tuple]:
    """(label, value) for every model ID ``merged_config`` names.

    Each classification call the active strategy makes, every path in
    ``_CATALOG_MODEL_FIELDS``, the per-class extraction, extraction-escalation and
    confidence-escalation overrides, and the ``model`` of any field's
    LLM-comparator method-config. Values are returned as stored, so an empty or
    non-string value is the caller's to skip. Shared by ``_validate_model_ids``,
    ``_validate_model_regions`` and the configuration save path
    (``model_region_findings``), so all three read the same set of fields.
    """
    from idp_common.config.schema_constants import (
        EVALUATION_METHOD_LLM,
        X_AWS_IDP_CONFIDENCE_ESCALATION_MODEL,
        X_AWS_IDP_DOCUMENT_TYPE,
        X_AWS_IDP_EVALUATION_METHOD,
        X_AWS_IDP_EVALUATION_METHOD_CONFIG,
        X_AWS_IDP_EXTRACTION_ESCALATION_MODEL,
        X_AWS_IDP_EXTRACTION_MODEL,
    )

    def llm_judge_models(node: Any, field_path: str, class_name: str) -> None:
        """A field judged by the LLM comparator may name its own model.

        The Stickler mapper lays a field's method-config over
        ``evaluation.llm_method``, so a ``model`` there chooses the judge.
        """
        if isinstance(node, list):
            for item in node:
                llm_judge_models(item, field_path, class_name)
            return
        if not isinstance(node, dict):
            return
        method_config = node.get(X_AWS_IDP_EVALUATION_METHOD_CONFIG)
        if node.get(X_AWS_IDP_EVALUATION_METHOD) == EVALUATION_METHOD_LLM and (
            isinstance(method_config, dict)
        ):
            targets.append(
                (
                    f"Class '{class_name}' field '{field_path or '<root>'}' "
                    f"{X_AWS_IDP_EVALUATION_METHOD_CONFIG}.model",
                    method_config.get("model"),
                )
            )
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                for name, child in value.items():
                    child_path = f"{field_path}.{name}" if field_path else name
                    llm_judge_models(child, child_path, class_name)
            elif key != X_AWS_IDP_EVALUATION_METHOD_CONFIG:
                llm_judge_models(value, field_path, class_name)

    # (label, value) per model ID the config names. Classification has one model
    # per call the active strategy makes; every other field is a fixed path.
    targets: List[tuple] = [
        (f"{path}.model", call.get("model"))
        for path, call in _classification_calls(merged_config)
    ]
    for path in _CATALOG_MODEL_FIELDS:
        *parents, leaf = path.split(".")
        targets.append((path, _dict_at(merged_config, *parents).get(leaf)))
    for cls in merged_config.get("classes", []) or []:
        if not isinstance(cls, dict):
            continue
        class_name = cls.get(X_AWS_IDP_DOCUMENT_TYPE, "<unnamed>")
        for key in (
            X_AWS_IDP_EXTRACTION_MODEL,
            X_AWS_IDP_EXTRACTION_ESCALATION_MODEL,
            X_AWS_IDP_CONFIDENCE_ESCALATION_MODEL,
        ):
            targets.append((f"Class '{class_name}' {key}", cls.get(key)))
        llm_judge_models(cls, "", class_name)

    return targets


def _validate_model_ids(merged_config: Dict[str, Any], result: Dict[str, Any]) -> None:
    """
    Validate Bedrock model IDs against pricing.yaml.

    Checks every model ID the config names: each classification call the active
    strategy makes, every path in ``_CATALOG_MODEL_FIELDS``, the per-class
    extraction, extraction-escalation and confidence-escalation overrides, and the
    ``model`` of any field's LLM-comparator method-config. An ID
    is compared as written, so surrounding whitespace or upper case is reported
    like any other typo — the Bedrock client sends it on unchanged.

    A model may be named by ARN rather than by bare model ID — GovCloud
    requires an account-scoped inference-profile ARN, and provisioned-throughput
    or application-inference-profile deployments are ARN-only everywhere. ARNs
    are reduced to the model ID they name before the catalog lookup.

    Three outcomes for a value that doesn't match the catalog:

    - **Bare model ID → error.** That's a typo; nothing else it could be.
    - **ARN whose resolved resource has model-ID *shape*** (contains a ``.``
      and isn't a UUID) **→ error.** It looks like a model ID and still doesn't
      match, so the likely cause is a typo in the ARN's resource-id, partition
      or account. It is also, by construction, a model with no
      ``config_library/pricing.yaml`` entry — so cost reporting would be broken
      for it regardless. To use a model newer than this release, add it to
      ``config_library/pricing.yaml`` (see ``.claude/skills/add-model/SKILL.md``,
      which requires that entry anyway).
    - **ARN whose resolved resource is opaque** (an application-inference-profile
      UUID, a provisioned-model name — no ``.``, or UUID-shaped) **→ warning.**
      Its underlying model can't be determined without a Bedrock API call, so
      it's unverifiable, not wrong.

    Note this whole function is a no-op when ``config_library/pricing.yaml``
    isn't on disk: ``_load_valid_bedrock_models`` returns an empty set and we
    return early. So the strict paths above only fire from a repository
    checkout — the CLI/SDK run from source, and CI — not from a
    pip-installed ``idp_common`` in a Lambda.
    """
    valid_models = _load_valid_bedrock_models()
    if not valid_models:
        # Can't validate - skip silently
        return

    targets = _model_id_targets(merged_config)

    for label, model_id in targets:
        if not model_id or not isinstance(model_id, str):
            continue

        resolved = resolve_model_id_from_arn(model_id)

        # Retired first, and on its own merits. A model past its AWS end-of-life
        # date is inaccessible in every region, so pinning it is a pre-flight
        # error rather than something to discover two stages into a document
        # (#708). This used to work only as a side effect: the retired model was
        # deleted from pricing.yaml, so it fell out of `valid_models` below. That
        # coupling cannot survive a model whose pricing entry must be RETAINED so
        # historical cost reports still resolve its rate — see
        # config/retired_models.py.
        retirement = retirement_of(resolved)
        if retirement is not None:
            result["valid"] = False
            result["errors"].append(
                f"{label} has invalid model ID: {model_id} reached "
                f"end of life on {retirement['eol']} and is no longer available in "
                f"any region — every call returns ResourceNotFoundException. "
                f"Choose a current model. Verify with: {retirement['verify']}"
            )
            continue

        if resolved in valid_models:
            continue

        if model_id.startswith("arn:"):
            # Distinguish an unverifiable opaque resource (a legitimate
            # application-inference-profile UUID / provisioned-throughput ARN
            # whose underlying model can only be known via a Bedrock API call)
            # from a probably-typo'd ARN whose resource DOES look like a
            # model ID but doesn't match anything in valid_models. Round-7
            # review fix; round-9 cleanup: dropped dead
            # ``resolved.startswith("application-inference-profile/")`` and
            # ``"provisioned-model/"`` guards — ``resolve_model_id_from_arn``
            # strips those type prefixes, so ``resolved`` never carries
            # them. UUIDs (which lack dots) fall through to the warning
            # path naturally via the ``"." in resolved`` check.
            _looks_like_model_id_shape = "." in resolved and not _looks_like_uuid(
                resolved
            )
            if _looks_like_model_id_shape:
                # The ARN resolved to a string that looks like a model ID
                # (has family.name shape) but doesn't match — treat as a typo.
                result["valid"] = False
                result["errors"].append(
                    f"{label} names a Bedrock ARN whose resolved "
                    f"model ID ({resolved!r}) is not a known Bedrock model. This is "
                    f"most likely a typo in the ARN's resource-id, partition, or "
                    f"account. Full ARN: {model_id}"
                )
                continue
            result["warnings"].append(
                f"{label} names a Bedrock ARN whose underlying "
                f"model can't be determined offline: {model_id}. Cost reporting "
                f"needs a matching entry in config_library/pricing.yaml."
            )
            continue

        result["valid"] = False
        result["errors"].append(
            f"{label} has invalid model ID: {model_id}. "
            f"Verify the model name is correct and ensure it's enabled in the Bedrock console. "
            f"Check config_library/pricing.yaml for valid model IDs."
        )


#: Embedding-model fields, judged by the Region check although the catalog check
#: leaves them out: they carry geography prefixes like any other model field
#: (``us.cohere.embed-v4:0``), and the reason they are absent from
#: ``_CATALOG_MODEL_FIELDS`` (Titan Multimodal Embeddings has no pricing entry) is
#: about the catalog, not about where a profile can be called from.
_REGION_ONLY_MODEL_FIELDS: Tuple[str, ...] = (
    "classification.split_then_classify.section_classification.embeddings.model",
    "discovery.multi_document.embedding_model_id",
)


def _region_targets(config: Dict[str, Any]) -> List[tuple]:
    """``_model_id_targets`` plus the embedding fields the Region check reads."""
    targets = _model_id_targets(config)
    for path in _REGION_ONLY_MODEL_FIELDS:
        *parents, leaf = path.split(".")
        targets.append((path, _dict_at(config, *parents).get(leaf)))
    return targets


def model_region_findings(
    merged_config: Dict[str, Any], region: Optional[str], written: Any
) -> List[str]:
    """One message per model field ``written`` sets to an ID ``region`` cannot call.

    A cross-Region inference profile is callable only from its geography's source
    Regions, so a configuration naming ``eu.amazon.nova-2-lite-v1:0`` for a stack in
    ``us-east-1`` fails every call with ``ValidationException: The provided model
    identifier is invalid``. Which prefixes a Region can call is
    ``idp_common.regional_models.CALLABLE_GEOGRAPHIES``, the table the deploy-time
    picklist filter applies. ``global.`` profiles, unprefixed ids, and any Region
    outside that table produce nothing, as does an empty ``region``.

    The fields are read from ``merged_config``, so only the classification calls
    the active strategy makes are judged, but a field is judged only when
    ``written`` (the configuration or delta as submitted, in the current format)
    sets that same field to that same value. Everything else in ``merged_config``
    came from defaults the submitter did not choose, and locally those are the
    shipped ``us.`` system defaults, which a deployed EU stack never uses: its
    ``default`` profile was rewritten to ``eu.`` ids at deploy time. Matching by
    value instead of by field would judge, and name, every default that happens to
    hold a value the file mentions anywhere, even in a description.

    An ARN is reduced to the model ID it names first, as ``_validate_model_ids``
    does; an application-inference-profile ARN reduces to an opaque id with no
    prefix and is not judged.
    """
    from idp_common.regional_models import uncallable_geography

    if not region or not isinstance(written, dict):
        return []
    # (label, value) pairs the submission itself sets. Per-class labels come from
    # the submitted classes; a dotted label is also looked up by path, because the
    # submission alone may not select the strategy its classification call uses.
    submitted = {
        (label, value)
        for label, value in _region_targets(written)
        if isinstance(value, str)
    }
    findings: List[str] = []
    for label, model_id in _region_targets(merged_config):
        if not model_id or not isinstance(model_id, str):
            continue
        if (label, model_id) not in submitted:
            *parents, leaf = label.split(".")
            if label.startswith("Class ") or (
                _dict_at(written, *parents).get(leaf) != model_id
            ):
                continue
        prefix = uncallable_geography(resolve_model_id_from_arn(model_id), region)
        if prefix is None:
            continue
        findings.append(
            f"{label} names {model_id}, a '{prefix}' cross-Region inference "
            f"profile, which cannot be called from {region}: every call fails "
            f"with ValidationException (invalid model identifier). Use the "
            f"profile for this Region's geography, a 'global.' profile, or the "
            f"unprefixed model ID."
        )
    return findings


def _validate_model_regions(
    merged_config: Dict[str, Any],
    result: Dict[str, Any],
    region: Optional[str],
    written: Any,
) -> None:
    """Refuse a model ID whose geography prefix ``region`` cannot call.

    An error rather than a warning, like a retired model: every call made with
    such an id fails, in every Region of the stack's geography. A configuration
    can still process documents today while naming one in a field its mode never
    calls (``chat.model``, the rule-validation models while rule validation is
    off), and that configuration is now refused, as the catalog check already
    refuses an unknown id in the same field. The check runs only when the caller
    names the stack's Region (``validate_config(region=...)``); with none, nothing
    here is known about where the configuration will run, and nothing is reported.
    """
    findings = model_region_findings(merged_config, region, written)
    if findings:
        result["valid"] = False
        result["errors"].extend(findings)


def _looks_like_uuid(value: str) -> bool:
    """Heuristic — reject values that look like a UUID (opaque application
    inference profile IDs) from being treated as typo'd model IDs."""
    import re

    return bool(
        re.match(
            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
            value,
            re.I,
        )
    )


def _validate_agentic_openai(
    merged_config: Dict[str, Any],
    result: Dict[str, Any],
    *,
    agentic: bool,
    escalates: bool,
    escalation_model: Optional[str],
) -> None:
    """Error when an OpenAI GPT-5.x model is paired with agentic extraction.

    OpenAI Responses models (openai.gpt-5.*) are served via the bedrock-mantle
    endpoint and are incompatible with the Converse-based agentic (Strands)
    extraction path. This is a hard validation error (rather than a silent
    runtime fallback) so the misconfiguration surfaces at config time instead
    of failing obscurely mid-processing.

    ``agentic`` is whether extraction will actually run the agentic path, and the
    caller takes it from the validated ``IDPConfig`` — the value the runtime reads.
    It is a parameter rather than something read here because the merged dict
    cannot answer it: ``extraction.mode`` decides the path and overrides
    ``extraction.agentic.enabled`` whenever it is set, so ``mode: advanced`` with
    no ``agentic`` block is agentic, and ``mode: simple`` with
    ``agentic.enabled: true`` is not. Reading the raw flag got both wrong.

    NOTE this gate is about the ROUTE, not the vendor: ``openai.gpt-6-astra``
    reaches Converse and emits ``toolUse``, so it is allowed for agentic
    extraction. The predicate is ``is_openai_responses_model`` precisely so it
    tracks the mantle route rather than the "openai." prefix.

    The escalation model is held to the same rule, because agentic escalation
    (``ExtractionService._escalate_failing_fields``) calls the same Strands
    ``structured_output`` with it. ``escalates`` is whether that call can happen at
    all — validation enabled and ``fail_action: escalate`` — and is taken from the
    validated model for the same reason ``agentic`` is. Simple-mode escalation is a
    plain ``bedrock.invoke_model`` call, which routes GPT-5.x through the Responses
    API, so nothing is refused there. An unset escalation model falls back to the
    extraction model, which the checks above already cover. Without this check the
    runtime caught the Strands ``ValueError``, kept the unescalated result and
    recorded the reason only in the section's metadata.
    """
    from idp_common.bedrock.openai_responses import is_openai_responses_model
    from idp_common.config.schema_constants import (
        X_AWS_IDP_EXTRACTION_ESCALATION_MODEL,
        X_AWS_IDP_EXTRACTION_MODEL,
    )

    if not agentic:
        return
    extraction = merged_config.get("extraction", {})
    if not isinstance(extraction, dict):
        return

    # Global extraction model
    global_model = extraction.get("model")
    if global_model and is_openai_responses_model(global_model):
        result["valid"] = False
        result["errors"].append(
            f"extraction.model '{global_model}' is an OpenAI Responses model, which "
            "is NOT compatible with agentic extraction (extraction.mode: advanced). "
            "Set extraction.mode to 'simple' or choose a Converse model — Claude, "
            "Amazon Nova Pro (not Nova Lite, which fails mid-stream on this path; "
            "see docs/extraction-and-confidence.md), xAI Grok, or OpenAI GPT-6 "
            "Astra support agentic extraction."
        )

    # Per-class extraction model overrides
    for cls in merged_config.get("classes", []) or []:
        if not isinstance(cls, dict):
            continue
        override = cls.get(X_AWS_IDP_EXTRACTION_MODEL)
        if override and is_openai_responses_model(override):
            class_name = cls.get("x-aws-idp-document-type", "<unnamed>")
            result["valid"] = False
            result["errors"].append(
                f"Class '{class_name}' overrides extraction with OpenAI Responses "
                f"model '{override}', which is NOT compatible with agentic extraction "
                "(extraction.mode: advanced). Set extraction.mode to 'simple' or "
                "choose a Converse model for this class — Claude, Amazon Nova "
                "Premier/Pro (not Nova Lite, which fails mid-stream on this path; "
                "see docs/extraction-and-confidence.md), xAI Grok, or OpenAI GPT-6 "
                "Astra support agentic extraction."
            )

    if not escalates:
        return
    escalation_remedy = (
        "Escalation in agentic extraction (extraction.mode: advanced) runs the "
        "same agent loop. Choose a Converse escalation model — Claude, Amazon Nova "
        "Premier/Pro, xAI Grok or OpenAI GPT-6 Astra — or set "
        "extraction.validation.fail_action to 'warn' or 'reject', or set "
        "extraction.mode to 'simple', where escalation is a plain model call that "
        "OpenAI GPT-5.x supports."
    )
    if escalation_model and is_openai_responses_model(escalation_model):
        result["valid"] = False
        result["errors"].append(
            f"extraction.validation.escalation_model '{escalation_model}' is an "
            "OpenAI Responses model, which is NOT compatible with agentic "
            f"extraction. {escalation_remedy}"
        )
    for cls in merged_config.get("classes", []) or []:
        if not isinstance(cls, dict):
            continue
        override = cls.get(X_AWS_IDP_EXTRACTION_ESCALATION_MODEL)
        if override and is_openai_responses_model(override):
            class_name = cls.get("x-aws-idp-document-type", "<unnamed>")
            result["valid"] = False
            result["errors"].append(
                f"Class '{class_name}' overrides the extraction escalation model "
                f"with OpenAI Responses model '{override}', which is NOT compatible "
                f"with agentic extraction. {escalation_remedy}"
            )


def _validate_discovery_openai(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Error when a model that can't take ``document`` blocks is set for discovery.

    Discovery ingests whole PDFs via Converse ``document`` content blocks. Three
    families accept text + image only — OpenAI GPT-5.x (bedrock-mantle Responses
    API), xAI Grok and OpenAI GPT-6 Astra (both reject the block outright on
    Converse) — so routing any of them here would silently drop the document.
    Reject at config time. (None are offered in the discovery picklists.)
    """
    from idp_common.bedrock.client import document_blocks_unsupported_reason

    discovery = merged_config.get("discovery", {})
    if not isinstance(discovery, dict):
        return

    # Sub-sections that carry a per-section model: model_id for the class/auto
    # discovery sections, model for rules discovery.
    checks = [
        (
            "discovery.without_ground_truth.model_id",
            discovery.get("without_ground_truth", {}),
            "model_id",
        ),
        (
            "discovery.with_ground_truth.model_id",
            discovery.get("with_ground_truth", {}),
            "model_id",
        ),
        ("discovery.auto_split.model_id", discovery.get("auto_split", {}), "model_id"),
        ("discovery.rules.model", discovery.get("rules", {}), "model"),
    ]
    for label, section, field in checks:
        if not isinstance(section, dict):
            continue
        model_id = section.get(field)
        reason = document_blocks_unsupported_reason(model_id) if model_id else None
        if reason:
            result["valid"] = False
            result["errors"].append(
                f"{label} is set to '{model_id}', which is NOT supported for "
                f"discovery — {reason}, but discovery sends whole-PDF document "
                "blocks. Choose an Anthropic or Nova model."
            )


def _validate_multi_doc_discovery_forced_tool(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Error when a model that rejects a forced ``toolChoice`` is set for cluster analysis.

    ``discovery.multi_document.analysis_model_id`` drives the one path in this
    repository that asks Strands for structured output
    (``discovery_agent.py``: ``agent(message, structured_output_model=...)``). Strands
    tries ``toolChoice: auto`` first and, when the model answers in prose instead of
    calling the tool, **retries with** ``toolChoice: {"any": {}}``
    (``event_loop.py`` -> ``set_forced_mode()``). A model that rejects forcing gets a
    400 on that retry.

    That failure mode is why this is a config-time error rather than a runtime
    fallback: it is **intermittent by construction**. Whether a given cluster needs the
    forced retry depends on how the model chose to answer, so the model would appear to
    work, then lose one cluster's analysis with a message that does not say why. There
    is also nothing to fall back to here — unlike extraction's forced tool, which has a
    prose schema behind it, structured output *is* the interface.

    Kept separate from :func:`_validate_discovery_openai` rather than folded into it
    because the two ask different questions about different config keys. That function
    is about ``document`` blocks on the whole-PDF discovery sections; this one is about
    tool forcing on the clustering section, which takes neither documents nor the same
    key. One function answering both would have to state a reason true of neither.
    """
    from idp_common.bedrock.client import forced_tool_choice_unsupported_reason

    discovery = merged_config.get("discovery", {})
    if not isinstance(discovery, dict):
        return
    multi_doc = discovery.get("multi_document", {})
    if not isinstance(multi_doc, dict):
        return

    model_id = multi_doc.get("analysis_model_id")
    reason = forced_tool_choice_unsupported_reason(model_id) if model_id else None
    if reason:
        result["valid"] = False
        result["errors"].append(
            f"discovery.multi_document.analysis_model_id is set to '{model_id}', "
            f"which is NOT supported for multi-document discovery — {reason}. Cluster "
            "analysis requests structured output, and the agent framework forces the "
            "tool call when the model answers in prose, so this would fail "
            "intermittently rather than consistently. Choose another Anthropic or Nova "
            "model."
        )


def _validate_stored_patterns(
    config: Any, result: Dict[str, Any], stored_patterns: Sequence[Any] = ()
) -> None:
    """Error for each document name or page-content pattern in ``config`` that is
    too long or does not compile, unless ``stored_patterns`` already holds it on
    the same entry.

    The same rule refuses a profile save (``ConfigurationManager``); see
    ``stored_patterns.pattern_refusals``.
    """
    from idp_common.config.stored_patterns import pattern_refusals

    refusals = pattern_refusals(config, stored_patterns)
    if refusals:
        result["valid"] = False
        result["errors"].extend(f"Invalid pattern: {r}" for r in refusals)


def _validate_multi_doc_analysis_not_hook(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Error when ``discovery.multi_document.analysis_model_id`` is ``LambdaHook``.

    The cluster analysis agent has no hook path, so that value is sent to Bedrock
    as a model id and every analysis fails (#2778). The same rule refuses a
    profile save that sets it (``ConfigurationManager``) and a multi-document
    discovery job whose profile has it (``startMultiDocDiscovery``).
    """
    from idp_common.config.lambda_hook_coverage import multi_doc_analysis_hook_refusal

    refusal = multi_doc_analysis_hook_refusal(merged_config)
    if refusal:
        result["valid"] = False
        result["errors"].append(refusal)


def _dict_at(root: Any, *path: str) -> Dict[str, Any]:
    node = root
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else {}


def _nested_classification(merged_config: Dict[str, Any]) -> Dict[str, Any]:
    """The config with its classification block in the nested (0.9) shape.

    ``validate_config`` hands these validators an already-migrated merge, so this
    is normally the identity. It is here so a caller passing a flat block gets
    its settings checked rather than silently skipped.
    """
    from idp_common.config.migrations.v08_to_v09 import migrate_v08_to_v09

    return migrate_v08_to_v09(merged_config)


def _classification_is_split_then_classify(merged_config: Dict[str, Any]) -> bool:
    strategy = _dict_at(merged_config, "classification").get("strategy")
    return str(strategy or "").strip().lower() == "split_then_classify"


def _classification_calls(merged_config: Dict[str, Any]) -> List[tuple]:
    """``(path, settings)`` for each model call the active strategy makes.

    Classification settings live inside the call that uses them (config format
    0.9), so a validator reading ``classification.model`` would find nothing and
    pass everything. Only the active strategy's calls are returned: a setting
    the selected strategy never sends cannot fail a document, and refusing to
    save over it would block an unrelated edit.
    """
    merged_config = _nested_classification(merged_config)
    if _classification_is_split_then_classify(merged_config):
        paths = [
            ("split_then_classify", "splitting", "llm"),
            ("split_then_classify", "section_classification", "llm"),
        ]
    else:
        paths = [("combined", "llm")]
    return [
        (
            "classification." + ".".join(path),
            _dict_at(merged_config, "classification", *path),
        )
        for path in paths
    ]


def _classification_task_prompts(merged_config: Dict[str, Any]) -> List[tuple]:
    """``(path, task_prompt, modality)`` for each prompt the active strategy sends.

    The call's ``modality`` comes along because the placeholder rule cannot be
    answered from the prompt alone: ``modality.images: true`` adds an image
    placeholder to a prompt that has none, and ``modality.text: true`` does the same
    for text, so a prompt carrying neither placeholder is correct when either flag is
    on. Reporting it as an error regardless made ``idp-cli config-validate`` refuse a
    configuration the editor saves and the service runs.
    """
    merged_config = _nested_classification(merged_config)
    cls = _dict_at(merged_config, "classification")

    def reader(*path: str) -> tuple:
        block = _dict_at(cls, *path)
        granularity = str(block.get("granularity") or "page").strip().lower()
        side = "packet" if granularity == "packet" else "page"
        # The prompt sits under page/packet; the modality is on the llm block, which
        # for the combined call is a sibling of them and for the splitting call is
        # `block` itself.
        llm = block if path[-1] == "llm" else _dict_at(block, "llm")
        return (
            "classification." + ".".join(path + (side, "task_prompt")),
            _dict_at(block, side).get("task_prompt", ""),
            _dict_at(llm, "modality"),
        )

    if _classification_is_split_then_classify(merged_config):
        section_llm = _dict_at(
            cls, "split_then_classify", "section_classification", "llm"
        )
        return [
            reader("split_then_classify", "splitting", "llm"),
            (
                "classification.split_then_classify.section_classification.llm.task_prompt",
                section_llm.get("task_prompt", ""),
                _dict_at(section_llm, "modality"),
            ),
        ]
    return [reader("combined")]


def _modality_supplies_content(modality: Dict[str, Any]) -> bool:
    """True when a flag is explicitly ON, so content is sent whatever the prompt says.

    Only an affirmative value counts. Empty means "infer from the prompt", which is
    exactly the case the placeholder rule is about.
    """
    return any(
        str(modality.get(flag, "")).strip().lower() in ("true", "yes", "y", "on", "1")
        for flag in ("text", "images")
    )


def _confidence_pass_can_run(merged_config: Dict[str, Any]) -> bool:
    """False only when the confidence block turns scoring off.

    Read through ``ConfidenceConfig`` rather than by re-reading ``mode`` and
    ``enabled`` here: the model is what the runtime reads, and it folds the legacy
    ``enabled: false`` into ``mode: off``. ``integrated`` still counts as able to run,
    because simple extraction scores a class with list fields in the separate pass
    even then. ``validate_config`` calls this only after ``IDPConfig`` has accepted
    the merged configuration, so the block validates here.
    """
    from idp_common.config.models import ConfidenceConfig

    return ConfidenceConfig.model_validate(
        _dict_at(merged_config, "extraction", "confidence")
    ).enabled


def _validate_confidence_prompt_as_sent(
    validated: Any, merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Refuse a confidence prompt ``AssessmentService`` would refuse on every document.

    The prompt judged is the one the separate confidence pass sends: built the way
    the runtime builds it, from the validated configuration with prompt comments
    removed (``without_prompt_comments``), through ``select_confidence_task_prompt``,
    which appends ``extraction.geometry.task_prompt_bbox`` in the LLM-box geometry
    modes. The service refuses an empty prompt ("task_prompt is required"), and
    this does too: the placeholder check above skips an empty one, so an explicit
    ``""`` used to pass. When the prompt carries ``{DOCUMENT_IMAGE}`` the service applies
    ``document_image_placeholder_error`` to it, and this applies the same rule.
    Classification and extraction prompts get the same rule from
    ``_validate_document_image_placeholders``.

    Skipped when the confidence block turns scoring off, as the placeholder check
    above is, because the prompt is then never sent.
    """
    if not _confidence_pass_can_run(merged_config):
        return

    from idp_common.config import without_prompt_comments
    from idp_common.document_image_placeholder import (
        DOCUMENT_IMAGE_PLACEHOLDER,
        document_image_placeholder_error,
    )
    from idp_common.extraction.prompt_assembly import (
        geometry_requires_llm_boxes,
        select_confidence_task_prompt,
    )

    extraction = without_prompt_comments(validated, as_model=True).extraction
    prompt = select_confidence_task_prompt(extraction)
    path = "extraction.confidence.task_prompt"
    if geometry_requires_llm_boxes(extraction.geometry.mode):
        path += " (with extraction.geometry.task_prompt_bbox appended)"

    if not prompt:
        # The service's own test (``if not prompt_template``), so an empty prompt,
        # or one holding nothing but a comment, is refused and whitespace is left
        # to the placeholder check above. An absent prompt never reaches here: the
        # merge fills it from the system defaults.
        result["valid"] = False
        result["errors"].append(
            f"{path} is empty, and the confidence pass refuses a document when "
            "it has no prompt. Remove the key to use the system default prompt."
        )
        return

    if DOCUMENT_IMAGE_PLACEHOLDER in prompt:
        error = document_image_placeholder_error(prompt)
        if error:
            result["valid"] = False
            result["errors"].append(
                f"{path}: {error} The confidence pass refuses a document otherwise."
            )


def _validate_document_image_placeholders(
    validated: Any, sent_prompts: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Refuse a classification or extraction prompt that repeats ``{DOCUMENT_IMAGE}``.

    Both services refuse such a prompt on every document
    (``check_document_image_placeholder``), so this refuses it before it is used.
    The prompts judged are the ones sent, with prompt comments removed:

    - classification: each prompt the active strategy sends
      (``_classification_task_prompts``), judged as
      ``classification_task_prompt_as_sent`` returns it — the function the service
      builds the prompt with, so the modality rewrite and the class-confidence
      block it splices in are counted exactly as the service counts them. The
      section-classification prompt is skipped when the decision model labels
      every section (``section_prompt_can_be_sent``), because it is then never
      sent. An empty prompt is judged as the shipped one the service sends in its
      place (``shipped_classification_prompt``), except the combined page prompt,
      which has no such fallback.
    - extraction: the prompt ``select_extraction_task_prompt`` chooses, both with
      and without integrated confidence (a Simple section on a class with list
      fields falls back to the plain prompt), and each class's
      ``x-aws-idp-extraction-task-prompt``, which replaces it for that class.
    """
    from idp_common.classification.service import (
        STAGE_CLASSIFICATION,
        STAGE_SECTION_CLASSIFICATION,
        STAGE_SPLITTING,
        classification_task_prompt_as_sent,
        shipped_classification_prompt,
    )
    from idp_common.config import without_prompt_comments
    from idp_common.config.schema_constants import (
        ID_FIELD,
        X_AWS_IDP_DOCUMENT_TYPE,
        X_AWS_IDP_EXTRACTION_TASK_PROMPT,
    )
    from idp_common.document_image_placeholder import (
        DOCUMENT_IMAGE_PLACEHOLDER,
        document_image_placeholder_error,
        section_prompt_can_be_sent,
    )
    from idp_common.extraction.prompt_assembly import select_extraction_task_prompt

    section = validated.classification.split_then_classify.section_classification
    section_sent = section_prompt_can_be_sent(
        section.method, section.low_confidence.on_low_confidence
    )
    num_classes = len(sent_prompts.get("classes") or [])
    judged: List[tuple] = []
    for path, prompt, _ in _classification_task_prompts(sent_prompts):
        if path.startswith(
            "classification.split_then_classify.section_classification."
        ):
            if not section_sent:
                continue  # the decision model labels every section; never sent
            stage = STAGE_SECTION_CLASSIFICATION
        elif path.startswith("classification.split_then_classify.splitting."):
            stage = STAGE_SPLITTING
        else:
            stage = STAGE_CLASSIFICATION
        if not prompt and not path.startswith("classification.combined.page."):
            # An empty stage prompt is sent as the shipped one (``_stage_prompt``);
            # only the combined page prompt has no fallback.
            prompt = shipped_classification_prompt(*path.split(".")[1:])
        if prompt:
            # What the service builds from the prompt before sending it.
            prompt = classification_task_prompt_as_sent(
                prompt, validated.classification, stage, num_classes
            )
        judged.append((path, prompt, "classification"))

    extraction = without_prompt_comments(validated, as_model=True).extraction
    plain = select_extraction_task_prompt(extraction, integrated_ok=False)
    judged.append(("extraction.task_prompt", plain, "extraction"))
    integrated = select_extraction_task_prompt(extraction)
    if integrated != plain:
        judged.append(
            (
                "the integrated-confidence extraction prompt "
                "(extraction.task_prompt_extraction_with_confidence or "
                "task_prompt_extraction_with_confidence_topk, with "
                "extraction.geometry.task_prompt_bbox appended in the LLM-box "
                "geometry modes)",
                integrated,
                "extraction",
            )
        )
    for cls in sent_prompts.get("classes") or []:
        if isinstance(cls, dict) and cls.get(X_AWS_IDP_EXTRACTION_TASK_PROMPT):
            cid = cls.get(ID_FIELD) or cls.get(X_AWS_IDP_DOCUMENT_TYPE) or "?"
            judged.append(
                (
                    f"class {cid} {X_AWS_IDP_EXTRACTION_TASK_PROMPT}",
                    cls[X_AWS_IDP_EXTRACTION_TASK_PROMPT],
                    "extraction",
                )
            )

    for path, prompt, service in judged:
        if not isinstance(prompt, str) or DOCUMENT_IMAGE_PLACEHOLDER not in prompt:
            continue
        error = document_image_placeholder_error(prompt)
        if error:
            result["valid"] = False
            result["errors"].append(
                f"{path}: {error} {service.capitalize()} refuses every document "
                "otherwise."
            )


def _validate_task_prompt_placeholders(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """
    Validate task_prompt placeholders for all pipeline sections.

    Checks for missing required placeholders that would cause silent failures
    when custom task_prompts are provided.

    Required placeholders by prompt:
    - ocr.task_prompt: {DOCUMENT_IMAGE}
    - classification: {DOCUMENT_TEXT} or {DOCUMENT_IMAGE}
    - extraction.task_prompt: {DOCUMENT_TEXT} or {DOCUMENT_IMAGE}, and the same of
      every class's x-aws-idp-extraction-task-prompt
      (``_validate_class_extraction_prompt_placeholders``)
    - extraction.confidence.task_prompt: {EXTRACTION_RESULTS}, and at least one of
      {DOCUMENT_TEXT}, {OCR_TEXT_CONFIDENCE} or {DOCUMENT_IMAGE}
    - summarization.task_prompt: {DOCUMENT_TEXT}, {EXTRACTION_RESULTS}

    The confidence prompt lives at ``extraction.confidence.task_prompt``. A pre-0.6
    ``assessment.task_prompt`` is not read here: ``validate_config`` checks the
    merged configuration, and the merge runs the migration chain, which moves that
    block under ``extraction.confidence`` and leaves no top-level ``assessment``.
    {DOCUMENT_IMAGE} alone is not required of it, because removing that placeholder
    is the documented way to make the confidence pass text-only (the assessment
    service attaches page images only when the prompt asks for them).
    """
    # Validation rules: (section, prompt path, ALL of these, at least ONE of these
    # (empty = no such requirement), message).
    validation_rules = [
        (
            "ocr",
            ("ocr",),
            ["{DOCUMENT_IMAGE}"],
            [],
            "ocr.task_prompt must include {DOCUMENT_IMAGE} placeholder. "
            "Without this placeholder, the OCR model will not receive the document image, "
            "resulting in OCR failures. "
            "Either add the required placeholder or remove task_prompt to use system defaults.",
        ),
        (
            "classification",
            ("classification",),
            [],
            ["{DOCUMENT_TEXT}", "{DOCUMENT_IMAGE}"],
            "{path} must include {DOCUMENT_TEXT} or {DOCUMENT_IMAGE} placeholder. "
            "Without these placeholders, the classification model will not receive document content, "
            "resulting in classification failures. "
            "Either add at least one required placeholder or remove task_prompt to use system defaults.",
        ),
        (
            "extraction",
            ("extraction",),
            [],
            ["{DOCUMENT_TEXT}", "{DOCUMENT_IMAGE}"],
            "extraction.task_prompt must include {DOCUMENT_TEXT} or {DOCUMENT_IMAGE} placeholder. "
            "Without these placeholders, the LLM will not receive document content from OCR, "
            "resulting in silent extraction failures. "
            "Either add at least one required placeholder or remove task_prompt to use system defaults.",
        ),
        (
            "confidence",
            ("extraction", "confidence"),
            ["{EXTRACTION_RESULTS}"],
            ["{DOCUMENT_TEXT}", "{OCR_TEXT_CONFIDENCE}", "{DOCUMENT_IMAGE}"],
            "extraction.confidence.task_prompt must include {EXTRACTION_RESULTS} and at least one of "
            "{DOCUMENT_TEXT}, {OCR_TEXT_CONFIDENCE} or {DOCUMENT_IMAGE}. "
            "Without them, the confidence model is not shown the values it is asked to score "
            "or the document to score them against. "
            "Either add the required placeholders or remove task_prompt to use system defaults.",
        ),
        (
            "summarization",
            ("summarization",),
            ["{DOCUMENT_TEXT}", "{EXTRACTION_RESULTS}"],
            [],
            "summarization.task_prompt must include {DOCUMENT_TEXT} and {EXTRACTION_RESULTS} placeholders. "
            "Without these placeholders, the summarization model cannot generate accurate summaries. "
            "Either add all required placeholders or remove task_prompt to use system defaults.",
        ),
    ]

    for section_name, prompt_path, all_of, any_of, error_message in validation_rules:
        section = _dict_at(merged_config, *prompt_path)
        if section_name == "classification":
            # One prompt per call the active strategy makes; see
            # `_classification_task_prompts`.
            prompts = _classification_task_prompts(merged_config)
        else:
            prompts = [
                (
                    ".".join(prompt_path + ("task_prompt",)),
                    section.get("task_prompt", ""),
                    {},
                )
            ]

        # Special case: OCR task_prompt is only used when backend is 'bedrock'
        if section_name == "ocr":
            ocr_backend = section.get("backend", "textract")
            if ocr_backend != "bedrock":
                # Skip OCR validation for non-bedrock backends (Textract doesn't use prompts)
                continue

        # Skip validation when the prompt is never sent.
        if section_name == "confidence" and not _confidence_pass_can_run(merged_config):
            continue
        if section_name == "summarization" and not section.get("enabled", True):
            continue

        for path, task_prompt, modality in prompts:
            if not task_prompt:
                continue
            if _modality_supplies_content(modality):
                # An explicit modality flag sends the content whether the prompt
                # asks for it or not, and the service normalises the prompt to
                # match. See `_classification_task_prompts`.
                continue
            validation_passed = all(p in task_prompt for p in all_of) and (
                not any_of or any(p in task_prompt for p in any_of)
            )

            if not validation_passed:
                result["valid"] = False
                # `replace`, not `format`: the messages hold literal braces.
                result["errors"].append(error_message.replace("{path}", path))


def _validate_class_extraction_prompt_placeholders(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Apply the ``extraction.task_prompt`` placeholder rule to every class prompt.

    A class's ``x-aws-idp-extraction-task-prompt`` replaces the configured
    extraction prompt for that class on every extraction path (Simple, single-pass
    Advanced and both sharded Advanced routes), so it needs the same
    ``{DOCUMENT_TEXT}`` or ``{DOCUMENT_IMAGE}`` placeholder: without one, the
    class's extraction requests carry no document content. The error names the
    class.

    An error, like the configured-prompt rule it mirrors, and for the same reason
    it is safe to raise: ``validate_config`` runs in ``idp-cli config-validate``,
    the SDK's validate operation and the validation ``config-upload`` performs
    before storing. Loading a configuration that is already stored does not run it,
    so a stored configuration keeps loading.

    ``merged_config`` is the comment-stripped configuration, so a placeholder
    written only inside a ``{# ... #}`` comment does not count, exactly as for the
    configured prompt. An empty class prompt (including one that was only a
    comment) is skipped, because the runtime then falls back to the configured
    prompt, which the rule above already judges.
    """
    from idp_common.config.schema_constants import (
        ID_FIELD,
        X_AWS_IDP_DOCUMENT_TYPE,
        X_AWS_IDP_EXTRACTION_TASK_PROMPT,
    )

    required_any = ("{DOCUMENT_TEXT}", "{DOCUMENT_IMAGE}")
    for cls in merged_config.get("classes") or []:
        if not isinstance(cls, dict):
            continue
        prompt = cls.get(X_AWS_IDP_EXTRACTION_TASK_PROMPT)
        if not isinstance(prompt, str) or not prompt:
            continue
        if any(p in prompt for p in required_any):
            continue
        cid = cls.get(ID_FIELD) or cls.get(X_AWS_IDP_DOCUMENT_TYPE) or "?"
        result["valid"] = False
        result["errors"].append(
            f"class {cid} {X_AWS_IDP_EXTRACTION_TASK_PROMPT} must include "
            "{DOCUMENT_TEXT} or {DOCUMENT_IMAGE} placeholder. This prompt replaces "
            "extraction.task_prompt for the class, so without these placeholders "
            "the LLM will not receive document content for this class, resulting "
            "in silent extraction failures. Either add at least one required "
            f"placeholder or remove {X_AWS_IDP_EXTRACTION_TASK_PROMPT} to use the "
            "configured extraction prompt."
        )


def _validate_fallback_class(validated: Any, result: Dict[str, Any]) -> None:
    """Warn when ``classification.fallback_class`` names no configured class.

    The fallback is the class a page or section is given when its class cannot be
    decided (validation retries ran out, or a non-LLM section classifier was not
    confident). The built-in ``unclassified`` is the default and every shipped
    preset uses it; any other name has to be one of the configured classes for the
    pages it lands on to have an extraction schema. A name no class declares (a
    typo, a renamed class, or a catch-all such as ``other`` that was never
    defined) is stored on the section as written, and extraction then has nothing
    to extract against, so those pages yield no data.

    A warning, not an error: extraction treats a section carrying the configured
    fallback the way it treats ``unclassified`` (no fields, no error), so such a
    configuration runs today and an error would make ``idp-cli config-upload``
    refuse it. The check reads the validated model, so a pre-0.9
    ``invalidClassFallback`` is judged after it was migrated, and compares names
    exactly, as the classification service does. A class list in the legacy
    ``name``/``attributes`` format is converted first, as
    ``ConfigurationRecord.from_dynamodb_item`` converts it before the service
    reads it; ``IDPConfig.model_validate`` alone does not.
    """
    from difflib import get_close_matches

    from idp_common.config.migration import is_legacy_format, migrate_legacy_to_schema
    from idp_common.config.schema_constants import (
        UNCLASSIFIED_CLASS,
        X_AWS_IDP_DOCUMENT_TYPE,
    )

    fallback = validated.classification.fallback_class
    if fallback == UNCLASSIFIED_CLASS:
        return
    classes = list(validated.classes or [])
    if classes and is_legacy_format(classes):
        classes = migrate_legacy_to_schema(classes)
    names = [
        str(c.get(X_AWS_IDP_DOCUMENT_TYPE))
        for c in classes
        if isinstance(c, dict) and c.get(X_AWS_IDP_DOCUMENT_TYPE)
    ]
    if fallback in names:
        return
    by_lower = {n.lower(): n for n in names}
    near = by_lower.get(fallback.lower()) or next(
        iter(get_close_matches(fallback, names, n=1, cutoff=0.8)), None
    )
    hint = f" Did you mean '{near}'?" if near else ""
    result["warnings"].append(
        f"classification.fallback_class '{fallback}' (invalidClassFallback in the "
        f"pre-0.9 layout) is not one of the configured "
        f"classes, so a page or section given the fallback has no extraction "
        f"schema and nothing is extracted from it. Name a configured class, or use "
        f"the built-in '{UNCLASSIFIED_CLASS}'.{hint}"
    )


def _validate_page_order(validated: Any, result: Dict[str, Any]) -> None:
    """Warn when ``document_shape.pageOrder: printed_page_numbers`` cannot act.

    The page numbers are read from the OCR text classification already has, so the
    setting does nothing with no OCR text (``ocr.backend: none``) and nothing in
    Blueprint mode, where the pipeline's classification step does not run. Neither is
    an error: the documents are still classified, in scan order. The first case
    also records a ``classification_page_order_not_applied`` warning on every
    multi-page document, which is the cost worth knowing before saving it.
    """
    if validated.classification.document_shape.pageOrder != "printed_page_numbers":
        return
    if validated.use_aws_blueprints:
        result["warnings"].append(
            "classification.document_shape.pageOrder is 'printed_page_numbers', "
            "but use_aws_blueprints is true and Blueprint mode does not run the classification step "
            "that reads page numbers, so pages keep their scan order."
        )
    elif str(validated.ocr.backend).lower() == "none":
        result["warnings"].append(
            "classification.document_shape.pageOrder is 'printed_page_numbers', "
            "but ocr.backend is 'none', so there is no OCR text to read page numbers "
            "from: every multi-page document keeps its scan order and carries a "
            "classification_page_order_not_applied warning."
        )


def _validate_agentic_flag_against_mode(
    config: Dict[str, Any], validated: Any, result: Dict[str, Any]
) -> None:
    """Warn when ``agentic.enabled: true`` is overridden by ``extraction.mode``.

    ``extraction.mode`` decides the extraction path whenever it is set, and
    ``agentic.enabled`` is derived from it (``reconcile_mode_and_agentic``). A
    configuration downloaded in full carries ``mode: simple``, so adding
    ``agentic.enabled: true`` to it runs simple extraction, and nothing in a result
    says so except ``extraction_method: traditional``.

    Only that direction is reported. The same full download also carries
    ``agentic.enabled: false``, so following the documented fix, setting
    ``mode: advanced``, submits a false flag beside an advanced mode, and a warning
    there would tell the author to undo a correct edit. The flag is read with the
    migration's ``_coerce_bool``, which agrees with how Pydantic parses it.
    """
    from idp_common.config.migrations.v05_to_v06 import _coerce_bool

    extraction = config.get("extraction")
    agentic = extraction.get("agentic") if isinstance(extraction, dict) else None
    if not isinstance(agentic, dict) or agentic.get("enabled") is None:
        return
    if not _coerce_bool(agentic["enabled"]) or validated.extraction.agentic.enabled:
        return
    result["warnings"].append(
        "extraction.agentic.enabled is true, but extraction.mode is "
        f"'{validated.extraction.mode}', and the mode decides the extraction path, so "
        "extraction will run in simple mode. Set extraction.mode: advanced to run "
        "advanced extraction."
    )


def _validate_schema_fields(
    classes: List[Dict[str, Any]], result: Dict[str, Any]
) -> None:
    """
    Validate JSON Schema fields in document class definitions.

    Checks for:
    - Non-standard JSON Schema keywords that may be ignored
    - Use of 'data_type' field (not in JSON Schema spec)
    """
    # Standard JSON Schema keywords (Draft 2020-12)
    ALLOWED_KEYWORDS = {
        # Core keywords
        "$schema",
        "$id",
        "$ref",
        "$defs",
        "$anchor",
        "$dynamicRef",
        "$dynamicAnchor",
        "$vocabulary",
        "$comment",
        # Type keywords
        "type",
        "enum",
        "const",
        # Structure keywords
        "properties",
        "patternProperties",
        "additionalProperties",
        "propertyNames",
        "items",
        "prefixItems",
        "contains",
        "additionalItems",
        "unevaluatedProperties",
        "unevaluatedItems",
        # Validation keywords
        "required",
        "dependentRequired",
        "dependentSchemas",
        "if",
        "then",
        "else",
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        # String validation
        "minLength",
        "maxLength",
        "pattern",
        "format",
        # Numeric validation
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        # Array validation
        "minItems",
        "maxItems",
        "uniqueItems",
        "minContains",
        "maxContains",
        # Object validation
        "minProperties",
        "maxProperties",
        # Metadata
        "title",
        "description",
        "default",
        "examples",
        "readOnly",
        "writeOnly",
        "deprecated",
        # Content keywords
        "contentMediaType",
        "contentEncoding",
        "contentSchema",
    }

    # AWS IDP-specific extensions (allowed)
    IDP_EXTENSIONS = {
        "x-aws-idp-confidence-threshold",
        "x-aws-idp-evaluation-method",
        "x-aws-idp-evaluation-threshold",
        "x-aws-idp-evaluation-weight",
        "x-aws-idp-document-type",
        "x-aws-idp-list-item-description",
        "x-aws-idp-page-types",
        "x-aws-idp-source-page-types",
        "x-aws-idp-instance-array",
        "x-aws-idp-row-key",
    }

    non_standard_fields = {}

    for class_idx, doc_class in enumerate(classes):
        _check_schema_properties(
            doc_class.get("properties", {}),
            f"classes[{class_idx}]",
            ALLOWED_KEYWORDS,
            IDP_EXTENSIONS,
            non_standard_fields,
        )

        # Also check $defs
        for def_name, def_schema in doc_class.get("$defs", {}).items():
            _check_schema_properties(
                def_schema.get("properties", {}),
                f"classes[{class_idx}].$defs.{def_name}",
                ALLOWED_KEYWORDS,
                IDP_EXTENSIONS,
                non_standard_fields,
            )

    # Report non-standard fields as warnings (they're harmless but non-standard)
    if non_standard_fields:
        for field, locations in non_standard_fields.items():
            result["warnings"].append(
                f"Non-standard field '{field}' found in {len(locations)} properties. "
                f"This field is not part of the JSON Schema specification and will be ignored. "
                f"Locations: {', '.join(locations[:3])}"
                + (f" (and {len(locations) - 3} more)" if len(locations) > 3 else "")
            )


def _check_schema_properties(
    properties: Dict[str, Any],
    path: str,
    allowed_keywords: set,
    idp_extensions: set,
    non_standard_fields: Dict[str, List[str]],
) -> None:
    """
    Recursively check schema properties for non-standard fields.

    Args:
        properties: Properties dictionary from JSON Schema
        path: Current path in schema (for error reporting)
        allowed_keywords: Set of allowed JSON Schema keywords
        idp_extensions: Set of allowed AWS IDP extensions
        non_standard_fields: Dictionary to collect non-standard fields and their locations
    """
    for prop_name, prop_def in properties.items():
        if not isinstance(prop_def, dict):
            continue

        prop_path = f"{path}.{prop_name}"

        for key in prop_def.keys():
            # Skip allowed JSON Schema keywords
            if key in allowed_keywords:
                continue

            # Skip known IDP extensions explicitly
            if key in idp_extensions:
                continue

            # Skip any other x-* extensions (custom extensions allowed by JSON Schema spec)
            # This catches x-* fields not in our explicit IDP_EXTENSIONS set
            if key.startswith("x-"):
                continue

            # Found non-standard field
            if key not in non_standard_fields:
                non_standard_fields[key] = []
            non_standard_fields[key].append(prop_path)

        # Recurse into nested objects
        if "properties" in prop_def:
            _check_schema_properties(
                prop_def["properties"],
                prop_path,
                allowed_keywords,
                idp_extensions,
                non_standard_fields,
            )

        # Recurse into array items if they have properties
        if "items" in prop_def and isinstance(prop_def["items"], dict):
            items_def = prop_def["items"]
            if "properties" in items_def:
                _check_schema_properties(
                    items_def["properties"],
                    f"{prop_path}[]",
                    allowed_keywords,
                    idp_extensions,
                    non_standard_fields,
                )


def _validate_max_tokens(merged_config: Dict[str, Any], result: Dict[str, Any]) -> None:
    """
    Validate max_tokens against model-specific limits.

    Checks that max_tokens in each service config does not exceed the
    maximum output tokens supported by the configured model.

    This prevents runtime failures when the Bedrock API rejects requests
    with max_tokens values that exceed model limits.
    """
    # Services that still expose a max_tokens knob. extraction + confidence
    # (assessment) no longer do — their output is always requested at the model
    # maximum and clamped at request time — so they cannot be over-limit and are
    # excluded here.
    sections_with_tokens = {
        "classification": {"model_field": "model", "max_tokens_field": "max_tokens"},
        "summarization": {"model_field": "model", "max_tokens_field": "max_tokens"},
    }

    targets: List[tuple] = []
    for section_name, config in sections_with_tokens.items():
        section = merged_config.get(section_name, {})

        # Skip disabled sections
        if section_name in ["assessment", "summarization"]:
            if not section.get("enabled", True):
                continue

        if section_name == "classification":
            # One model and cap per call the active strategy makes.
            targets.extend(
                (path, call) for path, call in _classification_calls(merged_config)
            )
        else:
            targets.append((section_name, section))

    for section_name, section in targets:
        model_id = section.get("model")
        max_tokens_raw = section.get("max_tokens")

        # Skip if the model is missing. max_tokens is an OPTIONAL cap: empty
        # string / None / a value that coerces to <= 0 all mean "unset" (use the
        # model's max output), so there is nothing to validate.
        if not model_id or max_tokens_raw in (None, ""):
            continue

        # Config stores numbers as strings (DynamoDB); coerce before comparing
        # against the int model limit. A non-numeric value is treated as unset.
        try:
            max_tokens = int(max_tokens_raw)
        except (TypeError, ValueError):
            continue
        if max_tokens <= 0:
            continue

        # Get model's max output tokens limit
        try:
            model_limit = get_model_max_output_tokens(model_id)

            if max_tokens > model_limit:
                result["valid"] = False
                result["errors"].append(
                    f"{section_name}.max_tokens ({max_tokens}) exceeds model limit ({model_limit:,}) "
                    f"for {model_id}. "
                    f"Reduce max_tokens to {model_limit:,} or less, or choose a different model. "
                    f"Model limits: Claude 4.x=64,000, Nova=10,000 (Nova 2 Lite=64,000), Claude 3.x=8,192"
                )
        except Exception as e:
            logger.warning(
                "Could not validate max_tokens for %s: %s", section_name, str(e)
            )


def _extraction_is_simple(extraction: Dict[str, Any]) -> bool:
    """Whether the merged (un-reconciled) extraction block means Simple mode.

    `extraction.mode` is authoritative when present — `reconcile_mode_and_agentic`
    in the config model sets `agentic.enabled = (mode == "advanced")`, and the UI
    writes only `mode` — so a stale `agentic.enabled` must not flip the answer.
    `agentic.enabled` is the fallback for a legacy config with no `mode`.
    """
    mode = extraction.get("mode")
    if isinstance(mode, str) and mode.strip():
        return mode.strip().lower() == "simple"
    return not bool((extraction.get("agentic") or {}).get("enabled"))


def _class_declares_list(cls: Dict[str, Any]) -> bool:
    """Top-level array property, multi-instance wrapper, or a legacy
    `attributes` entry of `attributeType: list` (the merged dict is not migrated;
    the runtime path is, so the runtime downgrade WOULD fire for that class)."""
    from idp_common.config.schema_constants import (
        ATTRIBUTE_TYPE_LIST,
        LEGACY_ATTRIBUTE_TYPE,
        LEGACY_ATTRIBUTES,
    )
    from idp_common.schema.multi_instance import is_multi_instance

    if is_multi_instance(cls):  # tolerant of "true"/"false" strings, like the runtime
        return True
    props = cls.get("properties") or {}
    if isinstance(props, dict) and any(
        isinstance(s, dict) and s.get("type") == "array" for s in props.values()
    ):
        return True
    legacy = cls.get(LEGACY_ATTRIBUTES)
    return isinstance(legacy, list) and any(
        isinstance(a, dict) and a.get(LEGACY_ATTRIBUTE_TYPE) == ATTRIBUTE_TYPE_LIST
        for a in legacy
    )


def _validate_simple_integrated_lists(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Warn (never error) when Simple + integrated confidence meets a class that
    declares list fields.

    At run time such a section is scored in a separate pass instead — a routing
    decision, not a failure — but it costs more than the single inference the user
    configured at Sonnet 5 (~2.5x per 100-row document, since long lists are
    scored in batches) and the 1S-TopK prompt is not used for that class. Saying
    so at config time is free. A hard error would wedge a stored config that
    validated yesterday (the rollback trap), so this is a warning only.

    Surfaces wherever `validate_config` runs: `idp-cli config-validate` and the SDK
    validate operation. The web UI does NOT validate on save; its Prompt Preview
    pane shows the same decision per class.
    """
    from idp_common.config.flags import flag_is_true
    from idp_common.config.schema_constants import (
        X_AWS_IDP_ALLOW_INTEGRATED_LISTS,
        X_AWS_IDP_EXTRACTION_TASK_PROMPT,
    )

    extraction = merged_config.get("extraction", {})
    if not isinstance(extraction, dict) or not _extraction_is_simple(extraction):
        return
    confidence = extraction.get("confidence") or {}
    if not isinstance(confidence, dict) or confidence.get("mode") != "integrated":
        return
    if not flag_is_true(confidence.get("enabled"), default=True):
        return  # reconciles to mode "off": no confidence runs at all ("false" too)
    affected: List[str] = []
    for cls in merged_config.get("classes") or []:
        if not isinstance(cls, dict):
            continue
        if cls.get(X_AWS_IDP_EXTRACTION_TASK_PROMPT):
            continue  # a per-class prompt override opts the class out
        if flag_is_true(cls.get(X_AWS_IDP_ALLOW_INTEGRATED_LISTS)):
            continue  # explicit opt-in: the author verified list completeness
        if _class_declares_list(cls):
            affected.append(str(cls.get("$id") or cls.get("name") or "?"))
    if affected:
        result["warnings"].append(
            "extraction.confidence.mode is 'integrated' with simple extraction, but "
            f"these classes declare list fields: {', '.join(affected)}. Their "
            "sections will be scored in a separate confidence pass instead "
            "(Simple + integrated loses list rows silently); the cost relative to "
            "the single inference depends on the model (about 2.5x at Sonnet 5 on "
            "a 100-row document, cheaper at Sonnet 4.6). Set "
            "confidence.mode: separate to make this explicit, use Advanced "
            "extraction to keep integrated confidence, or set "
            f"{X_AWS_IDP_ALLOW_INTEGRATED_LISTS}: true on a class whose lists you "
            "have verified come back complete."
        )


def _prompt_cache_is_off(value: Any) -> bool:
    """``extraction.prompt_cache`` as stored: the string, or the YAML/DynamoDB boolean."""
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in (
        "off",
        "false",
        "no",
        "disabled",
        "0",
    )


def _validate_prompt_cache_prefix(
    merged_config: Dict[str, Any], result: Dict[str, Any]
) -> None:
    """Warn (never error) when a class's Simple-mode prompt prefix is shorter than
    the extraction model's minimum cacheable prefix (#780).

    A ``<<CACHEPOINT>>`` below the minimum creates no cache entry: Bedrock reports
    ``cacheWrite = 0`` and ``cacheRead = 0``, raises nothing, and bills the prefix
    at full input price on every request. Measured across the shipped presets, 25%
    of classes never cache on the Sonnet tier (1,024-token minimum) and none cache
    on Haiku 4.5 (4,096). Nothing else in the product reports it, so say so here,
    naming both numbers.

    The estimate is chars/4 with a measured error of about +-10%, so a class whose
    estimate lands inside that band of the minimum is reported as "may not cache"
    rather than declared safe. The prompt estimated is the one the service would
    send: the 1S-TopK confidence prompt under Simple + integrated confidence, else
    ``task_prompt``; a class with its own ``x-aws-idp-extraction-task-prompt`` is
    estimated with that. Not counted (both default off, both push the real prefix
    UP): the forced-tool toolSpec and the multi-instance probe. Classification,
    assessment and rule-validation prompts are out of scope.
    """
    from idp_common.bedrock.prompt_cache import (
        CACHEPOINT_MARKER,
        ESTIMATE_TOLERANCE,
        estimate_prefix_tokens,
        min_cacheable_prefix_tokens,
    )
    from idp_common.config.flags import flag_is_true
    from idp_common.config.schema_constants import (
        ID_FIELD,
        X_AWS_IDP_DOCUMENT_TYPE,
        X_AWS_IDP_EXTRACTION_TASK_PROMPT,
    )

    extraction = merged_config.get("extraction", {})
    if not isinstance(extraction, dict) or not _extraction_is_simple(extraction):
        return  # the Advanced path's prefix is the agentic system prompt, not this
    if _prompt_cache_is_off(extraction.get("prompt_cache")):
        return
    minimum = min_cacheable_prefix_tokens(extraction.get("model"))
    if minimum is None:
        return  # unknown model or no published minimum (Nova): nothing to warn about

    # The template the service actually sends (prompt_assembly.select_extraction_task_prompt).
    confidence = extraction.get("confidence") or {}
    integrated = (
        isinstance(confidence, dict)
        and confidence.get("mode") == "integrated"
        and flag_is_true(confidence.get("enabled"), default=True)
    )
    default_prompt = (
        (
            extraction.get("task_prompt_extraction_with_confidence_topk")
            or extraction.get("task_prompt")
        )
        if integrated
        else extraction.get("task_prompt")
    ) or ""

    system_prompt = extraction.get("system_prompt") or ""
    never: List[str] = []
    near: List[str] = []
    for cls in merged_config.get("classes") or []:
        if not isinstance(cls, dict):
            continue
        cid = str(cls.get(ID_FIELD) or cls.get(X_AWS_IDP_DOCUMENT_TYPE) or "?")
        task_prompt = cls.get(X_AWS_IDP_EXTRACTION_TASK_PROMPT) or default_prompt
        if CACHEPOINT_MARKER not in task_prompt:
            continue  # nothing would cache for this class either way
        est = estimate_prefix_tokens(system_prompt, task_prompt, cls, cid)
        if est is None:
            continue
        if est < minimum:
            never.append(f"{cid} (~{est} tokens)")
        elif est < minimum * (1 + ESTIMATE_TOLERANCE):
            near.append(f"{cid} (~{est} tokens)")
    model = extraction.get("model")
    if never:
        result["warnings"].append(
            f"Prompt caching will never engage for {len(never)} class(es) on "
            f"{model}, whose minimum cacheable prefix is {minimum} tokens: "
            f"{', '.join(never)}. Every request pays full input price on the "
            "prefix. Add real field descriptions to the class (which also helps "
            "extraction), pick a model with a lower minimum (512 on Claude Opus 5 / "
            "Fable 5), or set extraction.prompt_cache: off to stop paying the "
            "1.25x cache-write premium for nothing."
        )
    if near:
        pct = int(ESTIMATE_TOLERANCE * 100)
        result["warnings"].append(
            f"{len(near)} class(es) MAY not cache on {model}: their estimated prompt "
            f"prefix is within {pct}% of the {minimum}-token minimum, and the estimate "
            f"itself is only accurate to about {pct}%: {', '.join(near)}. Check "
            "cacheReadInputTokens on a processed document, or add field descriptions "
            "to move them clear of the boundary."
        )
