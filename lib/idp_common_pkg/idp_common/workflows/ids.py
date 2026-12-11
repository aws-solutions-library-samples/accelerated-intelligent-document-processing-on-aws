# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The shapes of the ids a workflow names things by.

Kept apart from ``models`` and ``cases`` so that code which only needs to recognise
an id, such as ``review_queues.keys`` telling a case item's key from a document's,
can import them without loading the definition models.
"""

#: Ids of workflows, rule sets, steps and models: lowercase words joined by ``-`` or ``_``.
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
#: A case id as ``cases.new_case_id`` makes one: ``c-`` + 12 hex time + 20 hex random.
CASE_ID_PATTERN = r"^c-[0-9a-f]{32}$"
