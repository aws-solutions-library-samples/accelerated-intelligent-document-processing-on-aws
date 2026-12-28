// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The Routing Rules tab of a configuration profile: the profile's routing tables, in the
// order they run (by stage, then by order among a step's hooks; an off table where it
// would run). Each
// table is edited by RoutingTableEditor. A table at a hook point runs among the step's
// Lambda hooks; the table at the Review Routing step decides, after policy rule
// validation, whether a document is reviewed and in which queue.
//
// The tab edits the profile's `routing` section in the configuration form and nothing
// else: saving, revision history and the unsaved-changes guard are the configuration
// page's. Only an Admin can change the tables (the server refuses anyone else), so for
// other roles the tab shows them, opens each routing rule read-only and offers no action.
//
// The step's hook list in Processing Settings edits the same `stage`, `order` and
// `enabled` of a table (see routing-tables.ts).
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Header, SpaceBetween } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import { listReviewQueues } from '../review-queues/reviewer-assignment';
import type { QueueChoice } from './RoutingOutcomeEditor';
import type { OpenRuleDialog } from './RoutingRuleModal';
import RoutingTableEditor from './RoutingTableEditor';
import { useHeldOrder } from './RoutingTableHooks';
import { REVIEW_ROUTING_STAGE } from './routing-stages';
import {
  MAX_TABLES,
  addTable,
  placementProblems,
  removeTable,
  reviewRoutingUsesBuiltIn,
  tableEnabled,
  tablesInRunOrder,
} from './routing-tables';
import { readRouting, refusedTableId, type RoutingConfig } from './routing-types';

const logger = new ConsoleLogger('RoutingLayout');

const messages = defineMessages<{
  tablesHeader: NoMessageValues;
  tablesDescription: NoMessageValues;
  addTable: NoMessageValues;
  tableLimit: { readonly max: number };
  readOnly: NoMessageValues;
  queuesError: NoMessageValues;
  sectionErrorHeader: NoMessageValues;
  builtInAtReviewRouting: NoMessageValues;
}>({
  tablesHeader: {
    id: 'routing.layout.tablesHeader',
    defaultMessage: 'Routing tables',
    description: 'Heading of the Routing Rules tab of a configuration profile: the list of its routing tables.',
  },
  tablesDescription: {
    id: 'routing.layout.tablesDescription',
    defaultMessage:
      "Tables are listed in the order they run. A table that is off keeps its place. Set when a table runs here, or in a step's hook list in Processing Settings.",
    description: 'Text under the heading of the Routing Rules tab.',
  },
  addTable: {
    id: 'routing.layout.addTable',
    defaultMessage: 'Add routing table',
    description: 'Button that adds an empty routing table to the profile.',
  },
  tableLimit: {
    id: 'routing.layout.tableLimit',
    defaultMessage: 'A profile has at most {max, number} routing tables.',
    description: 'Why the Add routing table button is disabled. {max} is the largest number of routing tables.',
  },
  readOnly: {
    id: 'routing.layout.readOnly',
    defaultMessage: 'Only Admins can change routing rules.',
    description: 'Notice on the Routing Rules tab for a user who is not an Admin.',
  },
  queuesError: {
    id: 'routing.layout.queuesError',
    defaultMessage: 'The review queues could not be loaded, so queues are shown by id and cannot be checked.',
    description: 'Warning on the Routing Rules tab when the list of review queues fails to load.',
  },
  sectionErrorHeader: {
    id: 'routing.layout.sectionErrorHeader',
    defaultMessage: 'The configuration was not saved: the routing section was refused',
    description:
      'Heading of the error on the Routing Rules tab when the server refused the routing section as a whole, for example for its number of tables.',
  },
  builtInAtReviewRouting: {
    id: 'routing.layout.builtInAtReviewRouting',
    defaultMessage: 'No table runs at the Review Routing step, so that step uses the built-in routing rules.',
    description:
      'Notice on the Routing Rules tab when every routing table of the profile runs at another step, for example after its one table was moved to a hook point.',
  },
});

