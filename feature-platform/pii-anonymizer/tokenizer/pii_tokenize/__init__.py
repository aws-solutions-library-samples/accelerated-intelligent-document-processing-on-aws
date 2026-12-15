# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""PII tokenization for the "Tokenize and restore" mode of the PII Anonymization
extension.

The package is deliberately free of ``idp_common``: a feature stack is built with a
plain ``sam build`` that copies only this directory, so a repository-relative
dependency on the host library would not resolve (see the extension README).

Modules:

* :mod:`.normalize` — the value key that decides "same value, same token".
* :mod:`.detect` — spans, span merging, the Comprehend and regex detectors.
* :mod:`.patterns` — built-in and custom regex patterns, and save-time checks.
* :mod:`.vault` — token minting and the per-document token vault.
* :mod:`.ocr_artifacts` — rewriting a page's OCR artifacts consistently.
* :mod:`.detokenize` — restoring values in a result JSON, with unresolved tokens
  reported rather than guessed.
"""
