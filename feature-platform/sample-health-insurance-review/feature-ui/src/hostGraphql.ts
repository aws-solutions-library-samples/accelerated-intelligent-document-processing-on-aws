// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { WordedError, defineMessages, type NoMessageValues } from './i18n.generated';

const messages = defineMessages<{
  noHostClient: NoMessageValues;
  emptyResponse: NoMessageValues;
  s3UploadFailed: { readonly status: string | number };
  notJson: { readonly label: string | number };
  notObject: { readonly label: string | number };
  couldNotRead: { readonly versionName: string | number };
}>({
  noHostClient: {
    id: 'extensions.sampleHealthInsuranceReview.errors.noHostClient',
    defaultMessage: 'Host API client not available (window.IdpFeatureHost.generateClient). The host UI may be older than the version that exposes it.',
    description: 'Error on the Rules Discovery tab when the web UI does not offer the client the page needs to call the host. window.IdpFeatureHost.generateClient is the name of a function: keep it as written. The host UI is the web UI.',
  },
  emptyResponse: {
    id: 'extensions.sampleHealthInsuranceReview.errors.emptyResponse',
    defaultMessage: 'Empty GraphQL response',
    description: 'Error on the Rules Discovery tab when the host answered with no data. GraphQL is the name of a query language: keep GraphQL.',
  },
  s3UploadFailed: {
    id: 'extensions.sampleHealthInsuranceReview.errors.s3UploadFailed',
    defaultMessage: 'S3 upload failed: HTTP {status}',
    description: 'Error on the Rules Discovery tab when the storage service refused the upload. S3 is the name of an Amazon storage service: keep S3. HTTP is a protocol name: keep HTTP. {status} is the HTTP status code, such as 403.',
  },
  notJson: {
    id: 'extensions.sampleHealthInsuranceReview.errors.notJson',
    defaultMessage: '{label} is not valid JSON',
    description: 'Error on the Rules Discovery tab when a part of a configuration version cannot be read. {label} names the configuration version and the part, such as sample-health-insurance-review: Custom: keep it as it is. JSON is a data format: keep JSON.',
  },
  notObject: {
    id: 'extensions.sampleHealthInsuranceReview.errors.notObject',
    defaultMessage: '{label} is not a configuration object',
    description: 'Error on the Rules Discovery tab when a part of a configuration version is not a set of settings. {label} names the configuration version and the part, such as sample-health-insurance-review: Custom: keep it as it is.',
  },
  couldNotRead: {
    id: 'extensions.sampleHealthInsuranceReview.errors.couldNotRead',
    defaultMessage: 'Could not read {versionName}',
    description: 'Error on the Rules Discovery tab when the host could not return a configuration version. {versionName} is the name of the configuration version, such as sample-health-insurance-review: keep it as it is.',
  },
});


/**
 * Calls the HOST's API directly from the feature UI through the host's
 * REST-backed, GraphQL-shaped client (`window.IdpFeatureHost.generateClient`).
 *
 * The host UI sends each operation as a `POST /op/<field>` to the host's API
 * Gateway REST API, where a dispatcher Lambda routes it by field name. The
 * client keeps the `graphql({ query, variables })` call shape, and the host
 * exposes it as a window global (see
 * src/ui/src/components/feature-page/feature-host-globals.ts) so features use
 * the same transport, carrying the user's Cognito token and group memberships.
 * (Calling `aws-amplify/api`'s generateClient().graphql() here instead throws
 * "No GraphQL endpoint configured in Amplify.configure()", because the host
 * configures no GraphQL endpoint in Amplify.)
 *
 * We use this for the Rules Discovery flow, which is built entirely on host
 * mutations/queries (uploadDiscoveryDocument, listDiscoveryJobs,
 * getConfigVersion). The feature contributes the UI; the host owns the
 * discovery pipeline and the config it writes to.
 *
 * NOTE on auth: listDiscoveryJobs and uploadDiscoveryDocument are restricted
 * to the Admin/Author Cognito groups (enforced server-side by the host), so the
 * Rules Discovery tab is shown to those groups only (discoveryAccess.ts). If a
 * call is refused anyway, the RulesDiscoveryView surfaces that as a friendly
 * "needs Admin or Author" message rather than the host API's raw error text.
 */

