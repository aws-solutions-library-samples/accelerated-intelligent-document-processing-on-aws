// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { Alert } from '@cloudscape-design/components';
import React from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import type { RunConfigProblem } from './runConfigExport';

// The results page fetches a run's configuration when its Config export is opened
// (#2701). When that fetch fails or finds none, the export does not open, and
// without this alert the button only stopped spinning.
const messages = defineMessages<{
  fetchFailedHeader: NoMessageValues;
  fetchFailedBody: NoMessageValues;
  noConfigHeader: NoMessageValues;
  noConfigBody: NoMessageValues;
}>({
  fetchFailedHeader: {
    id: 'testStudio.results.configExport.fetchFailed.header',
    defaultMessage: 'The configuration could not be loaded',
    description:
      'Header of an error on a test run results page, shown when the user chose to export the configuration the run captured and loading it failed.',
  },
  fetchFailedBody: {
    id: 'testStudio.results.configExport.fetchFailed.body',
    defaultMessage: 'The configuration this test run captured could not be loaded, so it cannot be exported. Try again in a moment.',
    description: 'Body of the error shown when loading a test run’s captured configuration for export failed.',
  },
  noConfigHeader: {
    id: 'testStudio.results.configExport.noConfig.header',
    defaultMessage: 'No configuration to export',
    description:
      'Header of a warning on a test run results page, shown when the user chose to export the configuration the run captured and the run has none.',
  },
  noConfigBody: {
    id: 'testStudio.results.configExport.noConfig.body',
    defaultMessage: 'This test run has no captured configuration, so there is nothing to export.',
    description: 'Body of the warning shown when a test run has no captured configuration to export.',
  },
});

interface RunConfigExportAlertProps {
  problem: RunConfigProblem | null;
  onDismiss: () => void;
}

/** Why the Config export did not open, or nothing when it did. */
const RunConfigExportAlert = ({ problem, onDismiss }: RunConfigExportAlertProps): React.JSX.Element | null => {
  const intl = useIntl();
  if (problem === 'fetchFailed') {
    return (
      <Alert type="error" dismissible onDismiss={onDismiss} header={intl.formatMessage(messages.fetchFailedHeader)}>
        {intl.formatMessage(messages.fetchFailedBody)}
      </Alert>
    );
  }
  if (problem === 'noConfig') {
    return (
      <Alert type="warning" dismissible onDismiss={onDismiss} header={intl.formatMessage(messages.noConfigHeader)}>
        {intl.formatMessage(messages.noConfigBody)}
      </Alert>
    );
  }
  return null;
};

export default RunConfigExportAlert;
