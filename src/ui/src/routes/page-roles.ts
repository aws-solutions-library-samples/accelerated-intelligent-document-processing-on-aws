// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Who opens each guarded page, and the API operations that decide it.
 *
 * A page is guarded with `RequireRole` when the operations it exists for, the reads it
 * makes when it opens and the action it offers, are refused to some role. Its roles are
 * the groups EVERY one of those operations admits in `scripts/api_rbac_expectations.yaml`,
 * and `__tests__/page-roles.rbac.test.ts` derives them from that file, so a page cannot
 * be opened by a role the API would refuse on it, nor refused to one it would serve.
 *
 * Not a security boundary: the API enforces each operation. The guard replaces a page
 * of refused reads with the access notice.
 *
 * Pages left open to every role: the Document List and a document's page (`listDocuments`
 * and `getDocument` admit every group, filtered by scope), a document's edit page (the
 * review editor), and the Knowledge Base query (`queryKnowledgeBase` admits every group).
 */

export interface PageAccess {
  /** The groups that open the page. */
  readonly roles: readonly string[];
  /** The operations the page exists for; `roles` is what every one of them admits. */
  readonly operations: readonly string[];
}

// One constant per page, each a literal list, so the route that guards the page names it
// directly (`<RequireRole roles={UPLOAD_ROLES}>`) and the page-role derivation in
// scripts/tests/ui_page_operations.py, which evaluates constants and not member
// expressions, reads the guard.
export const UPLOAD_ROLES = ['Admin', 'Author'] as const;
export const DISCOVERY_ROLES = ['Admin', 'Author'] as const;
export const DISCOVERY_JOB_ROLES = ['Admin', 'Author'] as const;
export const CUSTOM_MODELS_ROLES = ['Admin', 'Author'] as const;
export const CUSTOM_MODEL_JOB_ROLES = ['Admin', 'Author'] as const;
export const AGENT_CHAT_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const DOCUMENT_AGENTS_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const CONFIGURATION_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const PRICING_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const MODEL_LIMITS_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const CAPACITY_PLANNING_ROLES = ['Admin', 'Author', 'Viewer'] as const;
export const USER_MANAGEMENT_ROLES = ['Admin'] as const;
export const PREFIX_MAPPINGS_ROLES = ['Admin'] as const;
export const MCP_ROLES = ['Admin'] as const;

export const PAGE_ACCESS = {
  /** Upload Documents: the page is the upload. */
  upload: { roles: UPLOAD_ROLES, operations: ['uploadDocument'] },
  /** Discovery: lists the discovery jobs when it opens, and starts them. */
  discovery: { roles: DISCOVERY_ROLES, operations: ['listDiscoveryJobs', 'uploadDiscoveryDocument'] },
  /** A discovery job's page: finds the job in the job list. */
  discoveryJob: { roles: DISCOVERY_JOB_ROLES, operations: ['listDiscoveryJobs'] },
  /** Custom Models: creates and deletes fine-tuning jobs, from the test sets. */
  customModels: { roles: CUSTOM_MODELS_ROLES, operations: ['getTestSets', 'createFinetuningJob', 'deleteFinetuningJob'] },
  /** A fine-tuning job's page: offers Delete and Create profile. */
  customModelJob: { roles: CUSTOM_MODEL_JOB_ROLES, operations: ['deleteFinetuningJob', 'updateConfiguration'] },
  /** Agent Chat (/agentchat): lists the agents when it opens, and sends the turns. */
  agentChat: { roles: AGENT_CHAT_ROLES, operations: ['listAvailableAgents', 'sendAgentChatMessage'] },
  /** Document Analytics (/documents/agents): lists the agents and the caller's jobs, and submits queries. */
  documentAgents: { roles: DOCUMENT_AGENTS_ROLES, operations: ['listAvailableAgents', 'listAgentJobs', 'submitAgentQuery'] },
  /** Configuration, the profile list and a profile's page: the profiles and their revision history. */
  configuration: { roles: CONFIGURATION_ROLES, operations: ['getConfigVersions', 'listConfigProfileRevisions'] },
  /** Pricing. */
  pricing: { roles: PRICING_ROLES, operations: ['getPricing'] },
  /** Model Limits. */
  modelLimits: { roles: MODEL_LIMITS_ROLES, operations: ['getModelConfigLimits'] },
  /** Capacity Planning. */
  capacityPlanning: { roles: CAPACITY_PLANNING_ROLES, operations: ['calculateCapacity'] },
  /** User Management: lists the users (and, before that, the profiles for the scope editor). */
  userManagement: { roles: USER_MANAGEMENT_ROLES, operations: ['listUsers'] },
  /** Configuration prefix mappings. */
  prefixMappings: { roles: PREFIX_MAPPINGS_ROLES, operations: ['listConfigPrefixMappings'] },
  /** MCP Configuration: the MCP service credentials. */
  mcp: { roles: MCP_ROLES, operations: ['listMcpCredentials'] },
} as const satisfies Record<string, PageAccess>;

export type GuardedPage = keyof typeof PAGE_ACCESS;

/** Whether a user in `groups` opens a page guarded for `roles`: any one group will do, as in `RequireRole`. */
export const opensPage = (roles: readonly string[], groups: readonly string[] | undefined): boolean =>
  (groups ?? []).some((g) => roles.includes(g));