// Minimal structural type for the bits of the host client we use.
interface GraphqlClient {
  graphql: (operation: {
    query: string;
    variables?: Record<string, unknown>;
  }) => Promise<unknown>;
}

interface FeatureHostWindow {
  IdpFeatureHost?: { generateClient?: () => GraphqlClient };
}

/**
 * Lazily create the host client on first use — NOT at module-eval time.
 *
 * This UMD bundle is injected via a <script> tag; its top-level code can run
 * before the host has installed its `window.IdpFeatureHost` globals. By
 * deferring to first call (always inside a user-driven handler or a
 * mounted-component effect), the host globals are guaranteed to be present.
 * The client is memoised after the first call.
 */
let _client: GraphqlClient | null = null;
function getClient(): GraphqlClient {
  if (!_client) {
    const host = (window as unknown as FeatureHostWindow).IdpFeatureHost;
    if (!host?.generateClient) {
      throw new WordedError(messages.noHostClient);
    }
    _client = host.generateClient();
  }
  return _client;
}

const UPLOAD_DISCOVERY_DOCUMENT = /* GraphQL */ `
  mutation UploadDiscoveryDocument(
    $fileName: String!
    $contentType: String
    $bucket: String
    $version: String
    $discoveryType: String
  ) {
    uploadDiscoveryDocument(
      fileName: $fileName
      contentType: $contentType
      bucket: $bucket
      version: $version
      discoveryType: $discoveryType
    ) {
      presignedUrl
      objectKey
      usePostMethod
    }
  }
`;

