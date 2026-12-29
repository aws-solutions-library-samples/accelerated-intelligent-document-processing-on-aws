// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useMemo } from 'react';
import { Box, Container, Header, KeyValuePairs, SpaceBetween } from '@cloudscape-design/components';

import { createText } from './i18n.generated';
import { messages } from './messages';
import type { FeatureContext } from './types';

const DOCS_URL =
  'https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/extensions/decision-model-decider.md';

/**
 * Decision Model: Strands Decider. The extension has no API of its own: it deploys a
 * Lambda function the pipeline calls, and a configuration profile that selects it.
 * This page says where both are and how to use them.
 */
const App: React.FC<FeatureContext> = ({ featureId, installedVersion, mainStackName, locale }) => {
  const text = useMemo(() => createText(locale), [locale]);
  return (
    <Container
      header={
        <Header variant="h1" description={text.t(messages.description, { version: installedVersion })}>
          {text.t(messages.title)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Box variant="p">{text.t(messages.intro)}</Box>
        <KeyValuePairs
          columns={2}
          items={[
            { label: text.t(messages.configurationProfile), value: featureId },
            { label: text.t(messages.hostStack), value: mainStackName },
            { label: text.t(messages.endpoint), value: text.t(messages.endpointValue) },
          ]}
        />
        <Box variant="p">
          {React.Children.toArray(
            text.rich(messages.profileNote, {
              profile: featureId,
              code: (chunks, key) => (
                <Box key={key} variant="code">
                  {chunks}
                </Box>
              ),
            }),
          )}
        </Box>
        <Box variant="p">
          {React.Children.toArray(
            text.rich(messages.guideLink, {
              link: (chunks, key) => (
                <a key={key} href={DOCS_URL} target="_blank" rel="noopener noreferrer">
                  {chunks}
                </a>
              ),
            }),
          )}
        </Box>
      </SpaceBetween>
    </Container>
  );
};

export default App;
