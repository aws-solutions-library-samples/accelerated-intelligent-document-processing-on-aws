// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Discovery Page — Tabbed container for single-doc and multi-doc discovery.
 */

import React, { useState } from 'react';
import { Tabs } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import DiscoveryPanel from './DiscoveryPanel';
import MultiDocDiscoveryPanel from './MultiDocDiscoveryPanel';
import useActiveProfileHookOnly from '../../hooks/use-active-profile-hook-only';
import HookOnlyFeatureAlert from '../common/HookOnlyFeatureAlert';

const messages = defineMessages<{ singleDocument: NoMessageValues; multipleDocuments: NoMessageValues; policyDiscovery: NoMessageValues }>({
  singleDocument: {
    id: 'discovery.page.singleDocumentTab',
    defaultMessage: 'Single Document',
    description: 'Label of the Discovery page tab for discovering document classes from one document.',
  },
  multipleDocuments: {
    id: 'discovery.page.multipleDocumentsTab',
    defaultMessage: 'Multiple Documents',
    description: 'Label of the Discovery page tab for discovering document classes from a collection of documents.',
  },
  policyDiscovery: {
    id: 'discovery.page.policyDiscoveryTab',
    defaultMessage: 'Policy Discovery',
    description: 'Label of the Discovery page tab for discovering policy rules from a policy document.',
  },
});

const DiscoveryPage = () => {
  const intl = useIntl();
  const [activeTab, setActiveTab] = useState('single-doc');
  // startMultiDocDiscovery is refused while the active profile is hook-only: it has no hook path.
  const hookOnly = useActiveProfileHookOnly();

  return (
    <Tabs
      activeTabId={activeTab}
      onChange={({ detail }) => setActiveTab(detail.activeTabId)}
      tabs={[
        {
          id: 'single-doc',
          label: intl.formatMessage(messages.singleDocument),
          content: <DiscoveryPanel discoveryType="classes" />,
        },
        {
          id: 'multi-doc',
          label: intl.formatMessage(messages.multipleDocuments),
          content: hookOnly ? <HookOnlyFeatureAlert feature="multi_document_discovery" /> : <MultiDocDiscoveryPanel />,
        },
        {
          id: 'rules',
          label: intl.formatMessage(messages.policyDiscovery),
          content: <DiscoveryPanel discoveryType="rules" />,
        },
      ]}
    />
  );
};

export default DiscoveryPage;
