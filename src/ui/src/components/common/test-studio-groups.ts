// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The groups that have Test Studio, the server's `TEST_STUDIO_GROUPS`
 * (`lib/idp_common_pkg/idp_common/testrun_documents.py`). The API leaves Test Studio
 * run documents out of a listing for any other caller and refuses them on a read, so
 * Test Studio is opened by these groups only. `use-user-role.testStudio.test.ts`
 * asserts the list against the server's.
 */
export const TEST_STUDIO_GROUPS = ['Admin', 'Author', 'Annotator'] as const;
