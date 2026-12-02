// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCallback, useState } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../api/client-shim';
import { deleteConfigAttributeMapping, listConfigAttributeMappings, putConfigAttributeMapping } from '../graphql/generated';

const logger = new ConsoleLogger('useConfigAttributeMappings');
const client = generateClient();

/** A scalar attribute value. Values are typed: "1" and 1 are different mappings. */
export type AttributeValue = string | number | boolean;

/**
 * One config attribute mapping (#1851): a document whose caller-supplied attribute
 * `attributeKey` holds `attributeValue` claims `configProfile`, as upload metadata
 * naming a profile would. A prefix mapping governing the document then weighs that
 * claim by its conflict mode.
 */
export interface ConfigAttributeMapping {
  attributeKey: string;
  attributeValue: AttributeValue;
  configProfile: string;
  enabled?: boolean | null;
  description?: string | null;
  createdAt?: string | null;
  createdBy?: string | null;
  updatedAt?: string | null;
  updatedBy?: string | null;
}

export interface PutAttributeMappingInput {
  attributeKey: string;
  attributeValue: AttributeValue;
  configProfile: string;
  enabled?: boolean;
  description?: string;
}

/** How a typed attribute value is entered: values are typed, so "1" and 1 differ. */
export type AttributeValueType = 'string' | 'number' | 'boolean';

/**
 * The text a user typed, as a value of the chosen type, or `null` when it does not
 * fit the type. Shared by the attribute mapping form and the document list's
 * attribute filter, so both read a value the same way.
 */
export const parseAttributeValue = (text: string, type: AttributeValueType): AttributeValue | null => {
  if (type === 'string') return text;
  if (type === 'boolean') {
    const lowered = text.trim().toLowerCase();
    if (lowered === 'true') return true;
    if (lowered === 'false') return false;
    return null;
  }
  const trimmed = text.trim();
  if (!trimmed) return null;
  const number = Number(trimmed);
  return Number.isFinite(number) ? number : null;
};

/** `AWSJSON` arrives as a JSON string, or already decoded. */
export const decodeAttributeValue = (raw: unknown): AttributeValue => {
  if (typeof raw === 'string') {
    try {
      const parsed: unknown = JSON.parse(raw);
      if (['string', 'number', 'boolean'].includes(typeof parsed)) return parsed as AttributeValue;
    } catch {
      return raw;
    }
    return raw;
  }
  return raw as AttributeValue;
};

/**
 * The attribute-mapping operations. Failures are kept as the server's own message
 * (which names what to change) or `null` when it gave none, so the section can
 * show a translated fallback.
 */
const useConfigAttributeMappings = () => {
  const [mappings, setMappings] = useState<ConfigAttributeMapping[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState<{ message: string | null } | null>(null);

  const loadMappings = useCallback(async () => {
    setLoading(true);
    setFailed(null);
    try {
      const result = await client.graphql({ query: listConfigAttributeMappings });
      const response = result.data.listConfigAttributeMappings;
      if (!response?.success) {
        setFailed({ message: response?.error?.message ?? null });
        setMappings([]);
        return;
      }
      setMappings(
        (response.mappings ?? []).filter(Boolean).map((m) => ({
          ...(m as ConfigAttributeMapping),
          attributeValue: decodeAttributeValue((m as { attributeValue: unknown }).attributeValue),
        })),
      );
    } catch (err) {
      logger.error('Error loading configuration attribute mappings', err);
      setFailed({ message: null });
      setMappings([]);
    } finally {
      setLoading(false);
    }
  }, []);

  const saveMapping = useCallback(async (input: PutAttributeMappingInput): Promise<boolean> => {
    setFailed(null);
    try {
      const result = await client.graphql({
        query: putConfigAttributeMapping,
        variables: {
          attributeKey: input.attributeKey,
          attributeValue: JSON.stringify(input.attributeValue),
          configProfile: input.configProfile,
          enabled: input.enabled ?? true,
          description: input.description || undefined,
        },
      });
      const response = result.data.putConfigAttributeMapping;
      if (!response?.success) {
        setFailed({ message: response?.error?.message ?? null });
        return false;
      }
      return true;
    } catch (err) {
      logger.error('Error saving a configuration attribute mapping', err);
      setFailed({ message: null });
      return false;
    }
  }, []);

  const removeMapping = useCallback(async (mapping: ConfigAttributeMapping): Promise<boolean> => {
    setFailed(null);
    try {
      const result = await client.graphql({
        query: deleteConfigAttributeMapping,
        variables: { attributeKey: mapping.attributeKey, attributeValue: JSON.stringify(mapping.attributeValue) },
      });
      const response = result.data.deleteConfigAttributeMapping;
      if (!response?.success) {
        setFailed({ message: response?.error?.message ?? null });
        return false;
      }
      return true;
    } catch (err) {
      logger.error('Error deleting a configuration attribute mapping', err);
      setFailed({ message: null });
      return false;
    }
  }, []);

  return { mappings, loading, failed, setFailed, loadMappings, saveMapping, removeMapping };
};

export default useConfigAttributeMappings;
