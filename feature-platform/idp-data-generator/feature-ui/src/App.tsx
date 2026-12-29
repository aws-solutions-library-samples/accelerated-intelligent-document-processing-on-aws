// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useMemo } from 'react';
import { Box, Container, Header, SpaceBetween, Link } from '@cloudscape-design/components';

import { createText, defineMessages, type NoMessageValues, type TagFunction } from './i18n.generated';
import type { FeatureContext } from './types';

const messages = defineMessages<{
  title: NoMessageValues;
  description: { readonly version: string | number };
  intro: NoMessageValues;
  howTo: { readonly b: TagFunction };
  testStudioLink: NoMessageValues;
  seedDocsLink: NoMessageValues;
  opensInNewTab: NoMessageValues;
}>({
  title: {
    id: 'extensions.idpDataGenerator.page.title',
    defaultMessage: 'Test Set Generator',
    description:
      "Title of the Test Set Generator extension's page: the extension's name, as the extension catalog names it in the language.",
  },
  description: {
    id: 'extensions.idpDataGenerator.page.description',
    defaultMessage: 'Generate labeled synthetic test sets · v{version}',
    description:
      "Line under the title of the Test Set Generator extension's page. {version} is the installed version of the extension, such as 0.1.21. Labeled means each document comes with its expected values.",
  },
  intro: {
    id: 'extensions.idpDataGenerator.page.intro',
    defaultMessage:
      'This extension adds synthetic test-set generation to the accelerator. Generate labeled documents (PDF + ground-truth JSON) ' +
      'from a plain-language description or an existing configuration version.',
    description:
      "First paragraph of the Test Set Generator extension's page. The accelerator is the solution. Ground-truth JSON is the file of each document's expected values. A configuration version here is a configuration profile. PDF and JSON stay as written.",
  },
  howTo: {
    id: 'extensions.idpDataGenerator.page.howTo',
    defaultMessage:
      'Start a generation from <b>Test Studio → Test Sets → Generate Test Set</b>. The resulting test set appears in the ' +
      'Test Sets list when the background job completes.',
    description:
      "Paragraph of the Test Set Generator extension's page that says where in the web UI a generation starts. Test Studio and Test Sets are screens of the web UI: write them as its navigation names them in the language. Generate Test Set is the action that generates a test set. Keep the <b></b> tags and the arrows.",
  },
  testStudioLink: {
    id: 'extensions.idpDataGenerator.page.testStudioLink',
    defaultMessage: 'Go to Test Studio → Test Sets',
    description:
      "Link on the Test Set Generator extension's page that opens the Test Sets list of Test Studio. Write Test Studio and Test Sets as the web UI's navigation names them in the language.",
  },
  seedDocsLink: {
    id: 'extensions.idpDataGenerator.page.seedDocsLink',
    defaultMessage: 'SEED generator documentation',
    description:
      "Link on the Test Set Generator extension's page to the documentation of the SEED generator, which opens in a new tab. SEED is a product name: keep it as is.",
  },
  opensInNewTab: {
    id: 'extensions.idpDataGenerator.page.opensInNewTab',
    defaultMessage: 'Opens in a new tab',
    description:
      "Read by screen readers for the icon beside the SEED documentation link on the Test Set Generator extension's page.",
  },
});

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
