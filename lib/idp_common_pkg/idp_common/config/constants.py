# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Configuration type constants.

These constants define the valid configuration types used throughout the system.
Use these instead of hardcoded strings to ensure consistency and type safety.
"""

# Configuration Types
CONFIG_TYPE_SCHEMA = "Schema"
CONFIG_TYPE_CONFIG = "Config"
DEFAULT_VERSION = "default"

# Legacy configuration types (for backward compatibility)
CONFIG_TYPE_DEFAULT = "Default"
CONFIG_TYPE_CUSTOM = "Custom"

# Pricing Configuration Types (mirrors Default/Custom pattern)
CONFIG_TYPE_DEFAULT_PRICING = "DefaultPricing"
CONFIG_TYPE_CUSTOM_PRICING = "CustomPricing"

# Model Config Limits Configuration Types (mirrors DefaultPricing/CustomPricing)
CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS = "DefaultModelConfigLimits"
CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS = "CustomModelConfigLimits"

# All valid configuration types
VALID_CONFIG_TYPES = [
    CONFIG_TYPE_SCHEMA,
    CONFIG_TYPE_CONFIG,
    CONFIG_TYPE_DEFAULT_PRICING,
    CONFIG_TYPE_CUSTOM_PRICING,
    CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS,
    CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS,
    CONFIG_TYPE_DEFAULT,  # Legacy
    CONFIG_TYPE_CUSTOM,   # Legacy
]

# Sentinel record holding a pointer to the active Configuration Profile. Read
# with a single get_item at queue time instead of scanning every profile.
ACTIVE_POINTER_VERSION = "__active"
ACTIVE_POINTER_KEY = f"{CONFIG_TYPE_CONFIG}#{ACTIVE_POINTER_VERSION}"

# Profile names that would collide with a sentinel record and must be refused.
# Without this guard a user could create a profile literally named "__active"
# and overwrite the active-profile pointer.
RESERVED_VERSION_NAMES = frozenset({ACTIVE_POINTER_VERSION})

# The names a stack deployment writes as stack-managed profiles: one per directory
# of config_library/managed_config. A stack writes only the ones its parameters
# turn on, so a name can be absent from a deployment today and written by its next
# update. Creating a profile under one of these names is therefore Admin-only even
# while no profile of that name exists (see `admin_only_write_reason`).
# `test_stack_managed_profile_names` keeps this set equal to that directory.
STACK_MANAGED_PROFILE_NAMES = frozenset(
    {
        "docsplit",
        "extractbenchpro",
        "fake-w2",
        "lending-package-bda",
        "lending-package-pipeline",
        "lending-package-textract-insights",
        "ocr-benchmark",
        "realkie-fcc-verified",
    }
)

# Notes of the revision ConfigurationManager records, on the first save after
# revision history is enabled, of what the profile held before that save. The
# Terraform migration's restore-config reads revisions by this text.
PRE_HISTORY_NOTES = "Configuration as it stood before revision history was enabled"
