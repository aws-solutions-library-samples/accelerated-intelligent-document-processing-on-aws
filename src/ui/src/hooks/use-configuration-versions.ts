// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState, useEffect, useContext, useMemo } from 'react';
import { createIntl, defineMessages, IntlContext, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import {
  getConfigVersions,
  getConfigVersion,
  setActiveVersion as setActiveVersionOp,
  deleteConfigVersion as deleteConfigVersionOp,
} from '../graphql/generated';
import useConfiguration from './use-configuration';
import useUserRole from './use-user-role';
import { publishConfigVersions } from './use-active-profile-hook-only';
import { scopeAllows } from '../utils/config-scope';
import type { ConfigVersion } from '../components/test-studio/utils/configVersionUtils';

const client = generateClient();
const logger = new ConsoleLogger('useConfigurationVersions');

const messages = defineMessages<{ activeProfile: { readonly name: string } }>({
  activeProfile: {
    id: 'common.configProfileOptions.active',
    defaultMessage: '{name} (Active)',
    description:
      'An entry of a configuration profile list (Upload Documents, the Reprocess and Skip All Reviews by profile dialogs and others): the active profile, the one newly uploaded documents use. {name} is the profile name, shown as it is.',
  },
});

const errorMessages = defineMessages<{
  noFetchResponse: NoMessageValues;
  fetchFailed: NoMessageValues;
  fetchOneFailed: NoMessageValues;
  setActiveFailed: NoMessageValues;
  noDeleteResponse: NoMessageValues;
  deleteFailed: NoMessageValues;
  nameReserved: NoMessageValues;
  nameActive: { readonly name: string };
  nameExists: { readonly name: string };
}>({
  noFetchResponse: {
    id: 'configuration.versions.noFetchResponse',
    defaultMessage: 'No response received from fetch versions operation',
    description:
      'Error when the request for the list of configuration profiles came back empty. Shown in an error message of a configuration screen.',
  },
  fetchFailed: {
    id: 'configuration.versions.fetchFailed',
    defaultMessage: 'Failed to fetch versions',
    description: 'Error when the list of configuration profiles could not be loaded and the server gave no reason.',
  },
  fetchOneFailed: {
    id: 'configuration.versions.fetchOneFailed',
    defaultMessage: 'Failed to fetch version',
    description: 'Error when one configuration profile could not be loaded and the server gave no reason.',
  },
  setActiveFailed: {
    id: 'configuration.versions.setActiveFailed',
    defaultMessage: 'Failed to set active version',
    description:
      'Error when making a configuration profile the active one (the one newly uploaded documents use) failed and the server gave no reason.',
  },
  noDeleteResponse: {
    id: 'configuration.versions.noDeleteResponse',
    defaultMessage: 'No response received from delete operation',
    description: 'Error when the request to delete a configuration profile came back empty.',
  },
  deleteFailed: {
    id: 'configuration.versions.deleteFailed',
    defaultMessage: 'Failed to delete version',
    description: 'Error when deleting a configuration profile failed and the server gave no reason.',
  },
  nameReserved: {
    id: 'configuration.versions.nameReserved',
    defaultMessage: 'Cannot create version "default" - this name is reserved. Please use a different name.',
    description:
      'Error when saving a new configuration profile named default, the name of the built-in profile. The word default in quotes is the literal name.',
  },
  nameActive: {
    id: 'configuration.versions.nameActive',
    defaultMessage:
      'Cannot create version "{name}" - this name is already used by the active version. Please change the active version first or use a different name.',
    description:
      'Error when saving a new configuration profile under the name of the active profile. {name} is the profile name, shown as typed.',
  },
  nameExists: {
    id: 'configuration.versions.nameExists',
    defaultMessage: 'A configuration profile named "{name}" already exists. Please choose a different name.',
    description:
      'Error when saving a new configuration profile under the name of an existing one, which would overwrite it. {name} is the profile name, shown as typed.',
  },
});

const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/** A list failure this hook words itself, carried to the catch block unformatted. */
class ListFailure extends Error {
  constructor(readonly said: MessageDescriptor) {
    super(englishIntl.formatMessage(said));
  }
}

/**
 * The label of the active profile in a profile list, in the UI's language. Without an
 * `IntlProvider` (a bare hook test) it is the English.
 */
export const activeProfileLabel = (intl: IntlShape | null, name: string): string =>
  (intl ?? englishIntl).formatMessage(messages.activeProfile, { name });

interface VersionOption {
  label: string;
  value: string;
}

interface UseConfigurationVersionsReturn {
  versions: ConfigVersion[];
  loading: boolean;
  /** True once the first list request has settled, whether or not it succeeded. */
  loaded: boolean;
  error: string | null;
  /** Re-reads the profiles; resolves to the list the server returned, before this hook's scope filter, or null when the read failed. */
  fetchVersions: () => Promise<ConfigVersion[] | null>;
  fetchVersion: (versionName: string) => Promise<{ schema: unknown; default: unknown; custom: unknown }>;
  setActiveVersion: (versionName: string) => Promise<Record<string, unknown>>;
  /** `warnings`: what the saved profile will not do, although the save was accepted. */
  saveAsNewVersion: (
    configuration: Record<string, unknown>,
    versionName: string,
    description: string,
  ) => Promise<{ success: boolean; error?: string; warnings?: string[] }>;
  getVersionOptions: () => VersionOption[];
  deleteVersion: (versionName: string, skipRefresh?: boolean) => Promise<Record<string, unknown>>;
}

const useConfigurationVersions = (): UseConfigurationVersionsReturn => {
  // The UI language when there is a provider; a bare hook test gets the English labels.
  const intl = useContext(IntlContext) as IntlShape | null;
  const t = intl ?? englishIntl;
  const [allVersions, setAllVersions] = useState<ConfigVersion[]>([]);
  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false);
  // The list's error: the server's text, or one of this hook's messages worded where `error` is
  // read, so it follows a language switch without the list being read again.
  const [failure, setError] = useState<string | MessageDescriptor | null>(null);
  const error = useMemo(() => (failure === null || typeof failure === 'string' ? failure : t.formatMessage(failure)), [failure, t]);

  // Get updateConfiguration from useConfiguration hook
  const { updateConfiguration } = useConfiguration(null);

  // Get user's configuration profile scope for filtering
  const { allowedConfigVersions } = useUserRole();

  // Filter versions by the user's allowed scope (null/empty = unrestricted).
  //
  // A scope entry may be a glob (`tenant-a_*`), so this must not be an exact
  // `includes` — `scopeAllows` is the mirror of the server's `scope_allows` and
  // is the only thing that knows which entries are patterns. An exact comparison
  // leaves a caller scoped to a pattern with an EMPTY picklist and no way to
  // reprocess a document, even though the server allows every profile the pattern
  // covers. When the scope is unrestricted the unfiltered array is returned by
  // identity, so consumers' effects do not see a new array on every render.
  const versions = allowedConfigVersions?.length
    ? allVersions.filter((v) => scopeAllows(allowedConfigVersions, v.versionName))
    : allVersions;

  const fetchVersions = async (): Promise<ConfigVersion[] | null> => {
    setLoading(true);
    setError(null);

    try {
      const result = await client.graphql({ query: getConfigVersions });
      const response = result.data.getConfigVersions;

      // Handle null response
      if (!response) {
        throw new ListFailure(errorMessages.noFetchResponse);
      }

      if (!response.success) {
        if (response.error?.message) throw new Error(response.error.message);
        throw new ListFailure(errorMessages.fetchFailed);
      }

      const fetchedVersions = (response.versions || []).filter(Boolean) as ConfigVersion[];
      logger.info(
        'Fetched versions:',
        fetchedVersions.map((v) => ({ name: v.versionName, description: v.description, created: v.created, isActive: v.isActive })),
      );
      setAllVersions(fetchedVersions);
      // The app's one answer to "is the active profile hook-only?" follows every read.
      publishConfigVersions(fetchedVersions);
      return fetchedVersions;
    } catch (err: unknown) {
      logger.error('Error fetching configuration profiles:', err);
      console.error('Full error object:', err);
      const graphqlErr = err as { errors?: { message: string }[]; message?: string };
      if (graphqlErr.errors) {
        console.error('GraphQL errors:', graphqlErr.errors);
        graphqlErr.errors.forEach((gqlError, index) => {
          console.error(`Error ${index + 1}:`, gqlError.message);
        });
      }
      setError(err instanceof ListFailure ? err.said : graphqlErr.message || errorMessages.fetchFailed);
      return null;
    } finally {
      setLoading(false);
      setLoaded(true);
    }
  };

  const fetchVersion = async (versionName: string): Promise<{ schema: unknown; default: unknown; custom: unknown }> => {
    try {
      const result = await client.graphql({
        query: getConfigVersion,
        variables: { versionName },
      });
      const response = result.data.getConfigVersion;

      if (!response?.success) {
        throw new Error(response?.error?.message || t.formatMessage(errorMessages.fetchOneFailed));
      }

      return {
        schema: response.Schema,
        default: response.Default,
        custom: response.Custom,
      };
    } catch (err) {
      logger.error('Error fetching configuration profile:', err);
      throw err;
    }
  };

  const setActiveVersion = async (versionName: string): Promise<Record<string, unknown>> => {
    try {
      const result = await client.graphql({
        query: setActiveVersionOp,
        variables: { versionName },
      });
      const response = result.data.setActiveVersion;

      if (!response?.success) {
        throw new Error(response?.error?.message || t.formatMessage(errorMessages.setActiveFailed));
      }

      // Refresh versions list after setting active
      await fetchVersions();

      return response as Record<string, unknown>;
    } catch (err) {
      logger.error('Error setting active version:', err);
      throw err;
    }
  };

  const saveAsNewVersion = async (
    configuration: Record<string, unknown>,
    versionName: string,
    description: string,
  ): Promise<{ success: boolean; error?: string; warnings?: string[] }> => {
    try {
      // Check if version name is "default"
      if (versionName === 'default') {
        return {
          success: false,
          error: t.formatMessage(errorMessages.nameReserved),
        };
      }

      // Check if version name conflicts with active version
      const activeVersion = versions.find((v) => v.isActive);
      if (activeVersion && versionName === activeVersion.versionName) {
        return {
          success: false,
          error: t.formatMessage(errorMessages.nameActive, { name: versionName }),
        };
      }

      // Reject a name that is already taken. The backend's saveAsVersion path
      // writes straight to the named version, so without this check a typo'd or
      // reused name silently overwrites that profile's configuration with the
      // one being saved. (The overwrite does cut a revision, so the previous
      // state stays recoverable from revision history — but the user gets no
      // warning at all, which is the bug.) Callers that legitimately want to
      // replace an existing profile should use updateConfiguration instead.
      if (versions.some((v) => v.versionName === versionName)) {
        return {
          success: false,
          error: t.formatMessage(errorMessages.nameExists, { name: versionName }),
        };
      }

      // Add saveAsVersion flag to the configuration
      const configWithFlag = {
        ...configuration,
        saveAsVersion: true,
      };

      // Use the same format as regular updateConfiguration calls with saveAsVersion flag.
      // The reason a save fails (a validation refusal, for example) and the
      // warnings of one that succeeds are returned to the caller to show (#2365).
      const reported: { error?: string; warnings?: string[] } = {};
      const success = await updateConfiguration(versionName, configWithFlag, description, {
        onError: (message) => {
          reported.error = message;
        },
        onWarnings: (warnings) => {
          reported.warnings = warnings;
        },
      });

      // Every caller has its own message for a failure that gives no reason.
      if (!success) {
        return { success: false, error: reported.error };
      }

      // Refresh versions list after saving new version
      await fetchVersions();

      return { success: true, warnings: reported.warnings };
    } catch (err) {
      logger.error('Error saving as new version for', versionName, ':', err);
      throw err;
    }
  };

  const deleteVersion = async (versionName: string, skipRefresh: boolean = false): Promise<Record<string, unknown>> => {
    try {
      const result = await client.graphql({
        query: deleteConfigVersionOp,
        variables: { versionName },
      });
      const response = result.data.deleteConfigVersion;

      if (!response) {
        throw new Error(t.formatMessage(errorMessages.noDeleteResponse));
      }

      if (!response.success) {
        throw new Error(response.error?.message || t.formatMessage(errorMessages.deleteFailed));
      }

      // Only refresh if not skipping
      if (!skipRefresh) {
        await fetchVersions();
      }

      return response as Record<string, unknown>;
    } catch (err) {
      logger.error('Error deleting version:', err);
      throw err;
    }
  };

  useEffect(() => {
    fetchVersions();
  }, []);

  // Utility function to generate version options for Select components.
  // Sorted alphanumerically by version name (numeric-aware, so "v2" sorts
  // before "v10") to give the picklists a stable, predictable order.
  const getVersionOptions = (): VersionOption[] => {
    const name = (version: ConfigVersion): string =>
      version.isActive ? activeProfileLabel(intl, version.versionName) : version.versionName;
    return [...versions]
      .sort((a, b) => a.versionName.localeCompare(b.versionName, undefined, { numeric: true, sensitivity: 'base' }))
      .map((version) => {
        const truncatedDescription =
          version.description && version.description.length > 50 ? `${version.description.substring(0, 50)}...` : version.description;

        return {
          label: `${name(version)}${truncatedDescription ? ` - ${truncatedDescription}` : ''}`,
          value: version.versionName,
        };
      });
  };

  return {
    versions,
    loading,
    loaded,
    error,
    fetchVersions,
    fetchVersion,
    setActiveVersion,
    saveAsNewVersion,
    getVersionOptions,
    deleteVersion,
  };
};

export default useConfigurationVersions;
