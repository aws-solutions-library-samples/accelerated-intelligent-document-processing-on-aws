// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// The page shown when ./runtime-config.json cannot be used. index.tsx imports this
// module only on that failure, in place of ./main, so it must not reach anything that
// reads getRuntimeConfig(): it renders with the locale provider alone (no Amplify
// configuration, no router), which is what lets its text go through react-intl and be
// translated like every other screen.
import React from 'react';
import { createRoot } from 'react-dom/client';
import { FormattedMessage, defineMessages, type NoMessageValues } from 'react-intl';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import SpaceBetween from '@cloudscape-design/components/space-between';
import '@cloudscape-design/global-styles/index.css';

import { LocaleProvider } from '../../i18n/LocaleProvider';
import { RUNTIME_CONFIG_FILE, RUNTIME_CONFIG_SCHEMA_VERSION, RuntimeConfigError, type RuntimeConfigProblem } from '../../runtime-config';

const messages = defineMessages<{
  title: NoMessageValues;
  unreachable: { readonly file: string };
  unreachableStatus: { readonly file: string; readonly status: number };
  notJson: { readonly file: string };
  notObject: { readonly file: string };
  schemaVersion: { readonly file: string; readonly found: string; readonly expected: number };
  missing: { readonly file: string; readonly field: string };
  wrongType: { readonly file: string; readonly field: string; readonly expected: string };
  remedy: NoMessageValues;
  reload: NoMessageValues;
}>({
  title: {
    id: 'runtimeConfig.error.title',
    defaultMessage: 'The web UI could not load its configuration',
    description:
      'Heading of the page shown instead of the web UI when the deployment configuration file the UI reads at start-up is missing or invalid.',
  },
  unreachable: {
    id: 'runtimeConfig.error.unreachable',
    defaultMessage: 'The configuration file {file} could not be fetched.',
    description:
      'Shown under the heading when the browser could not download the file (network error). {file} is the file name, runtime-config.json.',
  },
  unreachableStatus: {
    id: 'runtimeConfig.error.unreachableStatus',
    defaultMessage: 'The configuration file {file} could not be fetched (HTTP status {status}).',
    description:
      'Shown under the heading when the server answered the download of the file with an error. {file} is the file name, runtime-config.json; {status} is the HTTP status code, for example 403.',
  },
  notJson: {
    id: 'runtimeConfig.error.notJson',
    defaultMessage: 'The configuration file {file} is not valid JSON.',
    description: 'Shown under the heading when the file downloaded but cannot be parsed. {file} is the file name, runtime-config.json.',
  },
  notObject: {
    id: 'runtimeConfig.error.notObject',
    defaultMessage: 'The configuration file {file} does not contain a JSON object.',
    description: 'Shown under the heading when the file parses but is not an object (for example a list). {file} is the file name.',
  },
  schemaVersion: {
    id: 'runtimeConfig.error.schemaVersion',
    defaultMessage:
      'The configuration file {file} has schema version {found}, but this version of the web UI reads only schema version {expected}.',
    description:
      'Shown under the heading when the file was written for another version of the web UI. {file} is the file name; {found} is the version found in the file as written there (for example 2, or "undefined"); {expected} is the number this UI reads.',
  },
  missing: {
    id: 'runtimeConfig.error.missing',
    defaultMessage: 'The configuration file {file} has no value for {field}.',
    description:
      'Shown under the heading when a required setting is absent or empty. {file} is the file name; {field} is the setting name as written in the file, for example userPoolId (not translated).',
  },
  wrongType: {
    id: 'runtimeConfig.error.wrongType',
    defaultMessage:
      'The value of {field} in the configuration file {file} must be {expected, select, boolean {true or false} url {an absolute http or https URL} other {text}}.',
    description:
      'Shown under the heading when a setting has the wrong kind of value. {field} is the setting name as written in the file (not translated); {file} is the file name; {expected} selects what the value must be: a boolean, a URL, or text.',
  },
  remedy: {
    id: 'runtimeConfig.error.remedy',
    defaultMessage:
      'If the stack was deployed or updated in the last few minutes, reload the page. If the problem continues, ask your administrator to check the web UI deployment of the stack.',
    description: 'Advice under the reason on the configuration error page.',
  },
  reload: {
    id: 'runtimeConfig.error.reload',
    defaultMessage: 'Reload',
    description: 'Button on the configuration error page that reloads the browser page.',
  },
});

const Reason = ({ problem }: { problem: RuntimeConfigProblem }): React.JSX.Element => {
  const file = RUNTIME_CONFIG_FILE;
  switch (problem.kind) {
    case 'unreachable':
      return problem.status === undefined ? (
        <FormattedMessage {...messages.unreachable} values={{ file }} />
      ) : (
        <FormattedMessage {...messages.unreachableStatus} values={{ file, status: problem.status }} />
      );
    case 'notJson':
      return <FormattedMessage {...messages.notJson} values={{ file }} />;
    case 'notObject':
      return <FormattedMessage {...messages.notObject} values={{ file }} />;
    case 'schemaVersion':
      return (
        <FormattedMessage {...messages.schemaVersion} values={{ file, found: problem.found, expected: RUNTIME_CONFIG_SCHEMA_VERSION }} />
      );
    case 'missing':
      return <FormattedMessage {...messages.missing} values={{ file, field: problem.field }} />;
    case 'wrongType':
      return <FormattedMessage {...messages.wrongType} values={{ file, field: problem.field, expected: problem.expected }} />;
  }
};

export const RuntimeConfigErrorPage = ({ problem }: { problem: RuntimeConfigProblem }): React.JSX.Element => (
  <Box margin="xxl" padding="l">
    <Alert type="error" header={<FormattedMessage {...messages.title} />}>
      <SpaceBetween size="m">
        <Box variant="p">
          <Reason problem={problem} />
        </Box>
        <Box variant="p">
          <FormattedMessage {...messages.remedy} />
        </Box>
        <Button onClick={() => window.location.reload()}>
          <FormattedMessage {...messages.reload} />
        </Button>
      </SpaceBetween>
    </Alert>
  </Box>
);

/** The problem an arbitrary load failure stands for: a failure that is not ours reads as unreachable. */
export const problemOf = (error: unknown): RuntimeConfigProblem =>
  error instanceof RuntimeConfigError ? error.problem : { kind: 'unreachable' };

/** Renders the error page into `container`, replacing whatever it held. */
export const renderRuntimeConfigError = (container: HTMLElement, error: unknown): void => {
  createRoot(container).render(
    <React.StrictMode>
      <LocaleProvider>
        <RuntimeConfigErrorPage problem={problemOf(error)} />
      </LocaleProvider>
    </React.StrictMode>,
  );
};
