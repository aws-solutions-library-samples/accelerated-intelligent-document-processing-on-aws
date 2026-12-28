# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for configuration merge utilities.
"""

from idp_common.config.merge_utils import deep_update, get_diff_dict


class TestDeepUpdate:
    """Test deep_update function."""

    def test_simple_update(self):
        """Test simple key-value update."""
        target = {"a": 1, "b": 2}
        source = {"b": 3, "c": 4}
        result = deep_update(target, source)

        assert result == {"a": 1, "b": 3, "c": 4}
        assert result is target  # Modified in place

    def test_nested_dict_merge(self):
        """Test nested dictionary merge."""
        target = {"config": {"temp": 0.5, "top_p": 0.9}, "other": 1}
        source = {"config": {"temp": 1.0}}
        result = deep_update(target, source)

        assert result == {"config": {"temp": 1.0, "top_p": 0.9}, "other": 1}

    def test_deeply_nested_merge(self):
        """Test deeply nested dictionary merge."""
        target = {"level1": {"level2": {"level3": {"a": 1, "b": 2}}}}
        source = {"level1": {"level2": {"level3": {"b": 99, "c": 3}}}}
        result = deep_update(target, source)

        assert result["level1"]["level2"]["level3"] == {"a": 1, "b": 99, "c": 3}

    def test_override_dict_with_value(self):
        """Test that dict can be replaced with non-dict value."""
        target = {"config": {"nested": "value"}}
        source = {"config": "simple_string"}
        result = deep_update(target, source)

        assert result == {"config": "simple_string"}

    def test_override_value_with_dict(self):
        """Test that value can be replaced with dict."""
        target = {"config": "simple_string"}
        source = {"config": {"nested": "value"}}
        result = deep_update(target, source)

        assert result == {"config": {"nested": "value"}}

    def test_empty_source(self):
        """Test update with empty source."""
        target = {"a": 1, "b": 2}
        source = {}
        result = deep_update(target, source)

        assert result == {"a": 1, "b": 2}

    def test_empty_target(self):
        """Test update on empty target."""
        target = {}
        source = {"a": 1, "b": 2}
        result = deep_update(target, source)

        assert result == {"a": 1, "b": 2}

    def test_list_values_replaced(self):
        """Test that list values are replaced, not merged."""
        target = {"items": [1, 2, 3]}
        source = {"items": [4, 5]}
        result = deep_update(target, source)

        assert result == {"items": [4, 5]}

    def test_deep_copy_prevents_mutation(self):
        """Test that values are deep copied to prevent mutation."""
        nested_list = [1, 2, 3]
        target = {"a": 1}
        source = {"b": nested_list}
        result = deep_update(target, source)

        # Modify original list
        nested_list.append(4)

        # Result should not be affected
        assert result["b"] == [1, 2, 3]


class TestGetDiffDict:
    """Test get_diff_dict function."""

    def test_no_differences(self):
        """Test when dicts are identical."""
        base = {"a": 1, "b": 2}
        modified = {"a": 1, "b": 2}
        diff = get_diff_dict(base, modified)

        assert diff == {}

    def test_simple_value_change(self):
        """Test simple value change."""
        base = {"a": 1, "b": 2}
        modified = {"a": 1, "b": 3}
        diff = get_diff_dict(base, modified)

        assert diff == {"b": 3}

    def test_added_key(self):
        """Test new key added."""
        base = {"a": 1}
        modified = {"a": 1, "b": 2}
        diff = get_diff_dict(base, modified)

        assert diff == {"b": 2}

    def test_removed_key_ignored(self):
        """Test that removed keys are not tracked in diff."""
        base = {"a": 1, "b": 2}
        modified = {"a": 1}
        diff = get_diff_dict(base, modified)

        # Diff should be empty - we don't track removals
        assert diff == {}

    def test_nested_value_change(self):
        """Test nested value change."""
        base = {"config": {"temp": 0.5, "top_p": 0.9}}
        modified = {"config": {"temp": 1.0, "top_p": 0.9}}
        diff = get_diff_dict(base, modified)

        assert diff == {"config": {"temp": 1.0}}

    def test_nested_key_added(self):
        """Test new nested key added."""
        base = {"config": {"temp": 0.5}}
        modified = {"config": {"temp": 0.5, "top_p": 0.9}}
        diff = get_diff_dict(base, modified)

        assert diff == {"config": {"top_p": 0.9}}

    def test_multiple_nested_changes(self):
        """Test multiple changes at different nesting levels."""
        base = {
            "extraction": {"temp": 0.5, "model": "nova"},
            "assessment": {"enabled": True},
        }
        modified = {
            "extraction": {"temp": 1.0, "model": "nova"},
            "assessment": {"enabled": True},
            "new_section": {"value": 42},
        }
        diff = get_diff_dict(base, modified)

        assert diff == {"extraction": {"temp": 1.0}, "new_section": {"value": 42}}

    def test_entire_nested_dict_replaced(self):
        """Test when entire nested dict is replaced."""
        base = {"config": {"a": 1, "b": 2}}
        modified = {"config": {"c": 3, "d": 4}}
        diff = get_diff_dict(base, modified)

        # All values in config differ
        assert diff == {"config": {"c": 3, "d": 4}}

    def test_empty_base(self):
        """Test diff when base is empty."""
        base = {}
        modified = {"a": 1, "b": 2}
        diff = get_diff_dict(base, modified)

        assert diff == {"a": 1, "b": 2}

    def test_empty_modified(self):
        """Test diff when modified is empty."""
        base = {"a": 1, "b": 2}
        modified = {}
        diff = get_diff_dict(base, modified)

        # All keys removed - not tracked
        assert diff == {}

    def test_complex_nested_scenario(self):
        """Test complex real-world scenario."""
        base = {
            "extraction": {
                "model": "nova-pro",
                "temperature": 0.0,
                "top_p": 0.1,
                "image": {"dpi": 300},
            },
            "assessment": {"enabled": True, "model": "claude"},
        }
        modified = {
            "extraction": {
                "model": "nova-premier",  # Changed
                "temperature": 0.0,  # Same
                "top_p": 0.5,  # Changed
                "image": {"dpi": 300, "width": 1024},  # Added nested
            },
            "assessment": {"enabled": True, "model": "claude"},
            "custom_field": "value",  # Added top-level
        }
        diff = get_diff_dict(base, modified)

        assert diff == {
            "extraction": {
                "model": "nova-premier",
                "top_p": 0.5,
                "image": {"width": 1024},
            },
            "custom_field": "value",
        }

    def test_deep_copy_in_diff(self):
        """Test that diff values are deep copied."""
        nested_list = [1, 2, 3]
        base = {"a": 1}
        modified = {"a": 1, "b": nested_list}
        diff = get_diff_dict(base, modified)

        # Modify original list
        nested_list.append(4)

        # Diff should not be affected
        assert diff["b"] == [1, 2, 3]

    def test_diff_can_recreate_modified(self):
        """Test that applying diff to base recreates modified (except deletions)."""
        base = {"a": 1, "b": {"c": 2, "d": 3}, "e": 5}
        modified = {
            "a": 1,
            "b": {"c": 99, "d": 3},  # c changed
            "e": 5,
            "f": 6,  # added
            # Note: we keep all fields, nothing deleted
        }

        diff = get_diff_dict(base, modified)

        # Apply diff to base
        from copy import deepcopy

        result = deepcopy(base)
        deep_update(result, diff)

        # Result should match modified
        assert result == modified


class TestGetMinimalConfig:
    """``get_minimal_config``: the minimal download keeps its mode keys (#2905).

    A minimal file is a diff against the system defaults of its processing mode,
    and every reader that merges it (an upload, a deploy's custom configuration)
    picks the defaults from the file's own ``use_aws_blueprints``. Blueprint
    mode's defaults already hold ``use_aws_blueprints: true``, so a plain diff
    dropped the flag and the file read back as Pipeline mode.
    """

    @staticmethod
    def _blueprint_source(**overrides):
        from idp_common.config.merge_utils import load_system_defaults

        source = load_system_defaults("pattern-1")
        source.update(overrides)
        return source

    def test_a_blueprint_config_at_its_defaults_still_names_its_mode(self):
        from idp_common.config.merge_utils import get_minimal_config

        minimal = get_minimal_config(self._blueprint_source())

        assert minimal["use_aws_blueprints"] is True
        assert minimal["blueprint_service"] == "bedrock-data-automation"

    def test_a_pipeline_config_at_its_defaults_names_its_mode(self):
        from idp_common.config.merge_utils import (
            get_minimal_config,
            load_system_defaults,
        )

        minimal = get_minimal_config(load_system_defaults("pattern-2"))

        assert minimal["use_aws_blueprints"] is False
        # A Pipeline-mode file does not need the Blueprint-mode service.
        assert "blueprint_service" not in minimal

    def test_the_legacy_use_bda_name_is_written_under_the_current_name(self):
        from idp_common.config.merge_utils import get_minimal_config

        source = self._blueprint_source()
        del source["use_aws_blueprints"]
        source["use_bda"] = True

        minimal = get_minimal_config(source)

        assert minimal["use_aws_blueprints"] is True
        assert "use_bda" not in minimal
        assert next(iter(minimal)) == "use_aws_blueprints"

    def test_a_string_false_flag_is_pipeline_mode(self):
        """``"false"`` is truthy; read as True it would diff against pattern-1."""
        from idp_common.config.merge_utils import (
            get_minimal_config,
            load_system_defaults,
        )

        source = load_system_defaults("pattern-2")
        source["use_aws_blueprints"] = "false"

        minimal = get_minimal_config(source)

        assert minimal["use_aws_blueprints"] is False
        assert "ocr" not in minimal, "diffed against the Pipeline defaults"

    def test_values_the_two_defaults_sets_disagree_on_are_kept(self):
        """``notes`` differs between the sets, so it is kept although it is a
        default: dropped, it would come back as the other mode's notes."""
        from idp_common.config.merge_utils import get_minimal_config

        source = self._blueprint_source()

        assert get_minimal_config(source)["notes"] == source["notes"]

    def test_merging_the_file_over_the_other_modes_defaults_restores_it(self):
        """The property itself, without a stack: the file laid over the
        Pipeline-mode defaults is the Blueprint configuration it came from, for
        every key the Blueprint defaults hold."""
        from copy import deepcopy

        from idp_common.config.merge_utils import (
            deep_update,
            get_diff_dict,
            get_minimal_config,
            load_system_defaults,
        )

        source = self._blueprint_source(blueprint_service="textract-insights")
        rebuilt = deepcopy(load_system_defaults("pattern-2"))
        deep_update(rebuilt, get_minimal_config(source))

        # Nothing the source holds differs in the rebuilt configuration; the
        # Pipeline-only keys the Blueprint defaults lack stay as they were.
        assert get_diff_dict(rebuilt, source) == {}

    def test_an_explicit_pattern_is_diffed_against_but_the_mode_is_the_configs(
        self,
    ):
        from idp_common.config.merge_utils import (
            get_diff_dict,
            get_minimal_config,
            load_system_defaults,
        )

        source = self._blueprint_source()

        minimal = get_minimal_config(source, pattern="pattern-2")

        # The diff against the Pipeline defaults `pattern` names, plus the mode
        # keys written from the configuration itself.
        assert minimal == {
            **get_diff_dict(load_system_defaults("pattern-2"), source),
            "use_aws_blueprints": True,
            "blueprint_service": source["blueprint_service"],
            "notes": source["notes"],
        }

    def test_an_empty_config_is_empty(self):
        from idp_common.config.merge_utils import get_minimal_config

        assert get_minimal_config({}) == {}

    def test_the_source_is_not_modified(self):
        from copy import deepcopy

        from idp_common.config.merge_utils import get_minimal_config

        source = self._blueprint_source()
        before = deepcopy(source)
        get_minimal_config(source)

        assert source == before


def test_a_blueprint_mode_template_selects_blueprint_mode():
    """``config.create(pattern="pattern-1")`` wrote no ``use_aws_blueprints``, so
    the template uploaded or deployed as Pipeline mode (#2905)."""
    import yaml

    from idp_common.config.merge_utils import generate_config_template

    blueprint = yaml.safe_load(generate_config_template(pattern="pattern-1"))
    pipeline = yaml.safe_load(generate_config_template(pattern="pattern-2"))

    assert blueprint["use_aws_blueprints"] is True
    # Left out of a Pipeline-mode template, so uploading it over a Blueprint-mode
    # profile keeps that profile's mode.
    assert "use_aws_blueprints" not in pipeline
