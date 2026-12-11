// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Route, Routes, useParams } from 'react-router';
import { ConsoleLogger } from 'aws-amplify/utils';

import GenAIIDPLayout from '../components/genaiidp-layout';
import GenAIIDPTopNavigation from '../components/genai-idp-top-navigation';
import { FeaturePage } from '../components/feature-page';
import FeaturesToolsPanel from '../components/feature-page/FeaturesToolsPanel';
import useUserRole from '../hooks/use-user-role';
import useSettingsContext from '../contexts/settings';
import { FeatureToolsProvider, useFeatureToolsActions, useFeatureToolsState } from '../contexts/feature-tools';

const logger = new ConsoleLogger('FeaturesRoutes');

/**
 * Whether the page shows the stack's landing feature (`DefaultFeatureId`), which
 * the host renders full-bleed: no breadcrumb, a version notice only when an update
 * is available, and the subscription notices for Admins only. Every other feature
 * keeps the full chrome.
 */
const useIsLandingFeature = (featureId: string | undefined): boolean => {
  const { settings } = useSettingsContext();
  const defaultFeatureId = (settings?.DefaultFeatureId as string | undefined) || '';
  return !!featureId && featureId === defaultFeatureId;
};

/**
 * Wrapper that pulls the current user role and stack name from context
 * and passes them to the `<FeaturePage />` renderer.
 *
 * This keeps `FeaturePage` itself free of app-specific hook imports so it
 * can live in the prototype library / be unit-tested in isolation.
 */
const FeaturePageWrapper: React.FC = () => {
  const { featureId } = useParams<{ featureId?: string }>();
  const { groups } = useUserRole();
  const { settings } = useSettingsContext();
  const mainStackName = (settings?.StackName as string | undefined) ?? '';
  const landing = useIsLandingFeature(featureId);
  logger.debug('FeaturePageWrapper', { featureId, mainStackName, groups, landing });
  return <FeaturePage groups={groups} mainStackName={mainStackName} landing={landing} />;
};

/**
 * The Extensions page shell. The tools panel shows what the feature on the page
 * supplied through `FeatureContext.setToolsContent`, or the host's Extensions
 * panel when it supplied nothing, and its open state is shared with the feature
 * so `FeatureContext.openTools` can open it.
 *
 * Only this shell reads the tools state. The page arrives as `children`, an
 * element created by the parent, so a tools change re-renders the layout without
 * re-rendering the feature that caused it.
 */
const FeaturesLayoutShell = ({ children }: { children: React.ReactNode }): React.JSX.Element => {
  const { featureId } = useParams<{ featureId?: string }>();
  const landing = useIsLandingFeature(featureId);
  const state = useFeatureToolsState();
  const actions = useFeatureToolsActions();
  const tools = state?.content ?? <FeaturesToolsPanel />;
  return (
    <div>
      <GenAIIDPTopNavigation />
      <GenAIIDPLayout
        tools={tools}
        toolsOpen={state?.toolsOpen}
        setToolsOpen={actions?.setToolsOpen}
        hideBreadcrumbs={landing}
        hideWelcome={landing}
      >
        {children}
      </GenAIIDPLayout>
    </div>
  );
};

const FeaturesPage = (): React.JSX.Element => (
  <FeatureToolsProvider>
    <FeaturesLayoutShell>
      <FeaturePageWrapper />
    </FeaturesLayoutShell>
  </FeatureToolsProvider>
);

const FeaturesRoutes = (): React.JSX.Element => {
  logger.info('FeaturesRoutes');
  return (
    <Routes>
      <Route
        // The `/*` suffix routes every sub-path to the feature: FeaturePage
        // passes it as FeatureContext.subPath, so /features/claims-pack/claims/42
        // is a bookmarkable URL. A feature's UMD may also declare its own nested
        // <Routes>, which resolve relative to this route.
        path=":featureId/*"
        element={<FeaturesPage />}
      />
      <Route path="*" element={<FeaturesPage />} />
    </Routes>
  );
};

export default FeaturesRoutes;
