// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState, useEffect, useRef, useContext, useMemo } from 'react';
import { createIntl, defineMessages, IntlContext, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { getConfigVersion, updateConfiguration as updateConfigurationOp } from '../graphql/generated';
import { parsePolicyRuleFindings, type PolicyRuleFindings } from '../components/json-schema-builder/utils/specificity';
import { deepMerge } from '../utils/configUtils';
import { parseConfigurationData } from '../graphql/awsjson-parsers';
import { AppContext } from '../contexts/app';
import { describeApiError, isAuthorizationError } from './utils/graphql-error';

const client = generateClient();
const logger = new ConsoleLogger('useConfiguration');

const messages = defineMessages<{
  loadFailedNoReason: NoMessageValues;
  loadFailed: { readonly error: string };
  invalidSchema: { readonly type: string };
  invalidDefault: NoMessageValues;
  unknownGraphqlError: NoMessageValues;
  saved: { readonly warnings: string };
  updateFailedNoReason: NoMessageValues;
  saveAction: NoMessageValues;
  updateFailed: { readonly versionName: string; readonly error: string };
}>({
  loadFailedNoReason: {
    id: 'configuration.load.failedNoReason',
    defaultMessage: 'Failed to load configuration',
    description:
      'Reason given when the configuration of a profile could not be loaded and the server sent none. Shown after the colon of the message "Failed to load configuration: ..." on the Configuration page.',
  },
  loadFailed: {
    id: 'configuration.load.failed',
    defaultMessage: 'Failed to load configuration: {error}',
    description:
      'Error that replaces the Configuration page when the configuration of a profile could not be loaded. {error} is the reason, the text the server sent shown as it is.',
  },
  invalidSchema: {
    id: 'configuration.load.invalidSchema',
    defaultMessage: 'Invalid schema data structure {type}',
    description:
      'Reason shown after "Failed to load configuration:" when the configuration schema the server sent is not an object. {type} is the JavaScript type name of what arrived, such as string, shown as it is.',
  },
  invalidDefault: {
    id: 'configuration.load.invalidDefault',
    defaultMessage: 'Invalid default configuration data structure',
    description: 'Reason shown after "Failed to load configuration:" when the default configuration the server sent is not an object.',
  },
  unknownGraphqlError: {
    id: 'configuration.save.unknownGraphqlError',
    defaultMessage: 'Unknown GraphQL error',
    description: 'Reason standing in for an API error that came with no message, in a failed load or save of a configuration.',
  },
  saved: {
    id: 'configuration.save.savedWithWarnings',
    defaultMessage: 'Configuration saved. Note: {warnings}',
    description:
      'Success notification after saving a configuration the server accepted with warnings (things the saved configuration will not do). {warnings} is the warnings the server sent, joined by spaces, shown as they are.',
  },
  updateFailedNoReason: {
    id: 'configuration.save.failedNoReason',
    defaultMessage: 'Failed to update configuration',
    description: 'Reason given when saving a configuration failed and the server sent none.',
  },
  saveAction: {
    id: 'configuration.save.action',
    defaultMessage: 'save the configuration',
    description:
      'Verb phrase naming what failed in the message "You do not have permission to save the configuration." and similar, when saving a configuration is refused. It follows "to" or "Failed to".',
  },
  updateFailed: {
    id: 'configuration.save.failed',
    defaultMessage: 'Failed to update configuration for version {versionName}: {error}',
    description:
      'Error that replaces the Configuration page when saving a configuration failed. {versionName} is the configuration profile name, shown as stored; {error} is the reason, the text the server sent shown as it is.',
  },
});

/** Without an `IntlProvider` (a bare hook test) the text is the English. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/**
 * Why a load or save failed: the server's own text (shown as it is), one of this hook's messages,
 * or several of those joined, as an API error with several entries is.
 */
type Reason = string | { readonly message: MessageDescriptor; readonly values?: Record<string, string> } | readonly Reason[];

const sayReason = (intl: IntlShape, reason: Reason): string => {
  if (typeof reason === 'string') return reason;
  if (Array.isArray(reason)) return (reason as readonly Reason[]).map((part) => sayReason(intl, part)).join('; ');
  const said = reason as { message: MessageDescriptor; values?: Record<string, string> };
  return intl.formatMessage(said.message, said.values);
};

/** A failure this hook words itself, carried to the catch block with its reason unformatted. */
class ReasonedError extends Error {
  constructor(readonly reason: Reason) {
    super(sayReason(englishIntl, reason));
  }
}

/** The reason out of whatever was thrown: Error instances, Amplify GraphQL errors, plain objects. */
const reasonOf = (err: unknown): Reason => {
  if (err instanceof ReasonedError) return err.reason;
  if (err instanceof Error) return err.message;
  if (err && typeof err === 'object' && 'errors' in err && Array.isArray((err as Record<string, unknown>).errors)) {
    const gqlErrors = (err as Record<string, unknown>).errors as Array<Record<string, unknown>>;
    return gqlErrors.map((e): Reason => (e.message as string) || { message: messages.unknownGraphqlError });
  }
  if (err && typeof err === 'object') return JSON.stringify(err);
  return String(err);
};

/**
 * The page's error, kept unformatted and worded where `error` is read, so it follows a language
 * switch without anything being fetched again.
 */
type Failure =
  | { readonly kind: 'load'; readonly reason: Reason }
  | { readonly kind: 'update'; readonly versionName: string; readonly reason: Reason };

/**
 * Receives what a save reported. `error` holds a failure's reason too, but only
 * for the component that owns this hook instance, and the next flash message
 * replaces the app's; a caller that renders its own message (the copy-profile
 * dialog, through saveAsNewVersion) needs it here.
 */
interface SaveReport {
  /** The reason the save failed. */
  onError?: (message: string) => void;
  /** What the saved configuration will not do, although the save was accepted. */
  onWarnings?: (warnings: string[]) => void;
}

/** Return type for the useConfiguration hook */
interface UseConfigurationReturn {
  schema: Record<string, unknown> | null;
  defaultConfig: Record<string, unknown> | null;
  customConfig: Record<string, unknown> | null;
  mergedConfig: Record<string, unknown> | null;
  /** Policy rules the server found may hold values from one document; null until loaded. */
  policyRuleFindings: PolicyRuleFindings | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  fetchConfiguration: (fetchVersionName: string, silent?: boolean) => Promise<void>;
  updateConfiguration: (
    targetVersionName: string,
    newCustomConfig: unknown,
    description?: string | null,
    report?: SaveReport,
  ) => Promise<boolean>;
  resetToDefault: (path: string) => { path: string; defaultValue: unknown } | false;
  isCustomized: (path: string) => boolean;
}

// Utility function to check if two values are numerically equivalent
// Handles cases where 5 and 5.0, or "5" and 5 should be considered equal
const areNumericValuesEqual = (val1: unknown, val2: unknown): boolean => {
  // If both are numbers, direct comparison
  if (typeof val1 === 'number' && typeof val2 === 'number') {
    return val1 === val2;
  }

  // Try to parse both as numbers
  const num1 = typeof val1 === 'number' ? val1 : parseFloat(val1 as string);
  const num2 = typeof val2 === 'number' ? val2 : parseFloat(val2 as string);

  // Both must be valid numbers for numeric comparison
  if (!Number.isNaN(num1) && !Number.isNaN(num2)) {
    return num1 === num2;
  }

  return false;
};

// Check if a value could be interpreted as a number
const isNumericValue = (val: unknown): boolean => {
  if (typeof val === 'number') return true;
  if (typeof val === 'string' && val.trim() !== '') {
    return !Number.isNaN(parseFloat(val)) && isFinite(Number(val));
  }
  return false;
};

/** Describes a JSON Schema property, used for recursive normalization of config values. */
interface SchemaProperty {
  type?: string;
  properties?: Record<string, SchemaProperty>;
  items?: SchemaProperty;
  [key: string]: unknown;
}

// Utility function to normalize boolean values from strings
const normalizeBooleans = (obj: Record<string, unknown>, schema: Record<string, unknown>): Record<string, unknown> => {
  if (!obj || !schema) return obj;

  const normalizeValue = (value: unknown, propertySchema: SchemaProperty): unknown => {
    // Handle boolean fields that might be strings
    if (propertySchema?.type === 'boolean') {
      if (typeof value === 'string') {
        if (value.toLowerCase() === 'true') return true;
        if (value.toLowerCase() === 'false') return false;
      }
      return value;
    }

    // Handle objects recursively
    if (value && typeof value === 'object' && !Array.isArray(value) && propertySchema?.properties) {
      const normalized = { ...(value as Record<string, unknown>) };
      Object.keys(normalized).forEach((key) => {
        if (propertySchema.properties![key]) {
          normalized[key] = normalizeValue(normalized[key], propertySchema.properties![key]);
        }
      });
      return normalized;
    }

    // Handle arrays
    if (Array.isArray(value) && propertySchema?.items) {
      return value.map((item: unknown) => normalizeValue(item, propertySchema.items!));
    }

    return value;
  };

  const normalized: Record<string, unknown> = { ...obj };
  const schemaProperties = (schema as SchemaProperty).properties;
  if (schemaProperties) {
    Object.keys(normalized).forEach((key) => {
      if (schemaProperties[key]) {
        normalized[key] = normalizeValue(normalized[key], schemaProperties[key]);
      }
    });
  }

  return normalized;
};

// Utility: Get value at path in nested object
const getValueAtPath = (obj: Record<string, unknown>, path: string): unknown => {
  if (!obj || !path) return undefined;
  const segments = path.split(/[.[\]]+/).filter(Boolean);
  return segments.reduce((acc: unknown, segment) => {
    if (acc === null || acc === undefined) return undefined;
    return (acc as Record<string, unknown>)[segment];
  }, obj as unknown);
};

// Utility: Set value at path in nested object (immutable)
const _setValueAtPath = (obj: Record<string, unknown>, path: string, value: unknown): Record<string, unknown> => {
  if (!obj || !path) return obj;
  const segments = path.split(/[.[\]]+/).filter(Boolean);
  const result = JSON.parse(JSON.stringify(obj)); // Deep clone

  let current: Record<string, unknown> = result;
  for (let i = 0; i < segments.length - 1; i += 1) {
    const segment = segments[i];
    if (!(segment in current)) {
      // Create intermediate object or array
      const nextSegment = segments[i + 1];
      current[segment] = /^\d+$/.test(nextSegment) ? [] : {};
    }
    // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
    current = current[segment] as Record<string, unknown>;
  }

  current[segments[segments.length - 1]] = value;
  return result;
};

// Utility: Remove value at path from nested object (immutable)
// Returns new object with the path removed, and cleans up empty parent objects
const _removeValueAtPath = (obj: Record<string, unknown>, path: string): Record<string, unknown> => {
  if (!obj || !path) return obj;
  const segments = path.split(/[.[\]]+/).filter(Boolean);
  const result = JSON.parse(JSON.stringify(obj)); // Deep clone

  // Helper to remove empty parent objects recursively
  const cleanupEmptyParents = (object: Record<string, unknown>, segs: string[], depth: number = 0): void => {
    if (depth >= segs.length - 1) {
      // At the target level, delete the key
      delete object[segs[depth]];
      return;
    }

    const segment = segs[depth];
    if (!(segment in object)) return;

    cleanupEmptyParents(object[segment] as Record<string, unknown>, segs, depth + 1);

    // If parent is now empty, delete it too
    if (typeof object[segment] === 'object' && Object.keys(object[segment] as Record<string, unknown>).length === 0) {
      delete object[segment];
    }
  };

  cleanupEmptyParents(result, segments);
  return result;
};

// Utility: Compute diff between two configs (returns only changes)
// Note: This only returns CHANGED values, never deletions
// Custom config is always complete, never has missing keys
const _getDiff = (oldConfig: Record<string, unknown>, newConfig: Record<string, unknown>): Record<string, unknown> => {
  const diff: Record<string, unknown> = {};

  const setDiffValue = (obj: Record<string, unknown>, path: string[], value: unknown): void => {
    let current: Record<string, unknown> = obj;
    for (let i = 0; i < path.length - 1; i += 1) {
      const segment = path[i];
      if (!(segment in current)) {
        current[segment] = {};
      }
      // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
      current = current[segment] as Record<string, unknown>;
    }
    current[path[path.length - 1]] = value;
  };

  const computeDiff = (oldObj: Record<string, unknown> | undefined, newObj: Record<string, unknown>, path: string[] = []): void => {
    // Only check for new or changed keys (no deletions)
    Object.keys(newObj).forEach((key) => {
      const newValue = newObj[key];
      const oldValue = oldObj ? oldObj[key] : undefined;
      const currentPath = [...path, key];

      // Nested objects - recurse
      if (
        newValue &&
        oldValue &&
        typeof newValue === 'object' &&
        typeof oldValue === 'object' &&
        !Array.isArray(newValue) &&
        !Array.isArray(oldValue)
      ) {
        computeDiff(oldValue as Record<string, unknown>, newValue as Record<string, unknown>, currentPath);
      }
      // Value changed or is new
      else if (JSON.stringify(newValue) !== JSON.stringify(oldValue)) {
        setDiffValue(diff, currentPath, newValue);
      }
    });

    // Note: We do NOT check for deleted keys
    // Custom config should always be complete
    // "Reset to default" means setting the default VALUE, not deleting the key
  };

  computeDiff(oldConfig, newConfig);
  return diff;
};

/**
 * Load one Configuration Profile's schema, default and custom configuration.
 *
 * `versionName` is fetched on mount and whenever it changes. Pass null for the
 * hook to fetch nothing itself: while the profile is not yet known to be one the
 * caller may read, or while the caller reads through `fetchConfiguration`
 * instead. `loading` is true until a request has settled.
 *
 * Only the most recent request is applied, whether `versionName` or a call to
 * `fetchConfiguration` made it. An earlier request that answers later is
 * discarded, configuration and error alike, and `loading` and `refreshing` both
 * clear when the most recent request settles.
 */
const useConfiguration = (versionName: string | null): UseConfigurationReturn => {
  const appContext = useContext(AppContext);
  const [schema, setSchema] = useState<Record<string, unknown> | null>(null);
  const [defaultConfig, setDefaultConfig] = useState<Record<string, unknown> | null>(null);
  const [customConfig, setCustomConfig] = useState<Record<string, unknown> | null>(null);
  const [mergedConfig, setMergedConfig] = useState<Record<string, unknown> | null>(null);
  const [policyRuleFindings, setPolicyRuleFindings] = useState<PolicyRuleFindings | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [failure, setError] = useState<Failure | null>(null);
  const latestRequest = useRef(0);
  const intl: IntlShape = (useContext(IntlContext) as IntlShape | null) ?? englishIntl;
  const error = useMemo((): string | null => {
    if (!failure) return null;
    const reason = sayReason(intl, failure.reason);
    return failure.kind === 'load'
      ? intl.formatMessage(messages.loadFailed, { error: reason })
      : intl.formatMessage(messages.updateFailed, { versionName: failure.versionName, error: reason });
  }, [failure, intl]);

  const fetchConfiguration = async (fetchVersionName: string, silent: boolean = false): Promise<void> => {
    latestRequest.current += 1;
    const request = latestRequest.current;
    const isLatest = (): boolean => request === latestRequest.current;
    // Use different loading states for initial load vs background refresh
    if (silent) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      logger.debug('Fetching configuration for versionName:', fetchVersionName);
      const result = await client.graphql({
        query: getConfigVersion,
        variables: { versionName: fetchVersionName },
      });
      logger.debug('API response version', fetchVersionName, result);
      if (!isLatest()) {
        logger.debug('Discarding the answer to a superseded request for', fetchVersionName);
        return;
      }

      const response = result.data.getConfigVersion;

      if (!response?.success) {
        throw new ReasonedError(response?.error?.message || { message: messages.loadFailedNoReason });
      }

      const { Schema, Default, Custom } = response;
      // Read on every load, a save's silent reload included, so the flags follow the saved rules.
      setPolicyRuleFindings(parsePolicyRuleFindings((response as { policyRuleFindings?: unknown }).policyRuleFindings));

      // Log raw data types
      logger.debug('Raw data types:', {
        Schema: typeof Schema,
        Default: typeof Default,
        Custom: typeof Custom,
      });

      // Parse AWSJSON fields using typed parsers
      let schemaObj = parseConfigurationData(Schema as string) as Record<string, unknown>;
      const defaultObj = parseConfigurationData(Default as string) as Record<string, unknown>;
      let customObj = parseConfigurationData(Custom as string) as Record<string, unknown>;

      // Unwrap nested Schema object if present
      if (schemaObj && schemaObj.Schema) {
        schemaObj = schemaObj.Schema as Record<string, unknown>;
        logger.debug('Unwrapped nested Schema object');
      }

      // Use empty object if Custom parsing returned null
      if (!customObj) {
        logger.warn('Version configuration is empty or missing, using empty object');
        customObj = {};
      }

      // Debug the parsed objects
      logger.debug('Parsed schema:', schemaObj);
      logger.debug('Parsed default config:', defaultObj);
      logger.debug('Parsed version config:', customObj);

      // Validate the parsed objects
      if (!schemaObj || typeof schemaObj !== 'object') {
        throw new ReasonedError({ message: messages.invalidSchema, values: { type: typeof schemaObj } });
      }

      if (!defaultObj || typeof defaultObj !== 'object') {
        throw new ReasonedError({ message: messages.invalidDefault });
      }

      setSchema(schemaObj);

      // Normalize boolean values in both default and version configs
      const normalizedDefaultObj = normalizeBooleans(defaultObj, schemaObj);
      const normalizedCustomObj = normalizeBooleans(customObj, schemaObj);

      setDefaultConfig(normalizedDefaultObj);
      setCustomConfig(normalizedCustomObj);

      // IMPORTANT: Frontend merges Default + Custom for display
      // DESIGN PATTERN:
      // - Default = full stack baseline (from deployment)
      // - Custom = SPARSE DELTAS ONLY (only user-modified fields)
      // - mergedConfig = Default deep-updated with Custom = what we display
      //
      // This design allows:
      // - Stack upgrades to safely update Default without losing user customizations
      // - Empty Custom = all defaults (clean reset capability)
      // - User customizations survive stack deployments
      const activeConfig = deepMerge(normalizedDefaultObj, normalizedCustomObj);

      logger.debug('Merged configuration (Default + Custom deltas):', activeConfig);
      // Double check the classification and extraction sections
      if (activeConfig.classification) {
        logger.debug('Final classification data:', activeConfig.classification);
      }
      if (activeConfig.extraction) {
        logger.debug('Final extraction data:', activeConfig.extraction);
      }
      if (activeConfig.classes) {
        logger.debug('Final classes (JSON Schema) data:', activeConfig.classes);
      }
      setMergedConfig(activeConfig);
    } catch (err: unknown) {
      if (!isLatest()) {
        logger.debug('Discarding the failure of a superseded request for', fetchVersionName, err);
        return;
      }
      logger.error('Error fetching configuration', err);
      // Extract meaningful error message from various error shapes (see `reasonOf`).
      setError({ kind: 'load', reason: reasonOf(err) });
    } finally {
      if (isLatest()) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  };

  const updateConfiguration = async (
    targetVersionName: string,
    newCustomConfig: unknown,
    description: string | null = null,
    report: SaveReport = {},
  ): Promise<boolean> => {
    setError(null);
    try {
      logger.debug('Updating config - versionName:', targetVersionName, 'description:', description, 'config:', newCustomConfig);

      // Make sure we have a valid object to update with
      const configToUpdate =
        !newCustomConfig || (typeof newCustomConfig === 'object' && Object.keys(newCustomConfig as Record<string, unknown>).length === 0)
          ? {} // Use empty object fallback
          : newCustomConfig;

      if (configToUpdate !== newCustomConfig) {
        logger.warn('Attempting to update with empty configuration, using {} as fallback');
      }

      // Ensure we're sending a JSON string
      const configString = typeof configToUpdate === 'string' ? configToUpdate : JSON.stringify(configToUpdate);

      logger.debug('Sending customConfig string for version', targetVersionName, ':', configString);

      const result = await client.graphql({
        query: updateConfigurationOp,
        variables: {
          versionName: targetVersionName,
          customConfig: configString,
          description,
        },
      });

      const response = result.data.updateConfiguration;

      if (response?.success && response.warnings?.length) {
        appContext?.setSuccessMessage(intl.formatMessage(messages.saved, { warnings: response.warnings.join(' ') }));
        report.onWarnings?.(response.warnings);
      }

      if (!response?.success) {
        throw new ReasonedError(response?.error?.message || { message: messages.updateFailedNoReason });
      }

      // Refetch silently to ensure backend and frontend are in sync
      // Silent mode prevents loading state changes that cause re-renders
      // The component will handle rehydration without full re-render
      await fetchConfiguration(targetVersionName, true);

      return true;
    } catch (err: unknown) {
      logger.error('Error updating configuration for version', targetVersionName, ':', err);
      // A refusal (for example, a non-Admin changing review queue settings) is a
      // flash message; the editor stays so the user can undo the change.
      if (isAuthorizationError(err) && appContext) {
        const message = describeApiError(err, messages.saveAction, intl);
        appContext.setErrorMessage(message);
        report.onError?.(message);
        return false;
      }
      const reason = reasonOf(err);
      // A caller that shows the reason itself keeps its editor: `error` is the page's
      // load error, which replaces the whole configuration page, so a refused save
      // (a hook-only profile naming a Bedrock model, a routing rule) set there took the
      // editor away and the reason with it.
      if (report.onError) {
        // A one-off callback: the caller keeps the text, worded in the language of the moment.
        report.onError(sayReason(intl, reason));
      } else {
        setError({ kind: 'update', versionName: targetVersionName, reason });
      }
      return false;
    }
  };

  // Reset a specific configuration path back to its default value (LOCAL ONLY)
  // This updates local form state only - user must click Save to persist.
  // This makes "Restore to default" consistent with all other field edits.
  const resetToDefault = (path: string): { path: string; defaultValue: unknown } | false => {
    if (!path || !defaultConfig) return false;

    try {
      logger.debug(`Restoring path to default value (local): ${path}`);

      // Get the default value for this path
      const defaultValue = getValueAtPath(defaultConfig, path);
      logger.debug(`Default value at ${path}:`, defaultValue);

      if (defaultValue === undefined) {
        logger.warn(`No default value found for path: ${path}`);
        return false;
      }

      // Return the default value - the caller (ConfigBuilder) will call updateValue()
      // to set it in formValues, which triggers hasUnsavedChanges detection
      return { path, defaultValue };
    } catch (err: unknown) {
      logger.error('Error getting default value for path', err);
      return false;
    }
  };

  // REMOVED: Old 287-line complex reset logic
  // Now uses simple diff-based approach above

  // Check if a value is customized or default
  const isCustomized = (path: string): boolean => {
    if (!customConfig || !path) {
      return false;
    }

    try {
      // Split the path into segments, handling array indices properly
      const pathSegments = path.split(/[.[\]]+/).filter(Boolean);

      // Helper function to get value at path segments for comparison
      const getValueAtPathSegments = (obj: Record<string, unknown> | null, segments: string[]): unknown => {
        return segments.reduce((acc: unknown, segment) => {
          if (acc === null || acc === undefined || !Object.hasOwn(acc as object, segment)) {
            return undefined;
          }
          return (acc as Record<string, unknown>)[segment];
        }, obj as unknown);
      };

      // Get values from both version and default configs
      const customValue = getValueAtPathSegments(customConfig, pathSegments);
      const defaultValue = getValueAtPathSegments(defaultConfig, pathSegments);

      // First check if the version value exists
      const customValueExists = customValue !== undefined;

      // Special case for empty objects - they should count as not customized
      if (
        customValueExists &&
        typeof customValue === 'object' &&
        customValue !== null &&
        !Array.isArray(customValue) &&
        Object.keys(customValue as Record<string, unknown>).length === 0
      ) {
        return false;
      }

      // Special case for arrays
      if (customValueExists && Array.isArray(customValue)) {
        // Compare arrays for deep equality
        if (Array.isArray(defaultValue)) {
          // Different lengths means customized (including empty vs non-empty)
          if (customValue.length !== defaultValue.length) return true;

          // Deep compare each element
          for (let i = 0; i < customValue.length; i += 1) {
            if (JSON.stringify(customValue[i]) !== JSON.stringify(defaultValue[i])) {
              return true;
            }
          }
          return false; // Arrays are identical
        }
        return true; // Version is array, default isn't or is undefined
      }

      // Deep compare objects
      if (
        customValueExists &&
        typeof customValue === 'object' &&
        customValue !== null &&
        typeof defaultValue === 'object' &&
        defaultValue !== null
      ) {
        return JSON.stringify(customValue) !== JSON.stringify(defaultValue);
      }

      // Check for numeric equivalence (handles 5 vs 5.0, "5" vs 5, etc.)
      // This prevents false positives when Pydantic converts int to float
      if (customValueExists && isNumericValue(customValue) && isNumericValue(defaultValue)) {
        return !areNumericValuesEqual(customValue, defaultValue);
      }

      // Simple value comparison for non-numeric values
      return customValueExists && customValue !== defaultValue;
    } catch (err: unknown) {
      logger.error(`Error in isCustomized for path: ${path}`, err);
      return false;
    }
  };

  useEffect(() => {
    if (versionName === null) return;
    fetchConfiguration(versionName);
  }, [versionName]); // Re-fetch when version changes

  return {
    schema,
    defaultConfig,
    customConfig,
    mergedConfig,
    policyRuleFindings,
    loading,
    refreshing,
    error,
    fetchConfiguration,
    updateConfiguration,
    resetToDefault,
    isCustomized,
  };
};

export default useConfiguration;