// NOTE: select only fields that exist on DiscoveryJobListItem in the host
// schema. There is NO `discoveryType` field on that type — rules jobs are
// distinguished by `jobType == 'rules'` (the host's discovery_upload_resolver
// sets jobType='rules' for discoveryType='rules'). The REST transport returns
// the resolver's whole result regardless of the selection set, so the list
// below documents what this view reads rather than restricting the response.
const LIST_DISCOVERY_JOBS = /* GraphQL */ `
  query ListDiscoveryJobs {
    listDiscoveryJobs {
      DiscoveryJobs {
        jobId
        documentKey
        status
        statusMessage
        createdAt
        updatedAt
        errorMessage
        version
        jobType
      }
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

export interface DiscoveryJob {
  jobId: string;
  documentKey?: string;
  status: string;
  statusMessage?: string;
  createdAt?: string;
  updatedAt?: string;
  errorMessage?: string;
  version?: string;
  jobType?: string;
}

export interface PresignedUpload {
  presignedUrl: string;
  objectKey: string;
  usePostMethod: string;
}

type GraphQLResult<T> = { data?: T; errors?: Array<{ message: string }> };

/**
 * Turn anything thrown by `client.graphql(...)` into a readable message.
 *
 * The host's REST client does NOT reject with an `Error` on a network failure
 * or a non-2xx response — it rejects with a plain object
 * `{ errors: [{ message, errorType }] }`. A naive `String(e)` on that yields
 * the useless `[object Object]`. Call this in every catch so the UI shows the
 * host API's error text instead. (`unwrap` and `getClient` throw real
 * `Error`s, which pass through unchanged.)
 */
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
  if (r.errors?.length) {
    throw new Error(r.errors.map((e) => e.message).join('; '));
  }
  if (!r.data) throw new WordedError(messages.emptyResponse);
  return r.data;
}

/**
 * Request a presigned upload for a policy document, creating a `rules`
 * discovery job. `version` is the config version the discovered policy
 * classes are written into (the claims preset version).
 */
export async function uploadDiscoveryDocument(args: {
  fileName: string;
  contentType: string;
  bucket: string;
  version: string;
}): Promise<PresignedUpload> {
  const result = await getClient().graphql({
    query: UPLOAD_DISCOVERY_DOCUMENT,
    variables: { ...args, discoveryType: 'rules' },
  });
  const data = unwrap<{ uploadDiscoveryDocument: PresignedUpload }>(result);
  return data.uploadDiscoveryDocument;
}

/** PUT/POST the file to S3 using the presigned POST data the host returned. */
export async function uploadToS3(
  file: File,
  presignedUrl: string,
): Promise<void> {
  const presignedPostData = JSON.parse(presignedUrl) as {
    url: string;
    fields: Record<string, string>;
  };
  const formData = new FormData();
  Object.entries(presignedPostData.fields).forEach(([key, value]) => {
    formData.append(key, value);
  });
  formData.append('file', file);
  const resp = await fetch(presignedPostData.url, {
    method: 'POST',
    body: formData,
  });
  if (!resp.ok) {
    throw new WordedError(messages.s3UploadFailed, { status: resp.status });
  }
}

/** List discovery jobs, filtered to `rules` jobs (the ones this view drives). */
export async function listRulesDiscoveryJobs(): Promise<DiscoveryJob[]> {
  const result = await getClient().graphql({ query: LIST_DISCOVERY_JOBS });
  const data = unwrap<{ listDiscoveryJobs?: { DiscoveryJobs?: DiscoveryJob[] } }>(
    result,
  );
  const jobs = data.listDiscoveryJobs?.DiscoveryJobs ?? [];
  return jobs.filter((j) => j.jobType === 'rules');
}

export interface PolicyRule {
  name: string;
  description?: string;
}

export interface PolicyClass {
  policyType: string;
  description?: string;
  rules: PolicyRule[];
}

/**
 * Parse one of getConfigVersion's `Custom` / `Default` values into an object.
 * Over the host's REST dispatcher these arrive as JSON objects (the resolver
 * returns dicts and nothing re-encodes them); a JSON string is accepted too,
 * because that is the declared AWSJSON shape. Anything else throws, so a bad
 * read is reported rather than shown as "no policy classes".
 */
function parseConfigValue(value: unknown, label: string): Record<string, unknown> {
  if (value === undefined || value === null || value === '') return {};
  let parsed: unknown = value;
  if (typeof value === 'string') {
    try {
      parsed = JSON.parse(value) as unknown;
    } catch {
      throw new WordedError(messages.notJson, { label });
    }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new WordedError(messages.notObject, { label });
  }
  return parsed as Record<string, unknown>;
}

/**
 * Read the config version the discovery job wrote into and pull out the
 * `policy_classes`. Each class carries `x-aws-idp-policy-type` plus a
 * `rule_properties` map (ruleName -> { description }). `Custom` holds the
 * version's own overrides and `Default` the stack baseline, so the version's
 * `policy_classes` win when it has them. A refusal (`success: false`) throws.
 */
export async function getPolicyClasses(versionName: string): Promise<PolicyClass[]> {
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
  if (!r?.success) {
    if (r?.error?.message) throw new Error(r.error.message);
    throw new WordedError(messages.couldNotRead, { versionName });
  }
  const custom = parseConfigValue(r.Custom, `${versionName}: Custom`);
  const config = Array.isArray(custom.policy_classes)
    ? custom
    : parseConfigValue(r.Default, `${versionName}: Default`);
  const policyClasses = config.policy_classes;
  if (!Array.isArray(policyClasses)) return [];
  return policyClasses.map((pc) => {
    const entry = pc as Record<string, unknown>;
    const policyType =
      (entry['x-aws-idp-policy-type'] as string) ||
      (entry.$id as string) ||
      'unknown';
    const ruleProps = entry.rule_properties;
    const rules: PolicyRule[] =
      ruleProps && typeof ruleProps === 'object'
        ? Object.entries(ruleProps as Record<string, unknown>).map(
            ([name, def]) => ({
              name,
              description:
                def && typeof def === 'object'
                  ? ((def as Record<string, unknown>).description as string)
                  : undefined,
            }),
          )
        : [];
    return {
      policyType,
      description:
        typeof entry.description === 'string' ? entry.description : undefined,
      rules,
    };
  });
}
