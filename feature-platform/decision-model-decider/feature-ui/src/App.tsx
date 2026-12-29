// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useMemo } from 'react';
import { Box, Container, Header, KeyValuePairs, SpaceBetween } from '@cloudscape-design/components';

import { createText, defineMessages, type NoMessageValues, type TagFunction } from './i18n.generated';
import type { FeatureContext } from './types';

const messages = defineMessages<{
  title: NoMessageValues;
  description: { readonly version: string | number };
  intro: NoMessageValues;
  configurationProfile: NoMessageValues;
  hostStack: NoMessageValues;
  endpoint: NoMessageValues;
  endpointValue: NoMessageValues;
  profileNote: { readonly code: TagFunction; readonly profile: string | number };
  guideLink: { readonly link: TagFunction };
}>({
  title: {
    id: 'extensions.decisionModelDecider.page.title',
    defaultMessage: 'Decision Model: Strands Decider',
    description:
      "Title of the Strands Decider extension's page: the extension's name. Strands Decider is a product name: keep it as is. Write it as the extension catalog names the extension in the language.",
  },
  description: {
    id: 'extensions.decisionModelDecider.page.description',
    defaultMessage: 'v{version} — a decision model your pipeline calls',
    description:
      "Line under the title of the Strands Decider extension's page. {version} is the installed version of the extension, such as 0.1.9. The pipeline is the document processing pipeline.",
  },
  intro: {
    id: 'extensions.decisionModelDecider.page.intro',
    defaultMessage:
      'This extension built the Strands Decider into a Lambda function in this account, from pinned source and model commits. ' +
      'Section classification and extraction confidence can call it in place of an LLM: it returns a probability for every ' +
      'class instead of generated text.',
    description:
      "First paragraph of the Strands Decider extension's page. Strands Decider, Lambda and LLM stay as written. Pinned commits are fixed versions of the source code and of the model. Section classification and extraction confidence are steps of the document processing pipeline.",
  },
  configurationProfile: {
    id: 'extensions.decisionModelDecider.page.configurationProfile',
    defaultMessage: 'Configuration profile',
    description:
      "Label on the Strands Decider extension's page of the name of the configuration profile the extension installed.",
  },
  hostStack: {
    id: 'extensions.decisionModelDecider.page.hostStack',
    defaultMessage: 'Host stack',
    description:
      "Label on the Strands Decider extension's page of the name of the CloudFormation stack of the web UI the extension is installed on.",
  },
  endpoint: {
    id: 'extensions.decisionModelDecider.page.endpoint',
    defaultMessage: 'Endpoint',
    description: "Label on the Strands Decider extension's page of where the decision model is called.",
  },
  endpointValue: {
    id: 'extensions.decisionModelDecider.page.endpointValue',
    defaultMessage: 'The extension stack output DeciderEndpoint',
    description:
      "Value beside Endpoint on the Strands Decider extension's page: the endpoint is the output named DeciderEndpoint of the extension's CloudFormation stack. Keep DeciderEndpoint as is.",
  },
  profileNote: {
    id: 'extensions.decisionModelDecider.page.profileNote',
    defaultMessage:
      'The installed configuration profile, named <code>{profile}</code>, sets section classification to the decision model ' +
      'under the split-then-classify strategy, with this function as its endpoint. Installing it did not change the active ' +
      'configuration: review it on the Configuration page and activate it, or copy its section classification settings into ' +
      'the profile you use.',
    description:
      "Paragraph on the Strands Decider extension's page. {profile} is the name of the configuration profile, shown as code; keep the <code></code> tags around it. Split-then-classify is a section classification strategy of the configuration. Configuration page: name it as the web UI's navigation names the Configuration page.",
  },
  guideLink: {
    id: 'extensions.decisionModelDecider.page.guideLink',
    defaultMessage: '<link>Read the extension guide</link> for the model, its licence, cost, and the settings this stack takes.',
    description:
      "Last paragraph of the Strands Decider extension's page. The text inside <link></link> is a link to the extension's guide, which opens in a new tab; keep the tags. The settings are the parameters of the extension's stack.",
  },
});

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
