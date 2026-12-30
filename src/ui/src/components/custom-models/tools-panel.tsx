// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  title: NoMessageValues;
  intro: NoMessageValues;
  featuresTitle: NoMessageValues;
  feature1: NoMessageValues;
  feature2: NoMessageValues;
  feature3: NoMessageValues;
  feature4: NoMessageValues;
  feature5: NoMessageValues;
  learnMore: NoMessageValues;
  docsCustomModel: NoMessageValues;
  docsNova: NoMessageValues;
}>({
  title: {
    id: 'customModels.toolsPanel.title',
    defaultMessage: 'Custom Models',
    description: 'Heading of the help panel of the Custom Models page.',
  },
  intro: {
    id: 'customModels.toolsPanel.intro',
    defaultMessage: 'Fine-tune custom models to improve document processing accuracy for your specific document types.',
    description: 'First paragraph of the Custom Models help panel.',
  },
  featuresTitle: {
    id: 'customModels.toolsPanel.featuresTitle',
    defaultMessage: 'Features',
    description: 'Subheading of the feature list in the Custom Models help panel.',
  },
  feature1: {
    id: 'customModels.toolsPanel.feature1',
    defaultMessage: 'Launch fine-tuning jobs using your document processing results as training data',
    description: 'First item of the feature list.',
  },
  feature2: {
    id: 'customModels.toolsPanel.feature2',
    defaultMessage: 'Track training job progress, status, and metrics',
    description: 'Second item of the feature list.',
  },
  feature3: {
    id: 'customModels.toolsPanel.feature3',
    defaultMessage: 'Compare model performance before and after fine-tuning',
    description: 'Third item of the feature list.',
  },
  feature4: {
    id: 'customModels.toolsPanel.feature4',
    defaultMessage: 'Manage fine-tuned model deployments and versions',
    description: 'Fourth item of the feature list.',
  },
  feature5: {
    id: 'customModels.toolsPanel.feature5',
    defaultMessage: 'Supports Amazon Nova and other Bedrock model fine-tuning',
    description: 'Fifth item of the feature list. Amazon Nova and Bedrock are product names and stay.',
  },
  learnMore: {
    id: 'customModels.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Subheading of the links at the bottom of the help panel; an external-link icon follows it.',
  },
  docsCustomModel: {
    id: 'customModels.toolsPanel.docsCustomModel',
    defaultMessage: 'Custom Model Fine-Tuning',
    description: 'Link to the custom model fine-tuning documentation.',
  },
  docsNova: {
    id: 'customModels.toolsPanel.docsNova',
    defaultMessage: 'Nova Fine-Tuning',
    description: 'Link to the Amazon Nova fine-tuning documentation. Nova is a product name and stays.',
  },
});

const ToolsPanel = (): React.JSX.Element => {
  const { formatMessage } = useIntl();
  return (
    <HelpPanel
      header={<h2>{formatMessage(messages.title)}</h2>}
      footer={
        <div>
          <h3>
            {formatMessage(messages.learnMore)} <Icon name="external" />
          </h3>
          <ul>
            <li>
              <a href={`${DOCS_BASE_URL}/custom-model-finetuning/`} target="_blank" rel="noopener noreferrer">
                {formatMessage(messages.docsCustomModel)}
              </a>
            </li>
            <li>
              <a href={`${DOCS_BASE_URL}/nova-finetuning/`} target="_blank" rel="noopener noreferrer">
                {formatMessage(messages.docsNova)}
              </a>
            </li>
          </ul>
        </div>
      }
    >
      <div>
        <p>{formatMessage(messages.intro)}</p>
        <h3>{formatMessage(messages.featuresTitle)}</h3>
        <ul>
          <li>{formatMessage(messages.feature1)}</li>
          <li>{formatMessage(messages.feature2)}</li>
          <li>{formatMessage(messages.feature3)}</li>
          <li>{formatMessage(messages.feature4)}</li>
          <li>{formatMessage(messages.feature5)}</li>
        </ul>
      </div>
    </HelpPanel>
  );
};

export default ToolsPanel;
