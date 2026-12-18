// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Discovery Page — Tabbed container for single-doc and multi-doc discovery.
 */

import React, { useState } from 'react';
import { Tabs } from '@cloudscape-design/components';
import DiscoveryPanel from './DiscoveryPanel';
import MultiDocDiscoveryPanel from './MultiDocDiscoveryPanel';
import useActiveProfileHookOnly from '../../hooks/use-active-profile-hook-only';
import HookOnlyFeatureAlert from '../common/HookOnlyFeatureAlert';

const DiscoveryPage = () => {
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
          label: 'Single Document',
          content: <DiscoveryPanel discoveryType="classes" />,
        },
        {
          id: 'multi-doc',
          label: 'Multiple Documents',
          content: hookOnly ? <HookOnlyFeatureAlert feature="multi_document_discovery" /> : <MultiDocDiscoveryPanel />,
        },
        {
          id: 'rules',
          label: 'Policy Discovery',
          content: <DiscoveryPanel discoveryType="rules" />,
        },
      ]}
    />
  );
};

export default DiscoveryPage;
