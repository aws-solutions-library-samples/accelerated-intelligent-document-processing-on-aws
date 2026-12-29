# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publish the source of the third-party components a release redistributes.

A publish uploads every blob of every image (``image_publish``) and the compiled web
UI, so the release redistributes what they carry. This package finds, in the built
OCI layout and the UI lockfile, every component whose licence asks for its source,
offers a choice of licences, or carries an exception, fetches that source from its
upstream, checks it, and publishes it beside the images:

    <prefix>/<version>/source/<upstream>/<file>   the source files, one directory per upstream
    <prefix>/<version>/source/index.json          each component and its source files

``discovery`` finds the components, ``upstreams`` resolves their sources,
``bundle`` fetches, checks and uploads them, and ``openpgp`` verifies Debian's
signed indexes. ``idp-cli publish`` and the extension publish both call
:func:`publish_for_layout`; ``python -m idp_sdk._core.source_bundle`` builds the
bundle locally with no upload.
"""

from .bundle import (
    BUNDLE_SUBPREFIX,
    INDEX_NAME,
    MODES,
    Archive,
    Bundle,
    BundleUploadResult,
    build_bundle,
    bundle_enabled,
    bundle_prefix,
    check_jar_packages,
    npm_components,
    publish_for_layout,
    render_index,
    upload_bundle,
)
from .discovery import Component, Discovery, assemble, discover, scan_layer
from .errors import SourceBundleError
from .upstreams import Fetcher, NotFound, Source, SourceFile, Upstreams

__all__ = [
    "BUNDLE_SUBPREFIX",
    "INDEX_NAME",
    "MODES",
    "Archive",
    "Bundle",
    "BundleUploadResult",
    "Component",
    "Discovery",
    "Fetcher",
    "NotFound",
    "Source",
    "SourceBundleError",
    "SourceFile",
    "Upstreams",
    "assemble",
    "build_bundle",
    "bundle_enabled",
    "bundle_prefix",
    "check_jar_packages",
    "discover",
    "npm_components",
    "publish_for_layout",
    "render_index",
    "scan_layer",
    "upload_bundle",
]
