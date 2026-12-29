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

import type { FeatureContext } from './types';
import { createApiClient } from './api';
import ClaimsDashboardView from './ClaimsDashboardView';
import RulesDiscoveryView from './RulesDiscoveryView';
import { canUseRulesDiscovery, groupsFromIdToken } from './discoveryAccess';
import { createText, defineMessages, type NoMessageValues } from './i18n.generated';

const messages = defineMessages<{
  title: NoMessageValues;
  description: { readonly version: string | number };
  readOnlyHeader: NoMessageValues;
  readOnlyBody: NoMessageValues;
  tabClaims: NoMessageValues;
  tabDiscovery: NoMessageValues;
}>({
  title: {
    id: 'extensions.sampleHealthInsuranceReview.page.title',
    defaultMessage: 'Sample: Health Insurance Review',
    description: 'Title of the page of the sample health insurance review extension.',
  },
  description: {
    id: 'extensions.sampleHealthInsuranceReview.page.description',
    defaultMessage: 'Sample use-case add-on · v{version} — health insurance claims review on the IDP rule-validation pipeline',
    description: "Line under the title of the sample health insurance review extension's page. {version} is the installed version of the extension, such as 0.2.15. A use-case add-on is an extension. IDP is the name of the product (Intelligent Document Processing): keep IDP. The rule-validation pipeline is the part of the product that checks documents against rules.",
  },
  readOnlyHeader: {
    id: 'extensions.sampleHealthInsuranceReview.page.readOnlyHeader',
    defaultMessage: 'Read-only',
    description: "Heading of a notice at the top of the sample health insurance review extension's page, shown when the extension's subscription is not active.",
  },
  readOnlyBody: {
    id: 'extensions.sampleHealthInsuranceReview.page.readOnlyBody',
    defaultMessage: "This feature's subscription is not active. Views are shown but data is not loaded.",
    description: "Text of the notice headed Read-only, at the top of the sample health insurance review extension's page. A feature is an extension. The views are the tabs of the page.",
  },
  tabClaims: {
    id: 'extensions.sampleHealthInsuranceReview.tabs.claims',
    defaultMessage: 'Claims Dashboard',
    description: "Label of the first tab of the sample health insurance review extension's page: a table of the health insurance claims that were processed.",
  },
  tabDiscovery: {
    id: 'extensions.sampleHealthInsuranceReview.tabs.discovery',
    defaultMessage: 'Rules Discovery',
    description: "Label of the second tab of the sample health insurance review extension's page, shown to administrators and authors only: it extracts validation rules from a policy document. Rules Discovery is a feature of the web UI: use the name the web UI uses for it.",
  },
});

/**
 * Sample: Health Insurance Review. Two tabs:
 *   1. Claims Dashboard — lists processed claims with deterministic status
 *      and per-rule results (its own HTTP API over the ClaimsStatus table).
 *   2. Rules Discovery — drives the host's Rules Discovery flow to extract
 *      validation rules from a payer policy document (host operations, called
 *      through the host REST client). Shown only to the roles the host admits
 *      to them (discoveryAccess.ts).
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
  const [discoveryBucket, setDiscoveryBucket] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState('claims');
  // Unknown until the ID token is read, and the tab stays hidden until then.
  const [discoveryAllowed, setDiscoveryAllowed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getAuthToken()
      .then((token) => {
        if (!cancelled) setDiscoveryAllowed(canUseRulesDiscovery(groupsFromIdToken(token)));
      })
      .catch(() => {
        if (!cancelled) setDiscoveryAllowed(false);
      });
    return () => {
      cancelled = true;
    };
  }, [getAuthToken]);

  // Config version the bundled preset was installed as.
  // One Configuration Profile per feature — an upgrade cuts a revision of it
  // rather than creating `<featureId>-v<version>` afresh (issue 697).
  const configVersion = 'sample-health-insurance-review';

  useEffect(() => {
    if (!uiAccessAllowed || !discoveryAllowed) return;
    api
      .getConfig()
      .then((c) => setDiscoveryBucket(c.discoveryBucket))
      .catch(() => setDiscoveryBucket(null));
  }, [api, uiAccessAllowed, discoveryAllowed]);

  return (
    <Container
      header={
        <Header
          variant="h1"
          description={text.t(messages.description, { version: installedVersion })}
        >
          {text.t(messages.title)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {!uiAccessAllowed && (
          <Alert type="info" header={text.t(messages.readOnlyHeader)}>
            {text.t(messages.readOnlyBody)}
          </Alert>
        )}
        <Tabs
          activeTabId={discoveryAllowed ? activeTab : 'claims'}
          onChange={({ detail }) => setActiveTab(detail.activeTabId)}
          tabs={[
            {
              id: 'claims',
              label: text.t(messages.tabClaims),
              content: (
                <ClaimsDashboardView
                  api={api}
                  enabled={uiAccessAllowed}
                  text={text}
                />
              ),
            },
            ...(discoveryAllowed
              ? [
                  {
                    id: 'discovery',
                    label: text.t(messages.tabDiscovery),
                    content: (
                      <RulesDiscoveryView
                        discoveryBucket={discoveryBucket}
                        configVersion={configVersion}
                        enabled={uiAccessAllowed}
                        text={text}
                      />
                    ),
                  },
                ]
              : []),
          ]}
        />
      </SpaceBetween>
    </Container>
  );
};

export default App;
