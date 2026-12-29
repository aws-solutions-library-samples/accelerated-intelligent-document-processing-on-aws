// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useMemo } from 'react';
import { Box, Container, Header, SpaceBetween, Link } from '@cloudscape-design/components';

import { createText } from './i18n.generated';
import { messages } from './messages';
import type { FeatureContext } from './types';

declare const __FEATURE_VERSION__: string;

// Host Test Studio hash route. Test Sets is the default tab there, where the
// "Generate Test Set" action lives.
const TEST_STUDIO_HASH = '#/test-studio';

// Upstream SEED generator documentation.
const SEED_DOCS_URL = 'https://awslabs.github.io/synthetically_engineered_evaluation_data';

/**
 * Test Set Generator feature page.
 *
 * Generation is driven from the host's Test Studio (Test Sets → Generate
 * Synthetic Data), which offers dependent version/class dropdowns backed by the
 * host configuration. This page is just a landing card that points there — the
 * host modal is the single source of truth, so we don't duplicate the form (or
 * proxy host config listing) inside the sandboxed feature bundle.
 */
const App: React.FC<FeatureContext> = ({ installedVersion, locale }) => {
  const text = useMemo(() => createText(locale), [locale]);
  return (
    <Container
      header={
        <Header variant="h1" description={text.t(messages.description, { version: installedVersion || __FEATURE_VERSION__ })}>
          {text.t(messages.title)}
        </Header>
      }
    >
      <SpaceBetween size="m">
        <Box variant="p">{text.t(messages.intro)}</Box>
        <Box variant="p">
          {React.Children.toArray(
            text.rich(messages.howTo, {
              b: (chunks, key) => <strong key={key}>{chunks}</strong>,
            }),
          )}
        </Box>
        <Link href={TEST_STUDIO_HASH}>{text.t(messages.testStudioLink)}</Link>
        <Link href={SEED_DOCS_URL} external externalIconAriaLabel={text.t(messages.opensInNewTab)}>
          {text.t(messages.seedDocsLink)}
        </Link>
      </SpaceBetween>
    </Container>
  );
};

export default App;
