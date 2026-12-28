// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type MessageTag, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

type StrongTag = { readonly strong: MessageTag };

/** Renders a `<strong>...</strong>` element value: the name of a Test Studio tab at the start of its line. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

const messages = defineMessages<{
  title: NoMessageValues;
  learnMore: NoMessageValues;
  linkTestStudio: NoMessageValues;
  linkEvaluation: NoMessageValues;
  linkEnhancedReporting: NoMessageValues;
  intro: NoMessageValues;
  featuresHeading: NoMessageValues;
  featureTestSets: StrongTag;
  featureExecutions: StrongTag;
  featureResults: StrongTag;
  featureComparison: StrongTag;
}>({
  title: {
    id: 'testStudio.toolsPanel.title',
    defaultMessage: 'Test Studio',
    description: 'Title of the info panel (help panel) of Test Studio: the name of the feature.',
  },
  learnMore: {
    id: 'testStudio.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading of the footer of the Test Studio info panel, above a list of links into the product documentation. Short.',
  },
  linkTestStudio: {
    id: 'testStudio.toolsPanel.linkTestStudio',
    defaultMessage: 'Test Studio',
    description: 'Label of a "Learn more" link, in the Test Studio info panel, to the documentation page on Test Studio.',
  },
  linkEvaluation: {
    id: 'testStudio.toolsPanel.linkEvaluation',
    defaultMessage: 'Evaluation',
    description:
      'Label of a "Learn more" link, in the Test Studio info panel, to the documentation page on evaluation (scoring results against ground truth).',
  },
  linkEnhancedReporting: {
    id: 'testStudio.toolsPanel.linkEnhancedReporting',
    defaultMessage: 'Enhanced Reporting',
    description:
      'Label of a "Learn more" link, in the Test Studio info panel, to the documentation page on the evaluation’s enhanced reporting.',
  },
  intro: {
    id: 'testStudio.toolsPanel.intro',
    defaultMessage: 'Run tests, view results, and compare test outcomes to evaluate and improve document processing accuracy.',
    description: 'First paragraph of the Test Studio info panel: what Test Studio is for.',
  },
  featuresHeading: {
    id: 'testStudio.toolsPanel.featuresHeading',
    defaultMessage: 'Features',
    description: 'Heading of the list of what Test Studio offers, in its info panel.',
  },
  featureTestSets: {
    id: 'testStudio.toolsPanel.featureTestSets',
    defaultMessage: '<strong>Test Sets:</strong> Create and manage collections of test documents with expected results (ground truth)',
    description:
      'An item of the list of what Test Studio offers, in its info panel. <strong> holds the name of the Test Sets page, as the side navigation shows it, followed by a colon.',
  },
  featureExecutions: {
    id: 'testStudio.toolsPanel.featureExecutions',
    defaultMessage: '<strong>Executions:</strong> Run test sets against your current configuration and track progress in real time',
    description:
      'An item of the list of what Test Studio offers, in its info panel. <strong> holds a short name of the Test Executions page (side navigation: Test Executions), followed by a colon.',
  },
  featureResults: {
    id: 'testStudio.toolsPanel.featureResults',
    defaultMessage: '<strong>Results:</strong> Review detailed per-document and per-field accuracy metrics with enhanced reporting',
    description:
      'An item of the list of what Test Studio offers, in its info panel. <strong> holds a short name of the page that shows one run’s results, followed by a colon.',
  },
  featureComparison: {
    id: 'testStudio.toolsPanel.featureComparison',
    defaultMessage: '<strong>Comparison:</strong> Compare results across multiple test runs to measure the impact of configuration changes',
    description:
      'An item of the list of what Test Studio offers, in its info panel. <strong> holds a short name of the page that compares test runs (Compare Test Runs), followed by a colon.',
  },
});

const ToolsPanel = (): React.JSX.Element => (
  <HelpPanel
    header={
      <h2>
        <FormattedMessage {...messages.title} />
      </h2>
    }
    footer={
      <div>
        <h3>
          <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
        </h3>
        <ul>
          <li>
            <a href={`${DOCS_BASE_URL}/test-studio/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkTestStudio} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/evaluation/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkEvaluation} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/evaluation-enhanced-reporting/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkEnhancedReporting} />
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
          <FormattedMessage {...messages.featureTestSets} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.featureExecutions} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.featureResults} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.featureComparison} values={{ strong }} />
        </li>
      </ul>
    </div>
  </HelpPanel>
);

export default ToolsPanel;
