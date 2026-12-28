// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCallback, useState } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../api/client-shim';
import { describeServerText } from './utils/graphql-error';
import { listTenants, putTenant, deleteTenant } from '../graphql/generated';

const logger = new ConsoleLogger('useTenants');
const client = generateClient();

/**
 * One tenant declaration: the Input-bucket prefixes and the Configuration Profile
 * pattern that belong to one tenant. See `idp_common/config/tenants.py`.
 */
export interface Tenant {
  tenantId: string;
  /** Folder prefixes, each ending in '/'. Disjoint from every other tenant's. */
  prefixes: string[];
  /** A literal stem ending in '-', '_' or '.', then '*' — e.g. `acme-*`. */
  profilePattern: string;
  /** Claim or entitlement values that grant this tenant (TenantGrantSource IdpClaim or Api). */
  grantedBy?: string[] | null;
  description?: string | null;
  createdAt?: string | null;
  createdBy?: string | null;
  updatedAt?: string | null;
  updatedBy?: string | null;
}

/**
 * The scope written for a user an identity provider or entitlement push grants no
 * tenant. No profile name can equal it, so it means "no access". Mirrors
 * `NO_TENANT_GRANTED` in `idp_common/user_scope.py`; never display it as a profile.
 */
export const NO_TENANT_GRANTED = '!no-tenant-granted';

/** The stack's `TenantGrantSource` parameter: who grants a user's tenant. */
export type GrantSource = 'Manual' | 'IdpClaim' | 'Api';

/** The stack's `TenantIsolationMode` parameter, as the server reports it. */
export type IsolationMode = 'Strict' | 'Off';

// The server's two isolation values, named so the stored value is written once.
export const ISOLATION_STRICT: IsolationMode = 'Strict';
export const ISOLATION_OFF: IsolationMode = 'Off';

// The server's three grant sources, named the same way.
export const GRANT_MANUAL: GrantSource = 'Manual';
export const GRANT_IDP_CLAIM: GrantSource = 'IdpClaim';
export const GRANT_API: GrantSource = 'Api';

export interface PutTenantInput {
  tenantId: string;
  prefixes: string[];
  profilePattern: string;
  grantedBy?: string[];
  description?: string;
}

/**
 * Server errors are surfaced verbatim, as `useConfigPrefixMappings` does: a
 * boundary refusal ("Prefix 'clients/acme/' overlaps tenant 'globex'…", "Existing
 * prefix mapping conflicts with this tenant set…") names exactly what to change,
 * and paraphrasing it would throw that away.
 *
 * The hook keeps what happened, not a sentence: the server's own text when it gave
 * one (`detail`), otherwise which operation failed (`kind`). The sentence for a
 * `kind` is made while rendering, so it follows the language when it changes.
 */
type ErrorKind = 'load' | 'save' | 'delete' | 'text';
interface ErrorState {
  kind: ErrorKind;
  detail: string;
}

const messages = defineMessages<{ loadFailed: NoMessageValues; saveFailed: NoMessageValues; deleteFailed: NoMessageValues }>({
  loadFailed: {
    id: 'tenants.hook.loadFailed',
    defaultMessage: 'Failed to load tenants',
    description:
      'Error banner on the Prefix Mappings page, in the Tenants section, when the tenant list could not be read and the server gave no message.',
  },
  saveFailed: {
    id: 'tenants.hook.saveFailed',
    defaultMessage: 'Failed to save the tenant',
    description: 'Error shown in the Create or Edit tenant dialog when saving failed and the server gave no message.',
  },
  deleteFailed: {
    id: 'tenants.hook.deleteFailed',
    defaultMessage: 'Failed to delete the tenant',
    description: 'Error banner in the Tenants section when deleting a tenant failed and the server gave no message.',
  },
});

const useTenants = () => {
  const intl = useIntl();
  const [tenants, setTenants] = useState<Tenant[]>([]);
  const [isolationMode, setIsolationMode] = useState<IsolationMode | null>(null);
  // `null` until read, and on a failed read: callers must not assume Manual then.
  const [grantSource, setGrantSource] = useState<GrantSource | null>(null);
  const [loading, setLoading] = useState(false);
  // False until the first listTenants call settles, so a caller can tell "not read yet"
  // from "could not be read" (both leave grantSource null).
  const [loaded, setLoaded] = useState(false);
  const [errorState, setErrorState] = useState<ErrorState | null>(null);
  // The same shape as before for every consumer: a string, or null. Only a string or null can be set from outside.
  const setError = useCallback((next: string | null) => setErrorState(next === null ? null : { kind: 'text', detail: next }), []);
  const fail = useCallback((kind: ErrorKind, detail?: string | null) => setErrorState({ kind, detail: detail || '' }), []);
  const error =
    errorState === null
      ? null
      : errorState.kind === 'text'
        ? errorState.detail
        : (errorState.detail && describeServerText(errorState.detail, intl)) ||
          intl.formatMessage(
            errorState.kind === 'load' ? messages.loadFailed : errorState.kind === 'save' ? messages.saveFailed : messages.deleteFailed,
          );

  const loadTenants = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await client.graphql({ query: listTenants });
      const response = result.data.listTenants;
      if (!response?.success) {
        fail('load', response?.error?.message);
        setTenants([]);
        return;
      }
      setTenants((response.tenants ?? []).filter(Boolean) as Tenant[]);
      setIsolationMode(response.isolationMode === ISOLATION_STRICT ? ISOLATION_STRICT : ISOLATION_OFF);
      const source = response.grantSource;
      // Anything other than the three known values is unknown, not Manual: reading
      // an absent field as Manual would offer scope edits the server then refuses.
      setGrantSource(source === GRANT_MANUAL || source === GRANT_IDP_CLAIM || source === GRANT_API ? source : null);
    } catch (err) {
      logger.error('Error loading tenants', err);
      fail('load');
      setTenants([]);
    } finally {
      setLoading(false);
      setLoaded(true);
    }
  }, [fail, setError]);

  const saveTenant = useCallback(
    async (input: PutTenantInput): Promise<boolean> => {
      setError(null);
      try {
        const result = await client.graphql({
          query: putTenant,
          variables: {
            tenantId: input.tenantId,
            prefixes: input.prefixes,
            profilePattern: input.profilePattern,
            description: input.description || undefined,
            grantedBy: input.grantedBy ?? [],
          },
        });
        const response = result.data.putTenant;
        if (!response?.success) {
          fail('save', response?.error?.message);
          return false;
        }
        return true;
      } catch (err) {
        logger.error('Error saving a tenant', err);
        fail('save');
        return false;
      }
    },
    [fail, setError],
  );

  const removeTenant = useCallback(
    async (tenantId: string): Promise<boolean> => {
      setError(null);
      try {
        const result = await client.graphql({ query: deleteTenant, variables: { tenantId } });
        const response = result.data.deleteTenant;
        if (!response?.success) {
          fail('delete', response?.error?.message);
          return false;
        }
        return true;
      } catch (err) {
        logger.error('Error deleting a tenant', err);
        fail('delete');
        return false;
      }
    },
    [fail, setError],
  );

  return { tenants, isolationMode, grantSource, loading, loaded, error, setError, loadTenants, saveTenant, removeTenant };
};

export default useTenants;
