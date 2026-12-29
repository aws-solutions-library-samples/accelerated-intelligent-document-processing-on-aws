// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  title: NoMessageValues;
  intro: NoMessageValues;
  detailsTitle: NoMessageValues;
  detail1: NoMessageValues;
  detail2: NoMessageValues;
  detail3: NoMessageValues;
  detail4: NoMessageValues;
  learnMore: NoMessageValues;
  docsCustomModel: NoMessageValues;
}>({
  title: {
    id: 'customModels.jobToolsPanel.title',
    defaultMessage: 'Fine-Tuning Job Details',
    description: 'Heading of the help panel of the fine-tuning job page.',
  },
  intro: {
    id: 'customModels.jobToolsPanel.intro',
    defaultMessage: 'View detailed information about a specific fine-tuning job.',
    description: 'First paragraph of the help panel.',
  },
  detailsTitle: {
    id: 'customModels.jobToolsPanel.detailsTitle',
    defaultMessage: 'Details',
    description: 'Subheading of the list in the help panel.',
  },
  detail1: {
    id: 'customModels.jobToolsPanel.detail1',
    defaultMessage: 'View training job status, progress, and configuration',
    description: 'First item of the Details list.',
  },
  detail2: {
    id: 'customModels.jobToolsPanel.detail2',
    defaultMessage: 'Monitor training metrics such as loss and accuracy',
    description: 'Second item of the Details list.',
  },
  detail3: {
    id: 'customModels.jobToolsPanel.detail3',
    defaultMessage: 'Review training data details and hyperparameters used',
    description: 'Third item of the Details list.',
  },
  detail4: {
    id: 'customModels.jobToolsPanel.detail4',
    defaultMessage: 'Access the fine-tuned model output for deployment',
    description: 'Fourth item of the Details list.',
  },
  learnMore: {
    id: 'customModels.jobToolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Subheading of the links at the bottom of the help panel; an external-link icon follows it.',
  },
  docsCustomModel: {
    id: 'customModels.jobToolsPanel.docsCustomModel',
    defaultMessage: 'Custom Model Fine-Tuning',
    description: 'Link to the custom model fine-tuning documentation.',
  },
});

const JobToolsPanel = (): React.JSX.Element => {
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
          </ul>
        </div>
      }
    >
      <div>
        <p>{formatMessage(messages.intro)}</p>
        <h3>{formatMessage(messages.detailsTitle)}</h3>
        <ul>
          <li>{formatMessage(messages.detail1)}</li>
          <li>{formatMessage(messages.detail2)}</li>
          <li>{formatMessage(messages.detail3)}</li>
          <li>{formatMessage(messages.detail4)}</li>
        </ul>
      </div>
    </HelpPanel>
  );
};

export default JobToolsPanel;
