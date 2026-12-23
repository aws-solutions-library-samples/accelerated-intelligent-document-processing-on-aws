// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Calls the HOST's API directly from the feature UI through the host's
 * REST-backed, GraphQL-shaped client (`window.IdpFeatureHost.generateClient`).
 *
 * AppSync was removed from the accelerator — the host UI now POSTs operations to
 * a REST dispatcher (`/op/<field>`). The host exposes its shim client as a
 * window global (see src/ui/src/components/feature-page/feature-host-globals.ts)
 * so features use the SAME transport, carrying the user's Cognito token and
 * group memberships. (Calling `aws-amplify/api`'s generateClient().graphql()
 * here instead throws "No GraphQL endpoint configured in Amplify.configure()".)
 *
 * The Config Pairing wizard uses four host operations:
 *   getConfigVersions                      — list existing configuration profiles
 *   getConfigVersion(versionName)          — fetch a version's config JSON
 *   updateConfiguration(versionName, ...)  — create/update a version
 *                                            (saveAsVersion:true creates a new one)
 *   setActiveVersion(versionName)          — activate a version
 *
 * updateConfiguration + saveAsVersion require the Admin role (enforced
 * server-side in configuration_resolver.py). A non-Admin sees a friendly error.
 */

interface GraphqlClient {
  graphql: (operation: {
    query: string;
    variables?: Record<string, unknown>;
  }) => Promise<unknown>;
}

interface FeatureHostWindow {
  IdpFeatureHost?: { generateClient?: () => GraphqlClient };
}

let _client: GraphqlClient | null = null;
function getClient(): GraphqlClient {
  // Lazily created on first use (NOT at module eval) — the UMD bundle can load
  // before the host installs its globals.
  if (!_client) {
    const host = (window as unknown as FeatureHostWindow).IdpFeatureHost;
    if (!host?.generateClient) {
      throw new Error(
        'Host API client not available (window.IdpFeatureHost.generateClient). ' +
          'The host UI may be older than the version that exposes it.',
      );
    }
    _client = host.generateClient();
  }
  return _client;
}

const GET_CONFIG_VERSIONS = /* GraphQL */ `
  query GetConfigVersions {
    getConfigVersions {
      success
      versions { versionName isActive description requireLambdaHook }
      error { message }
    }
  }
`;

// The same query without `requireLambdaHook`, for a host whose schema predates the
// field: there the query above is rejected whole, and the wizard would list no base.
const GET_CONFIG_VERSIONS_LEGACY = GET_CONFIG_VERSIONS.replace(' requireLambdaHook', '');

const GET_CONFIG_VERSION = /* GraphQL */ `
  query GetConfigVersion($versionName: String!) {
    getConfigVersion(versionName: $versionName) {
      success
      Custom
      Default
      error { message }
    }
  }
`;

const UPDATE_CONFIGURATION = /* GraphQL */ `
  mutation UpdateConfiguration(
    $versionName: String!
    $customConfig: AWSJSON!
    $description: String
  ) {
    updateConfiguration(
      versionName: $versionName
      customConfig: $customConfig
      description: $description
    ) {
      success
      message
      warnings
      error { message }
    }
  }
`;

const SET_ACTIVE_VERSION = /* GraphQL */ `
  mutation SetActiveVersion($versionName: String!) {
    setActiveVersion(versionName: $versionName) {
      success
      message
      error { message }
    }
  }
`;

type GraphQLResult<T> = { data?: T; errors?: Array<{ message: string }> };

/** Turn an Amplify rejection (a plain {errors:[{message}]} object) into text. */
export function graphqlErrorMessage(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (err && typeof err === 'object') {
    const e = err as { errors?: Array<{ message?: string }>; message?: string };
    if (Array.isArray(e.errors) && e.errors.length) {
      return e.errors.map((x) => x?.message ?? String(x)).join('; ');
    }
    if (typeof e.message === 'string') return e.message;
    try {
      return JSON.stringify(err);
    } catch {
      /* fall through */
    }
  }
  return String(err);
}

function unwrap<T>(result: unknown): T {
  const r = result as GraphQLResult<T>;
  if (r.errors?.length) throw new Error(r.errors.map((e) => e.message).join('; '));
  if (!r.data) throw new Error('Empty GraphQL response');
  return r.data;
}

export interface ConfigVersion {
  versionName: string;
  isActive?: boolean;
  description?: string;
  // True when the profile is hook-only: every model call it selects must go
  // through a LambdaHook. The wizard warns, because this extension's detection
  // calls Bedrock directly (see hookOnly.ts).
  requireLambdaHook?: boolean | null;
}

