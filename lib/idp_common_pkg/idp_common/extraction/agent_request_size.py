# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Moved to :mod:`idp_common.utils.agent_request_size`.

The request-size guard is shared by every Strands agent that attaches images
(extraction and multi-document discovery), so it lives in ``idp_common.utils``.
This path re-exports it so existing imports keep working.
"""

from idp_common.utils.agent_request_size import (
    fit_agent_request_messages,
    install_agent_request_size_guard,
)

__all__ = ["fit_agent_request_messages", "install_agent_request_size_guard"]
