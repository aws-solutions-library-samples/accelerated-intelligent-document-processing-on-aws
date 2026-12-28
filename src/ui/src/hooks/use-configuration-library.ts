// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useContext, useState } from 'react';
import { createIntl, defineMessages, IntlContext, type IntlShape, type NoMessageValues } from 'react-intl';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import {
  listConfigurationLibrary as listConfigurationLibraryOp,
  getConfigurationLibraryFile as getConfigurationLibraryFileOp,
} from '../graphql/generated';

interface ConfigLibraryItem {
  name: string;
  hasReadme: boolean;
  path: string;
  configFileType?: string;
}

interface UseConfigurationLibraryReturn {
  loading: boolean;
  error: string | null;
  listConfigurations: (pattern: string) => Promise<ConfigLibraryItem[]>;
  getFile: (pattern: string, configName: string, fileName: string) => Promise<{ content: string; contentType: string } | null>;
}

const client = generateClient();
const logger = new ConsoleLogger('useConfigurationLibrary');

const messages = defineMessages<{ listFailed: NoMessageValues; getFileFailed: NoMessageValues }>({
  listFailed: {
    id: 'configuration.library.listFailed',
    defaultMessage: 'Failed to list configurations',
    description:
      'Error when the list of sample configurations in the configuration library could not be loaded and the server gave no reason.',
  },
  getFileFailed: {
    id: 'configuration.library.getFileFailed',
    defaultMessage: 'Failed to get file',
    description:
      'Error when a file of a sample configuration in the configuration library could not be loaded and the server gave no reason.',
  },
});

/** Without an `IntlProvider` (a bare hook test) the text is the English. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

const useConfigurationLibrary = (): UseConfigurationLibraryReturn => {
  const intl: IntlShape = (useContext(IntlContext) as IntlShape | null) ?? englishIntl;
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const listConfigurations = async (pattern: string): Promise<ConfigLibraryItem[]> => {
    setLoading(true);
    setError(null);

    try {
      logger.debug('Listing configurations for pattern:', pattern);
      const result = await client.graphql({
        query: listConfigurationLibraryOp,
        variables: { pattern },
      });

      const response = result.data.listConfigurationLibrary;

      if (!response?.success) {
        throw new Error(response?.error || intl.formatMessage(messages.listFailed));
      }

      logger.debug('Configurations listed successfully:', response.items);
      return (response.items?.filter((item): item is NonNullable<typeof item> => item !== null) ?? []).map((item) => ({
        ...item,
        configFileType: item.configFileType ?? undefined,
      }));
    } catch (err: unknown) {
      logger.error('Error listing configurations:', err);
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      return [];
    } finally {
      setLoading(false);
    }
  };

  const getFile = async (
    pattern: string,
    configName: string,
    fileName: string,
  ): Promise<{ content: string; contentType: string } | null> => {
    setLoading(true);
    setError(null);

    try {
      logger.debug('Getting file:', { pattern, configName, fileName });
      const result = await client.graphql({
        query: getConfigurationLibraryFileOp,
        variables: { pattern, configName, fileName },
      });

      const response = result.data.getConfigurationLibraryFile;

      if (!response?.success) {
        throw new Error(response?.error || intl.formatMessage(messages.getFileFailed));
      }

      logger.debug('File retrieved successfully');
      return {
        content: response.content,
        contentType: response.contentType,
      };
    } catch (err: unknown) {
      logger.error('Error getting file:', err);
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      return null;
    } finally {
      setLoading(false);
    }
  };

  return {
    loading,
    error,
    listConfigurations,
    getFile,
  };
};

export default useConfigurationLibrary;