interface RoutingLayoutProps {
  /** The profile's `routing` section, as the configuration form holds it. */
  routing: unknown;
  onChange: (routing: RoutingConfig) => void;
  /** True for anyone but an Admin. */
  readOnly: boolean;
  /** True when Review Routing is on for the profile (`hitl.enabled` in the form). */
  reviewRoutingEnabled: boolean;
  /** True when policy rule validation runs for the profile: it is on and the profile has policies. */
  policyRuleValidationEnabled: boolean;
  /** True when the profile uses Blueprint mode, which reaches fewer stages. */
  blueprintMode?: boolean;
  /** Shows the Processing Settings tab, where the Review Routing switch is. */
  onOpenProcessingSettings: () => void;
  /** The document classes of the profile (for field paths). */
  classes?: unknown;
  /** The policy classes of the profile (for policy rule ids and types). */
  policyClasses?: unknown;
  /** The `routing` section of the system defaults, which holds the built-in routing rules. */
  defaults?: unknown;
  /** The profile being edited; it names an exported DMN file. */
  profileName?: string;
  /** The configuration profiles a document can run again under. */
  profiles?: readonly string[];
  /** What the server refused about the routing section on the last save, as it said it. */
  serverError?: string | null;
  /** A table to bring into view, by id; `focusRequest` changes each time it is asked for. */
  focusTableId?: string | null;
  focusRequest?: number;
  /** A routing rule to open in its dialog, by table and rule id: the Workflow tab asks for one. */
  openRule?: { tableId: string; ruleId: string } | null;
  /** Called once `openRule` has been handled, so the same rule can be asked for again. */
  onRuleOpened?: () => void;
  /**
   * False while another tab of the page is shown. The tab stays mounted, so its dialogs
   * hide with it: a routing rule dialog with a change is kept for when the tab is shown again.
   */
  tabShown?: boolean;
}

