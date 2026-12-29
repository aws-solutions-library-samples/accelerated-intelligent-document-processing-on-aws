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
 * updateConfiguration + saveAsVersion is decided server-side by the host's
 * profile write rule (configuration_resolver.py): an Admin, or an Author whose
 * configuration scope covers the new profile's name. A refusal is shown as an
 * error.
 *
 * The page's own errors are WordedErrors (their `message` is the English, for logs; the view
 * words them in the UI's language). The import names its file with the `.ts` extension, which plain node
 * needs: `ui-deployer/tests/test_wizard_copy_of.py` runs this file under node, so this file and
 * `i18n.generated.ts` hold only TypeScript that node can strip. A server's text is thrown as it was sent.
 */
import { defineMessages, WordedError, type NoMessageValues } from './i18n.generated.ts';
const messages = defineMessages<{
  hostClientMissing: NoMessageValues;
  hostEmptyResponse: NoMessageValues;
  hostListFailed: NoMessageValues;
  hostValueNotJson: { readonly versionName: string; readonly part: string };
  hostValueNotObject: { readonly versionName: string; readonly part: string };
  hostReadFailed: { readonly versionName: string };
  hostReadEmpty: { readonly versionName: string };
  hostSaveFailed: { readonly versionName: string };
  hostActivateFailed: { readonly versionName: string };
}>({
  hostClientMissing: {
    id: 'extensions.piiAnonymizer.host.clientMissing',
    defaultMessage:
      'Host API client not available (window.IdpFeatureHost.generateClient). The host UI may be older than the version that exposes it.',
    description:
      'Error when the web UI does not offer the calls the page needs. Keep window.IdpFeatureHost.generateClient as written (code). The host UI is the web UI the extension runs in.',
  },
  hostEmptyResponse: {
    id: 'extensions.piiAnonymizer.host.emptyResponse',
    defaultMessage: 'Empty GraphQL response',
    description: 'Error when a call to the web UI returned nothing. GraphQL is a technology name; keep it as written.',
  },
  hostListFailed: {
    id: 'extensions.piiAnonymizer.host.listFailed',
    defaultMessage: 'Could not list configuration profiles',
    description: 'Error when the list of configuration profiles could not be read and the web UI gave no reason.',
  },
  hostValueNotJson: {
    id: 'extensions.piiAnonymizer.host.valueNotJson',
    defaultMessage: '{versionName}: {part} is not valid JSON',
    description:
      'Error when part of a configuration profile could not be read. {versionName} is the profile name, such as my-base. {part} is Default or Custom, the two parts of a profile; keep both as written.',
  },
  hostValueNotObject: {
    id: 'extensions.piiAnonymizer.host.valueNotObject',
    defaultMessage: '{versionName}: {part} is not a configuration object',
    description:
      'Error when part of a configuration profile is not a configuration. {versionName} is the profile name, such as my-base. {part} is Default or Custom, the two parts of a profile; keep both as written.',
  },
  hostReadFailed: {
    id: 'extensions.piiAnonymizer.host.readFailed',
    defaultMessage: 'Could not read {versionName}',
    description: 'Error when a configuration profile could not be read and the web UI gave no reason. {versionName} is the profile name, such as my-base; keep it as it is.',
  },
  hostReadEmpty: {
    id: 'extensions.piiAnonymizer.host.readEmpty',
    defaultMessage: 'Could not read {versionName}: the host returned an empty configuration',
    description:
      'Error when a configuration profile came back empty. {versionName} is the profile name, such as my-base; keep it as it is. The host is the web UI.',
  },
  hostSaveFailed: {
    id: 'extensions.piiAnonymizer.host.saveFailed',
    defaultMessage: 'Could not save {versionName}',
    description: 'Error when a configuration profile could not be saved and the web UI gave no reason. {versionName} is the profile name, such as my-base__pii_stop; keep it as it is.',
  },
  hostActivateFailed: {
    id: 'extensions.piiAnonymizer.host.activateFailed',
    defaultMessage: 'Could not activate {versionName}',
    description: 'Error when a configuration profile could not be made active and the web UI gave no reason. {versionName} is the profile name; keep it as it is.',
  },
});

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
      throw new WordedError(messages.hostClientMissing);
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
  if (!r.data) throw new WordedError(messages.hostEmptyResponse);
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

// The host's client sends only the operation name and its arguments, never the
// selection set, so a host whose resolver predates `requireLambdaHook` simply
// leaves it out of the reply and the wizard shows no hook-only warning.
export async function listConfigVersions(): Promise<ConfigVersion[]> {
  const result = await getClient().graphql({ query: GET_CONFIG_VERSIONS });
  const data = unwrap<{
    getConfigVersions?: {
      success: boolean;
      versions?: ConfigVersion[];
      error?: { message?: string };
    };
  }>(result);
  const r = data.getConfigVersions;
  if (!r?.success) throw r?.error?.message ? new Error(r.error.message) : new WordedError(messages.hostListFailed);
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
function parseConfigValue(value: unknown, versionName: string, part: 'Default' | 'Custom'): Record<string, unknown> {
  if (value === undefined || value === null || value === '') return {};
  let parsed: unknown = value;
  if (typeof value === 'string') {
    try {
      parsed = JSON.parse(value) as unknown;
    } catch {
      throw new WordedError(messages.hostValueNotJson, { versionName, part });
    }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new WordedError(messages.hostValueNotObject, { versionName, part });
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
  if (!r?.success) throw r?.error?.message ? new Error(r.error.message) : new WordedError(messages.hostReadFailed, { versionName });
  const config = {
    ...parseConfigValue(r.Default, versionName, 'Default'),
    ...parseConfigValue(r.Custom, versionName, 'Custom'),
  };
  if (Object.keys(config).length === 0) {
    throw new WordedError(messages.hostReadEmpty, { versionName });
  }
  return config;
}

/**
 * Create (or, for an Admin, replace) a configuration profile with the given full
 * config object, copied from
 * the profile `copyOf`. Sets saveAsVersion:true so the host writes it as a NEW
 * non-active version.
 *
 * `copyOf` names the source as the host's own copy flow does, so settings copied
 * from it unchanged (its routing rules and class patterns) that no longer pass the
 * save checks are saved with a warning rather than refused.
 *
 * Returns the host's warnings: what the saved configuration will not do although
 * the save was accepted (empty when there are none).
 */
export async function saveConfigVersion(
  versionName: string,
  config: Record<string, unknown>,
  description: string,
  copyOf: string,
): Promise<string[]> {
  const customConfig = JSON.stringify({ ...config, saveAsVersion: true, copyOf });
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
    throw data.updateConfiguration?.error?.message
      ? new Error(data.updateConfiguration.error.message)
      : new WordedError(messages.hostSaveFailed, { versionName });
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
    throw data.setActiveVersion?.error?.message
      ? new Error(data.setActiveVersion.error.message)
      : new WordedError(messages.hostActivateFailed, { versionName });
  }
}
