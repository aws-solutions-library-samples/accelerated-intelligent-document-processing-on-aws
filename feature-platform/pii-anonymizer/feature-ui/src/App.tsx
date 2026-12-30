// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Container,
  Header,
  SpaceBetween,
  Tabs,
} from '@cloudscape-design/components';

import { createApiClient } from './api';
import ConfigPairingView from './ConfigPairingView';
import { createText, defineMessages, type NoMessageValues, type TagFunction } from './i18n.generated';
import RedactionReportView from './RedactionReportView';
import type { FeatureContext } from './types';

const messages = defineMessages<{
  appName: NoMessageValues;
  appDescription: { readonly version: string | number };
  experimentalHeader: NoMessageValues;
  experimentalBody: { readonly b: TagFunction };
  readOnlyHeader: NoMessageValues;
  readOnlyBody: NoMessageValues;
  tabPairing: NoMessageValues;
  tabReport: NoMessageValues;
}>({
  appName: {
    id: 'extensions.piiAnonymizer.app.name',
    defaultMessage: 'PII Anonymization',
    description:
      "Title of the PII Anonymization extension's page, and the extension's name. Keep the name PII Anonymization as written in every language: the web UI's documentation names the extension in English.",
  },
  appDescription: {
    id: 'extensions.piiAnonymizer.app.description',
    defaultMessage: 'v{version} — redact PII from documents before the classification/extraction models see them',
    description:
      "Line under the title of the PII Anonymization extension's page. {version} is the installed version of the extension, such as 0.3.14. PII means personally identifiable information.",
  },
  experimentalHeader: {
    id: 'extensions.piiAnonymizer.app.experimentalHeader',
    defaultMessage: 'Experimental feature',
    description: "Heading of the warning box at the top of the PII Anonymization extension's page.",
  },
  experimentalBody: {
    id: 'extensions.piiAnonymizer.app.experimentalBody',
    defaultMessage:
      'PII Anonymization is <b>experimental and unproven</b>. Try it, but validate the redacted output yourself and do not rely on it as a sole PII control. ' +
      "We want your feedback — what works, what's missing, and the use cases you need — via GitHub issues at <b>github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws</b>.",
    description:
      "Text of the warning box at the top of the PII Anonymization extension's page. The two <b> tags make their text bold. Keep the name PII Anonymization and the GitHub address github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws as written; GitHub is a product name. PII means personally identifiable information.",
  },
  readOnlyHeader: {
    id: 'extensions.piiAnonymizer.app.readOnlyHeader',
    defaultMessage: 'Read-only',
    description: "Heading of the notice shown on the PII Anonymization extension's page when its subscription is not active.",
  },
  readOnlyBody: {
    id: 'extensions.piiAnonymizer.app.readOnlyBody',
    defaultMessage: "This feature's subscription is not active. Views are shown but data is not loaded.",
    description: "Text of the notice shown on the PII Anonymization extension's page when its subscription is not active. A feature is an extension.",
  },
  tabPairing: {
    id: 'extensions.piiAnonymizer.app.tabPairing',
    defaultMessage: 'Config Pairing',
    description:
      "Name of the first tab of the PII Anonymization extension's page. The tab holds a form that creates configuration profiles that redact PII; a pairing is a matched pair of profiles.",
  },
  tabReport: {
    id: 'extensions.piiAnonymizer.app.tabReport',
    defaultMessage: 'Redaction Report',
    description: "Name of the second tab of the PII Anonymization extension's page. The tab lists the documents whose PII was redacted.",
  },
});

/**
 * PII Anonymization. Two tabs:
 *   1. Config Pairing — clone an existing configuration profile into a redaction pair
 *      (initiating + companion) and optionally activate it. Uses host GraphQL.
 *   2. Redaction Report — metadata-only audit of redacted documents (feature API).
 */
const App: React.FC<FeatureContext> = ({
  featureApiEndpoint,
  getAuthToken,
  uiAccessAllowed,
  installedVersion,
  locale,
}) => {
  const text = useMemo(() => createText(locale), [locale]);
  const api = useMemo(
    () => createApiClient(featureApiEndpoint, getAuthToken),
    [featureApiEndpoint, getAuthToken],
  );
  const [activeTab, setActiveTab] = useState('pairing');
  const [hookArn, setHookArn] = useState<string | null>(null);
  const [region, setRegion] = useState<string | null>(null);
  const [tokenizerArn, setTokenizerArn] = useState<string | null>(null);

  useEffect(() => {
    if (!uiAccessAllowed) return;
    api
      .getConfig()
      .then((c) => {
        setHookArn(c.hookFunctionArn);
        setRegion(c.region ?? null);
        setTokenizerArn(c.tokenizerFunctionArn ?? null);
      })
      .catch(() => setHookArn(null));
  }, [api, uiAccessAllowed]);

  return (
    <Container
      header={
        <Header variant="h1" description={text.t(messages.appDescription, { version: installedVersion })}>
          {text.t(messages.appName)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Alert type="warning" header={text.t(messages.experimentalHeader)}>
          {React.Children.toArray(
            text.rich(messages.experimentalBody, { b: (chunks, key) => <b key={key}>{chunks}</b> }),
          )}
        </Alert>
        {!uiAccessAllowed && (
          <Alert type="info" header={text.t(messages.readOnlyHeader)}>
            {text.t(messages.readOnlyBody)}
          </Alert>
        )}
        <Tabs
          activeTabId={activeTab}
          onChange={({ detail }) => setActiveTab(detail.activeTabId)}
          tabs={[
            {
              id: 'pairing',
              label: text.t(messages.tabPairing),
              content: (
                <ConfigPairingView
                  text={text}
                  enabled={uiAccessAllowed}
                  hookFunctionArn={hookArn}
                  region={region}
                  tokenizerFunctionArn={tokenizerArn}
                />
              ),
            },
            {
              id: 'report',
              label: text.t(messages.tabReport),
              content: <RedactionReportView text={text} api={api} enabled={uiAccessAllowed} />,
            },
          ]}
        />
      </SpaceBetween>
    </Container>
  );
};

export default App;