const RoutingLayout = ({
  routing,
  onChange,
  readOnly,
  reviewRoutingEnabled,
  policyRuleValidationEnabled,
  blueprintMode = false,
  onOpenProcessingSettings,
  classes = null,
  policyClasses = null,
  defaults = null,
  profileName = 'profile',
  profiles = [],
  serverError = null,
  focusTableId = null,
  focusRequest = 0,
  openRule = null,
  onRuleOpened,
  tabShown = true,
}: RoutingLayoutProps): React.JSX.Element => {
  const intl = useIntl();
  const value = useMemo(() => readRouting(routing), [routing]);

  // Queue names, and whether the Default queue is on, are an Admin's to read (the queue
  // list is an Admin operation). The list is not loaded for another role, which
  // therefore sees ids, no queue warning and no Default queue warning.
  const [queues, setQueues] = useState<QueueChoice[] | null>(null);
  const [queuesFailed, setQueuesFailed] = useState(false);
  const [defaultQueueOff, setDefaultQueueOff] = useState(false);
  const tableElements = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    if (readOnly) return undefined;
    let current = true;
    listReviewQueues()
      .then((loaded) => {
        if (!current) return;
        setQueues(loaded.map((queue) => ({ id: queue.id, name: queue.name })));
        setDefaultQueueOff(loaded.some((queue) => queue.isDefaultQueue && queue.enabled === false));
      })
      .catch((err: unknown) => {
        logger.error('listReviewQueues failed', err);
        if (current) setQueuesFailed(true);
      });
    return () => {
      current = false;
    };
  }, [readOnly]);

  // Bring the table asked for into view: the step's hook list links to it.
  useEffect(() => {
    if (!focusTableId) return;
    const element = tableElements.current[focusTableId];
    element?.scrollIntoView?.({ block: 'start' });
    element?.focus({ preventScroll: true });
  }, [focusTableId, focusRequest]);

  // The routing rule dialog open in one of the tables: one is open at a time.
  const openDialog = useRef<OpenRuleDialog | null>(null);
  // The routing rule the Workflow tab asked for is opened by the editor of its table, the
  // first with that id. With no such table there is nothing to open.
  const openRuleTable = openRule ? value.tables.findIndex((table) => table.id === openRule.tableId) : -1;
  useEffect(() => {
    if (openRule && openRuleTable < 0) onRuleOpened?.();
  }, [openRule]);

  const ordered = tablesInRunOrder(value);
  const problems = placementProblems(value, blueprintMode);
  // The limit of consecutive placements belongs with the table that places documents in queues.
  const reviewRoutingTables = ordered.filter(({ table }) => table.stage === REVIEW_ROUTING_STAGE);
  const placementsAt = (reviewRoutingTables.find(({ table }) => tableEnabled(table)) ?? reviewRoutingTables[0])?.index;

  const refusedTable = refusedTableId(serverError);
  const refusedIndex = refusedTable === undefined ? -1 : value.tables.findIndex((table) => table.id === refusedTable);
  const atTableLimit = value.tables.length >= MAX_TABLES;
  // Ids are keys when they are usable as keys; a section written by hand can repeat one.
  const idsAreKeys = new Set(value.tables.map((table) => table.id)).size === value.tables.length;
  const keyOf = (index: number): string => (idsAreKeys ? value.tables[index].id : String(index));
  // A table's order is stored as it is typed, and the tables stay where they are until
  // the field loses the focus, so the table being typed in does not move under the cursor.
  const { shown, handlers } = useHeldOrder(ordered.map(({ index }) => keyOf(index)));
  const shownTables = shown.flatMap((key) => ordered.filter(({ index }) => keyOf(index) === key));

  return (
    <SpaceBetween size="l">
      <Header
        variant="h2"
        description={intl.formatMessage(messages.tablesDescription)}
        actions={
          readOnly ? undefined : (
            <Button
              iconName="add-plus"
              disabled={atTableLimit}
              disabledReason={atTableLimit ? intl.formatMessage(messages.tableLimit, { max: MAX_TABLES }) : undefined}
              onClick={() => onChange(addTable(value))}
            >
              {intl.formatMessage(messages.addTable)}
            </Button>
          )
        }
      >
        {intl.formatMessage(messages.tablesHeader)}
      </Header>
      {readOnly && <Alert type="info">{intl.formatMessage(messages.readOnly)}</Alert>}
      {queuesFailed && <Alert type="warning">{intl.formatMessage(messages.queuesError)}</Alert>}
      {reviewRoutingUsesBuiltIn(value) && <Alert type="info">{intl.formatMessage(messages.builtInAtReviewRouting)}</Alert>}
      {serverError && refusedIndex < 0 && (
        <Alert type="error" header={intl.formatMessage(messages.sectionErrorHeader)}>
          {serverError}
        </Alert>
      )}
      <div {...handlers}>
        <SpaceBetween size="l">
          {shownTables.map(({ index, table }) => (
            <div
              key={keyOf(index)}
              ref={(element) => {
                tableElements.current[table.id] = element;
              }}
              tabIndex={-1}
              data-testid="routing-table"
            >
              <RoutingTableEditor
                routing={value}
                index={index}
                onChange={onChange}
                onDelete={() => onChange(removeTable(value, index))}
                readOnly={readOnly}
                reviewRoutingEnabled={reviewRoutingEnabled}
                defaultQueueOff={defaultQueueOff}
                policyRuleValidationEnabled={policyRuleValidationEnabled}
                onOpenProcessingSettings={onOpenProcessingSettings}
                queues={queues}
                classes={classes}
                policyClasses={policyClasses}
                defaults={defaults}
                profileName={profileName}
                profiles={profiles}
                serverError={index === refusedIndex ? serverError : null}
                problems={problems[index]}
                blueprintMode={blueprintMode}
                showPlacements={index === placementsAt}
                canDelete={value.tables.length > 1}
                openRule={index === openRuleTable ? openRule : null}
                onRuleOpened={onRuleOpened}
                openDialog={openDialog}
                tabShown={tabShown}
              />
            </div>
          ))}
        </SpaceBetween>
      </div>
    </SpaceBetween>
  );
};

export default RoutingLayout;
