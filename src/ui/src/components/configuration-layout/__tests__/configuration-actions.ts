// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The configuration pages' write actions, for the tests that check each one is offered to
 * exactly the roles the API admits: the operations each action calls, and the
 * `useUserRole` flag its control reads. The groups are never written here; the tests read
 * them from scripts/api_rbac_expectations.yaml.
 */

export type ConfigurationActionId = 'activate' | 'delete' | 'bda-sync' | 'generate-rule-json';

export const CONFIGURATION_ACTIONS: Record<ConfigurationActionId, { operations: readonly string[]; flag: 'canWrite' | 'canDeleteConfig' }> =
  {
    // Activate on the Configuration Profiles list; a profile in BDA mode is synced to BDA first.
    activate: { operations: ['setActiveVersion', 'syncBdaIdp'], flag: 'canWrite' },
    // Delete Selected on the Configuration Profiles list.
    delete: { operations: ['deleteConfigVersion'], flag: 'canDeleteConfig' },
    // Sync from BDA and Sync to BDA on a profile's page.
    'bda-sync': { operations: ['syncBdaIdp'], flag: 'canWrite' },
    // Generate RuleJSON and Regenerate in the schema builder.
    'generate-rule-json': { operations: ['generateRuleJson'], flag: 'canWrite' },
  };