export async function listConfigVersions(): Promise<ConfigVersion[]> {
  try {
    return await queryConfigVersions(GET_CONFIG_VERSIONS);
  } catch (err) {
    // An older host rejects the unknown field; ask again without it, so the base
    // list still loads (with no hook-only warning). Any other failure fails the
    // retry too, and the first error is the one reported.
    try {
      return await queryConfigVersions(GET_CONFIG_VERSIONS_LEGACY);
    } catch {
      throw err;
    }
  }
}

async function queryConfigVersions(query: string): Promise<ConfigVersion[]> {
  const result = await getClient().graphql({ query });
  const data = unwrap<{
    getConfigVersions?: {
      success: boolean;
      versions?: ConfigVersion[];
      error?: { message?: string };
    };
  }>(result);
  const r = data.getConfigVersions;
  if (!r?.success) throw new Error(r?.error?.message || 'Could not list configuration profiles');
  return (r.versions || []).filter((v) => !!v.versionName);
}

/**
 * Parse one of getConfigVersion's `Custom` / `Default` values into an object.
 *
 * Over the host's REST dispatcher these arrive as JSON objects (the resolver
 * returns dicts and nothing re-encodes them); a string is accepted too, because
 * that is the declared AWSJSON shape. Anything that is neither an object nor a
 * JSON string holding one is a failed read and throws — returning `{}` here
 * would let the wizard save an empty base as if it were the chosen profile.
 */
function parseConfigValue(value: unknown, label: string): Record<string, unknown> {
  if (value === undefined || value === null || value === '') return {};
  let parsed: unknown = value;
  if (typeof value === 'string') {
    try {
      parsed = JSON.parse(value) as unknown;
    } catch {
      throw new Error(`${label} is not valid JSON`);
    }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${label} is not a configuration object`);
  }
  return parsed as Record<string, unknown>;
}

/**
 * Fetch a version's *effective* config as a plain object: Default (the stack
 * baseline) with the version's Custom overrides layered on top, shallowly, Custom
 * winning. Throws when the read fails or yields no configuration at all, so a
 * failed read can never become a write.
 */
export async function getConfig(versionName: string): Promise<Record<string, unknown>> {
  const result = await getClient().graphql({
    query: GET_CONFIG_VERSION,
    variables: { versionName },
  });
  const data = unwrap<{
    getConfigVersion?: {
      success: boolean;
      Custom?: unknown;
      Default?: unknown;
      error?: { message?: string };
    };
  }>(result);
  const r = data.getConfigVersion;
  if (!r?.success) throw new Error(r?.error?.message || `Could not read ${versionName}`);
  const config = {
    ...parseConfigValue(r.Default, `${versionName}: Default`),
    ...parseConfigValue(r.Custom, `${versionName}: Custom`),
  };
  if (Object.keys(config).length === 0) {
    throw new Error(`Could not read ${versionName}: the host returned an empty configuration`);
  }
  return config;
}

/**
 * Create (or overwrite) a configuration profile with the given full config object.
 * Sets saveAsVersion:true so the host writes it as a NEW non-active version.
 *
 * Returns the host's warnings: what the saved configuration will not do although
 * the save was accepted (empty when there are none).
 */
export async function saveConfigVersion(
  versionName: string,
  config: Record<string, unknown>,
  description: string,
): Promise<string[]> {
  const customConfig = JSON.stringify({ ...config, saveAsVersion: true });
  const result = await getClient().graphql({
    query: UPDATE_CONFIGURATION,
    variables: { versionName, customConfig, description },
  });
  const data = unwrap<{
    updateConfiguration?: {
      success: boolean;
      warnings?: string[] | null;
      error?: { message?: string };
    };
  }>(result);
  if (!data.updateConfiguration?.success) {
    throw new Error(
      data.updateConfiguration?.error?.message || `Could not save ${versionName}`,
    );
  }
  return data.updateConfiguration.warnings ?? [];
}

export async function activateVersion(versionName: string): Promise<void> {
  const result = await getClient().graphql({
    query: SET_ACTIVE_VERSION,
    variables: { versionName },
  });
  const data = unwrap<{
    setActiveVersion?: { success: boolean; error?: { message?: string } };
  }>(result);
  if (!data.setActiveVersion?.success) {
    throw new Error(
      data.setActiveVersion?.error?.message || `Could not activate ${versionName}`,
    );
  }
}
