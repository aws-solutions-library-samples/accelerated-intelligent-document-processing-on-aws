// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { FormattedMessage, defineMessages, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  header: NoMessageValues;
  learnMore: NoMessageValues;
  linkDiscovery: NoMessageValues;
  linkClassification: NoMessageValues;
  linkExtraction: NoMessageValues;
  intro: NoMessageValues;
  featuresHeading: NoMessageValues;
  featureUpload: NoMessageValues;
  featureDetect: NoMessageValues;
  featureGenerate: NoMessageValues;
  featureReview: NoMessageValues;
  featureTrack: NoMessageValues;
}>({
  header: {
    id: 'discovery.toolsPanel.header',
    defaultMessage: 'Discovery',
    description: 'Heading of the help panel (right-hand side panel) of the Discovery page.',
  },
  learnMore: {
    id: 'discovery.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading of the list of documentation links at the foot of the Discovery help panel. An external-link icon follows it.',
  },
  linkDiscovery: {
    id: 'discovery.toolsPanel.linkDiscovery',
    defaultMessage: 'Discovery',
    description: 'Text of a documentation link in the Discovery help panel: the documentation page of the Discovery feature.',
  },
  linkClassification: {
    id: 'discovery.toolsPanel.linkClassification',
    defaultMessage: 'Classification',
    description: 'Text of a documentation link in the Discovery help panel: the documentation page about document classification.',
  },
  linkExtraction: {
    id: 'discovery.toolsPanel.linkExtraction',
    defaultMessage: 'Extraction',
    description: 'Text of a documentation link in the Discovery help panel: the documentation page about data extraction.',
  },
  intro: {
    id: 'discovery.toolsPanel.intro',
    defaultMessage:
      'Run document discovery jobs to analyze document structure and content before configuring processing pipelines. Discovery helps you understand your documents and auto-generate initial configurations.',
    description: 'Introduction paragraph of the help panel of the Discovery page.',
  },
  featuresHeading: {
    id: 'discovery.toolsPanel.featuresHeading',
    defaultMessage: 'Features',
    description: 'Heading above the list of Discovery features in the help panel of the Discovery page.',
  },
  featureUpload: {
    id: 'discovery.toolsPanel.featureUpload',
    defaultMessage: 'Upload sample documents and run discovery analysis',
    description: 'Item of the list of Discovery features in the help panel of the Discovery page.',
  },
  featureDetect: {
    id: 'discovery.toolsPanel.featureDetect',
    defaultMessage: 'Automatically detect document types, layouts, and key fields',
    description: 'Item of the list of Discovery features in the help panel of the Discovery page.',
  },
  featureGenerate: {
    id: 'discovery.toolsPanel.featureGenerate',
    defaultMessage: 'Generate initial classification and extraction configurations',
    description: 'Item of the list of Discovery features in the help panel of the Discovery page.',
  },
  featureReview: {
    id: 'discovery.toolsPanel.featureReview',
    defaultMessage: 'Review discovery results to refine processing settings',
    description: 'Item of the list of Discovery features in the help panel of the Discovery page.',
  },
  featureTrack: {
    id: 'discovery.toolsPanel.featureTrack',
    defaultMessage: 'Track discovery job history and compare results across runs',
    description: 'Item of the list of Discovery features in the help panel of the Discovery page.',
  },
});

const ToolsPanel = (): React.JSX.Element => (
  <HelpPanel
    header={
      <h2>
        <FormattedMessage {...messages.header} />
      </h2>
    }
    footer={
      <div>
        <h3>
          <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
        </h3>
        <ul>
          <li>
            <a href={`${DOCS_BASE_URL}/discovery/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkDiscovery} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/classification/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkClassification} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/extraction/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkExtraction} />
            </a>
          </li>
        </ul>
      </div>
    }
  >
    <div>
      <p>
        <FormattedMessage {...messages.intro} />
      </p>
      <h3>
        <FormattedMessage {...messages.featuresHeading} />
      </h3>
      <ul>
        <li>
          <FormattedMessage {...messages.featureUpload} />
        </li>
        <li>
          <FormattedMessage {...messages.featureDetect} />
        </li>
        <li>
          <FormattedMessage {...messages.featureGenerate} />
        </li>
        <li>
          <FormattedMessage {...messages.featureReview} />
        </li>
        <li>
          <FormattedMessage {...messages.featureTrack} />
        </li>
      </ul>
    </div>
  </HelpPanel>
);

export default ToolsPanel;
