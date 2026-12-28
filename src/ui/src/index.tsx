// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// Entry point. Loads ./runtime-config.json before anything that reads a
// stack-specific value is evaluated: those modules are reached only through
// ./main, which is imported after the config resolves. When the file cannot be
// used, the error page is imported instead; it renders through the locale
// provider, so its text is translated like the rest of the UI.
import { ConsoleLogger } from 'aws-amplify/utils';
import { loadRuntimeConfig } from './runtime-config';

const logger = new ConsoleLogger('index');

const showLoadError = (error: unknown): void => {
  logger.error('The web UI could not load runtime-config.json', error);
  const root = document.getElementById('root');
  if (!root) return;
  import('./components/runtime-config-error/RuntimeConfigErrorPage')
    .then(({ renderRuntimeConfigError }) => renderRuntimeConfigError(root, error))
    .catch((pageError: unknown) => logger.error('The configuration error page did not load either', pageError));
};

loadRuntimeConfig().then(
  () => import('./main').catch((error: unknown) => logger.error('The web UI application chunk did not load', error)),
  showLoadError,
);
