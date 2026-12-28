// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useContext, useMemo, useState } from 'react';
import { createIntl, defineMessages, IntlContext, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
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

/**
 * What the hook has to say about a failure: the server's own text, shown as it is, or one of the
 * messages above. Kept unformatted in state and worded where `error` is read, so the text follows a
 * language switch and a switch reads nothing again.
 */
type Failure = string | MessageDescriptor;

/** A failure this hook words itself, carried to the catch block unformatted. */
class LibraryFailure extends Error {
  constructor(readonly said: MessageDescriptor) {
    super(englishIntl.formatMessage(said));
  }
}

const failureOf = (err: unknown): Failure => {
  if (err instanceof LibraryFailure) return err.said;
  return err instanceof Error ? err.message : String(err);
};

const useConfigurationLibrary = (): UseConfigurationLibraryReturn => {
  const intl: IntlShape = (useContext(IntlContext) as IntlShape | null) ?? englishIntl;
  const [loading, setLoading] = useState(false);
  const [failure, setError] = useState<Failure | null>(null);
  const error = useMemo(() => (failure === null || typeof failure === 'string' ? failure : intl.formatMessage(failure)), [failure, intl]);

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
        if (response?.error) throw new Error(response.error);
        throw new LibraryFailure(messages.listFailed);
      }

      logger.debug('Configurations listed successfully:', response.items);
      return (response.items?.filter((item): item is NonNullable<typeof item> => item !== null) ?? []).map((item) => ({
        ...item,
        configFileType: item.configFileType ?? undefined,
      }));
    } catch (err: unknown) {
      logger.error('Error listing configurations:', err);
      setError(failureOf(err));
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
        if (response?.error) throw new Error(response.error);
        throw new LibraryFailure(messages.getFileFailed);
      }

      logger.debug('File retrieved successfully');
      return {
        content: response.content,
        contentType: response.contentType,
      };
    } catch (err: unknown) {
      logger.error('Error getting file:', err);
      setError(failureOf(err));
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
