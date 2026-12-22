// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The Workflow tab of a configuration profile: a read-only drawing of what happens to a
// document under the profile, from the values the page's other tabs edit, unsaved
// changes included. Steps, hooks, routing tables and routing rules that are off are left
// out; Show disabled brings them back in their place. The choice is kept in the browser.
// Clicking a step or a hook opens its section of Processing Settings, and clicking a
// routing rule opens it on the Routing Rules tab.
import React, { useMemo, useState } from 'react';
import { Alert, Checkbox, Container, Header, SpaceBetween } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import { isBuiltIn, readRouting, tableOf } from '../config-routing/routing-types';
import WorkflowDiagram, { WorkflowLegend } from './WorkflowDiagram';
import { buildWorkflowGraph, type WorkflowGraph, type WorkflowTarget } from './workflow-graph';

const logger = new ConsoleLogger('WorkflowTab');

/** Where the Show disabled choice is kept. */
export const SHOW_DISABLED_STORAGE_KEY = 'idp-workflow-show-disabled';

const messages = defineMessages<{
  header: NoMessageValues;
  description: NoMessageValues;
  showDisabled: NoMessageValues;
  drawFailed: NoMessageValues;
  notDrawnHeader: NoMessageValues;
}>({
  header: {
    id: 'configuration.workflow.header',
    defaultMessage: 'Document Flow when Processing',
    description: 'Heading of the Workflow tab of a configuration profile, above a diagram of the processing steps.',
  },
  description: {
    id: 'configuration.workflow.description',
    defaultMessage: 'Drawn from the settings on this page. Unsaved changes are included.',
    description: 'Text under the heading of the Workflow tab.',
  },
  showDisabled: {
    id: 'configuration.workflow.showDisabled',
    defaultMessage: 'Show disabled',
    description: 'Checkbox on the Workflow tab that also draws the steps, hooks and routing rules that are off in this profile.',
  },
  drawFailed: {
    id: 'configuration.workflow.drawFailed',
    defaultMessage: 'The workflow could not be drawn from these settings.',
    description: 'Error shown in place of the diagram on the Workflow tab when the settings could not be read.',
  },
  notDrawnHeader: {
    id: 'configuration.workflow.notDrawnHeader',
    defaultMessage: 'Not drawn',
    description:
      'Heading of the note under the diagram on the Workflow tab that lists hooks and routing tables the diagram leaves out, each with why.',
  },
});

const readShowDisabled = (): boolean => {
  try {
    return window.localStorage.getItem(SHOW_DISABLED_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
};

const writeShowDisabled = (value: boolean): void => {
  try {
    window.localStorage.setItem(SHOW_DISABLED_STORAGE_KEY, String(value));
  } catch (error) {
    logger.warn('The Show disabled choice could not be kept', error);
  }
};

interface WorkflowTabProps {
  /** The profile's configuration, as the form holds it. */
  formValues: Record<string, unknown>;
  /** Opens a section of Processing Settings, or a routing rule on the Routing Rules tab. */
  onOpen?: (target: WorkflowTarget) => void;
  /** The `routing` section of the system defaults, which holds the built-in routing rules. */
  defaults?: unknown;
}

const WorkflowTab = ({ formValues, onOpen, defaults = null }: WorkflowTabProps): React.JSX.Element => {
  const intl = useIntl();
  const [showDisabled, setShowDisabled] = useState(readShowDisabled);

  // What the Review Routing step runs when the profile has no table there.
  const builtInRules = useMemo(() => (defaults ? tableOf(readRouting(defaults)).rules.filter(isBuiltIn) : []), [defaults]);
  const graph = useMemo((): WorkflowGraph | null => {
    try {
      return buildWorkflowGraph(formValues, { showDisabled, builtInRules });
    } catch (error) {
      logger.error('The workflow could not be drawn', error);
      return null;
    }
  }, [formValues, showDisabled, builtInRules]);

  const changeShowDisabled = (checked: boolean): void => {
    setShowDisabled(checked);
    writeShowDisabled(checked);
  };

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={intl.formatMessage(messages.description)}
          actions={
            <Checkbox checked={showDisabled} onChange={({ detail }) => changeShowDisabled(detail.checked)}>
              {intl.formatMessage(messages.showDisabled)}
            </Checkbox>
          }
        >
          {intl.formatMessage(messages.header)}
        </Header>
      }
    >
      {graph ? (
        <SpaceBetween size="m">
          <WorkflowDiagram graph={graph} onOpen={onOpen} />
          <WorkflowLegend showDisabled={showDisabled} showOverride={graph.edges.some((edge) => edge.kind === 'override')} />
          {graph.notDrawn.length > 0 && (
            <Alert type="info" header={intl.formatMessage(messages.notDrawnHeader)}>
              <ul>
                {graph.notDrawn.map((note) => {
                  const text = note(intl);
                  return <li key={text}>{text}</li>;
                })}
              </ul>
            </Alert>
          )}
        </SpaceBetween>
      ) : (
        <Alert type="error">{intl.formatMessage(messages.drawFailed)}</Alert>
      )}
    </Container>
  );
};

export default WorkflowTab;
