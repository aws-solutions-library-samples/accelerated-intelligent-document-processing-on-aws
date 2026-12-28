// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Alert, Box, Spinner } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import type { FeatureContext, FeatureHostContext, FeatureRegistration } from '../../types/feature-platform';
import { useFeatureToolsActions } from '../../contexts/feature-tools';
import { getFeatureRegistration, loadFeatureBundle } from './feature-bundle';
import { UiError } from '../../hooks/utils/graphql-error';

const logger = new ConsoleLogger('FeatureLoader');

const messages = defineMessages<{ loadError: NoMessageValues; loading: NoMessageValues }>({
  loadError: {
    id: 'featurePage.loader.loadError',
    defaultMessage: 'Feature failed to load',
    description:
      "Header of the error shown on an installed extension's page when its user interface could not be loaded. The error message follows.",
  },
  loading: {
    id: 'featurePage.loader.loading',
    defaultMessage: 'Loading feature…',
    description: "Text under the spinner while an installed extension's user interface loads on its page.",
  },
});

interface FeatureLoaderProps {
  featureId: string;
  /** Path on the origin where the bundle lives, e.g. `features/docs-by-status/v1.0.0/`. */
  uiBundlePath: string;
  /** Expected version — used only to warn if mismatch; loading still proceeds. */
  expectedVersion: string;
  /**
   * Context object passed to the feature's Component. The loader adds
   * `setToolsContent` and `openTools` to it.
   */
  context: FeatureHostContext;
}

/**
 * Loads (and memoises) a feature's UMD bundle and renders its Component.
 *
 * The bundle contract:
 *   - Exposes `window.IdpFeatures.register(featureId, { Component, version, displayName })`
 *   - `React`, `ReactDOM`, `@cloudscape-design/components`, `aws-amplify` are externals
 *     (Vite `build.rollupOptions.external` — see the feature-template's vite.config.ts)
 */
const FeatureLoader: React.FC<FeatureLoaderProps> = ({ featureId, uiBundlePath, expectedVersion, context }) => {
  const [registration, setRegistration] = useState<FeatureRegistration | null>(() => getFeatureRegistration(featureId) || null);
  const [error, setError] = useState<Error | null>(null);
  const intl = useIntl();
  const cancelledRef = useRef(false);
  const toolsActions = useFeatureToolsActions();
  // Whether this loader's feature still owns the tools panel. A call that arrives
  // after the feature's page unmounted (a late promise, a timer) is ignored rather
  // than leaving content behind on the next page. FeaturePage keys the loader by
  // featureId, so a different feature always gets a fresh loader and a fresh flag.
  //
  // A layout effect, not a passive one: layout effects run before every passive
  // effect in the same commit, children's included, so the flag is already true
  // when the feature's own mount effect calls setToolsContent.
  const toolsOwnedRef = useRef(true);
  useLayoutEffect(() => {
    toolsOwnedRef.current = true;
    return () => {
      toolsOwnedRef.current = false;
      toolsActions?.setContent(null);
    };
  }, [toolsActions]);

  const setToolsContent = useCallback(
    (content: React.ReactNode | null) => {
      if (!toolsOwnedRef.current) return;
      toolsActions?.setContent(content ?? null);
    },
    [toolsActions],
  );
  const openTools = useCallback(() => {
    if (!toolsOwnedRef.current) return;
    toolsActions?.setToolsOpen(true);
  }, [toolsActions]);

  useEffect(() => {
    cancelledRef.current = false;
    if (registration) return () => undefined;

    loadFeatureBundle(featureId, uiBundlePath)
      .then((reg) => {
        if (cancelledRef.current) return;
        if (reg.version !== expectedVersion) {
          logger.warn(`Feature ${featureId} bundle version ${reg.version} does not match registered ${expectedVersion}`);
        }
        setRegistration(reg);
      })
      .catch((e) => {
        if (cancelledRef.current) return;
        logger.error(`Feature ${featureId} load failed:`, e);
        setError(e instanceof Error ? e : new Error(String(e)));
      });

    return () => {
      cancelledRef.current = true;
    };
    // registration is captured on mount; only re-run if featureId/bundle change.
  }, [featureId, uiBundlePath]);

  const FeatureComponent = useMemo(() => registration?.Component, [registration]);

  if (error) {
    return (
      <Alert type="error" header={<FormattedMessage {...messages.loadError} />}>
        {error instanceof UiError ? error.wordedWith(intl) : error.message}
      </Alert>
    );
  }
  if (!FeatureComponent) {
    return (
      <Box textAlign="center" padding="xxl">
        <Spinner size="large" />
        <Box padding="s" color="text-body-secondary">
          <FormattedMessage {...messages.loading} />
        </Box>
      </Box>
    );
  }
  const fullContext: FeatureContext = { ...context, setToolsContent, openTools };
  return <FeatureComponent {...fullContext} />;
};

export default FeatureLoader;
