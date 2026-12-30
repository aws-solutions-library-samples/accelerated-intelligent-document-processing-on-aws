// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * AddProcessedDocumentsModal — the "From processed documents" source of a test
 * set's Add documents menu. Lists completed Production documents newest first,
 * lets the user pick some, and copies them into the set by key. Documents
 * without ground truth are added unlabeled rather than skipped; the dialog names
 * them before anything is submitted, and warns when they would turn a labeled
 * set unlabeled.
 *
 * The Document List's "Add to test set" action opens the same dialog the other
 * way round: the documents are already chosen (`preselected`) and the set is not,
 * so a test-set picker replaces the fixed target and nothing is listed from the
 * API. Both entry points share the warnings and the one mutation.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  FormField,
  Header,
  Modal,
  Pagination,
  SpaceBetween,
  Select,
  StatusIndicator,
  Table,
  TextFilter,
} from '@cloudscape-design/components';
import type { SelectProps, TableProps } from '@cloudscape-design/components';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { addDocumentsToTestSetByKey, getTestSets, listDocuments } from '../../graphql/generated';
import { isRefusedPageToken } from '../../hooks/utils/graphql-error';
import { getErrorMessage } from '../../utils/errorUtils';
import ListRestartAlert from '../common/ListRestartAlert';
import { isBaselineAvailable } from '../document-panel/document-export';
import { formatDateTime, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';
import type { AddDocumentsResult, AddDocumentsTarget } from './AddDocumentsModals';

const logger = new ConsoleLogger('AddProcessedDocumentsModal');
const client = generateClient();

const FETCH_LIMIT = 200;
const PAGE_SIZE = 10;
/** Unlabeled documents named in full before the list collapses to a count. */
const MAX_LISTED = 10;

const messages = defineMessages<{
  pickerHeader: NoMessageValues;
  pickerIntro: NoMessageValues;
  testSetLabel: NoMessageValues;
  testSetDescription: NoMessageValues;
  testSetPlaceholder: NoMessageValues;
  testSetsLoading: NoMessageValues;
  testSetsEmpty: NoMessageValues;
  testSetsLoadError: { readonly error: string };
  testSetDocumentCount: { readonly count: number };
  testSetUnavailable: { readonly status: string };
  selectedHeader: NoMessageValues;
  notCompletedHeader: { readonly count: number };
  notCompletedBody: NoMessageValues;
  title: { readonly name: string };
  cancel: NoMessageValues;
  addDocuments: NoMessageValues;
  addCount: { readonly count: number };
  fixedIntro: NoMessageValues;
  loadError: { readonly error: string };
  loadingDocuments: NoMessageValues;
  noCompleted: NoMessageValues;
  noMatch: NoMessageValues;
  selectionGroup: NoMessageValues;
  selectAll: NoMessageValues;
  selectItem: { readonly key: string };
  loadOlder: NoMessageValues;
  completedHeader: NoMessageValues;
  findPlaceholder: NoMessageValues;
  findAriaLabel: NoMessageValues;
  matchCount: { readonly count: number };
  colDocument: NoMessageValues;
  colGroundTruth: NoMessageValues;
  groundTruthAvailable: NoMessageValues;
  groundTruthNone: NoMessageValues;
  colConfigProfile: NoMessageValues;
  colSubmitted: NoMessageValues;
  submitted: { readonly count: number; readonly name: string };
  submittedUnlabeled: { readonly count: number; readonly name: string; readonly unlabeledCount: number };
  willReadUnlabeled: { readonly name: string };
  someUnlabeled: { readonly unlabeledCount: number; readonly selectedCount: number };
  labelStateLabeled: NoMessageValues;
  labelStateDraft: NoMessageValues;
  losesLabelsBody: { readonly labelState: string; readonly unlabeledCount: number; readonly selectedCount: number };
  addedUnlabeledBody: { readonly count: number };
  withoutGroundTruth: NoMessageValues;
  withoutGroundTruthList: NoMessageValues;
  andMore: { readonly count: number };
}>({
  pickerHeader: {
    id: 'testStudio.addProcessedDocuments.pickerHeader',
    defaultMessage: 'Add documents to a test set',
    description: 'Header of the add-to-test-set dialog opened from the Document List, before a test set is chosen.',
  },
  pickerIntro: {
    id: 'testStudio.addProcessedDocuments.pickerIntro',
    defaultMessage:
      'Each selected document is copied into the test set together with any ground truth already saved for it. One without ground truth is added unlabeled, so it can be draft-labeled in Test Studio afterwards. Documents already in the set are skipped, so labels reviewed there are kept.',
    description: 'Introduction of the add-to-test-set dialog opened from the Document List, where the documents are already chosen.',
  },
  testSetLabel: {
    id: 'testStudio.addProcessedDocuments.testSetLabel',
    defaultMessage: 'Test set',
    description: 'Label of the field that chooses which test set the selected documents are added to.',
  },
  testSetDescription: {
    id: 'testStudio.addProcessedDocuments.testSetDescription',
    defaultMessage: 'The documents are added to an existing test set. To start a new set, create it in Test Studio first.',
    description: 'Help text under the test set field in the add-to-test-set dialog.',
  },
  testSetPlaceholder: {
    id: 'testStudio.addProcessedDocuments.testSetPlaceholder',
    defaultMessage: 'Choose a test set',
    description: 'Placeholder of the test set field before one is chosen.',
  },
  testSetsLoading: {
    id: 'testStudio.addProcessedDocuments.testSetsLoading',
    defaultMessage: 'Loading test sets',
    description: 'Shown in the test set field while the list of test sets loads.',
  },
  testSetsEmpty: {
    id: 'testStudio.addProcessedDocuments.testSetsEmpty',
    defaultMessage: 'There are no test sets yet. Create one in Test Studio first.',
    description: 'Shown in the test set field when no test set exists.',
  },
  testSetsLoadError: {
    id: 'testStudio.addProcessedDocuments.testSetsLoadError',
    defaultMessage: 'Could not load test sets: {error}',
    description: 'Error shown when the list of test sets fails to load. {error} is the error message from the server.',
  },
  testSetDocumentCount: {
    id: 'testStudio.addProcessedDocuments.testSetDocumentCount',
    defaultMessage: '{count, plural, one {# document} other {# documents}}',
    description: 'Description of a test set option: how many documents the set already holds.',
  },
  testSetUnavailable: {
    id: 'testStudio.addProcessedDocuments.testSetUnavailable',
    defaultMessage: 'Unavailable while its status is {status}',
    description: 'Why a test set option cannot be chosen. {status} is the test set status, such as UPDATING.',
  },
  selectedHeader: {
    id: 'testStudio.addProcessedDocuments.selectedHeader',
    defaultMessage: 'Selected documents',
    description: 'Header of the table listing the documents chosen on the Document List.',
  },
  notCompletedHeader: {
    id: 'testStudio.addProcessedDocuments.notCompletedHeader',
    defaultMessage: '{count, plural, one {# selected document is not included} other {# selected documents are not included}}',
    description: 'Header of a notice listing selected documents that are left out because they have not finished processing.',
  },
  notCompletedBody: {
    id: 'testStudio.addProcessedDocuments.notCompletedBody',
    defaultMessage: 'Only documents that finished processing can be added to a test set.',
    description: 'Body of the notice about selected documents that are left out.',
  },
  title: {
    id: 'testStudio.addProcessedDocuments.title',
    defaultMessage: 'Add processed documents to "{name}"',
    description: 'Header of the dialog that adds finished documents to one test set. {name} is the test set name.',
  },
  cancel: {
    id: 'testStudio.addProcessedDocuments.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the add processed documents dialog without adding anything.',
  },
  addDocuments: {
    id: 'testStudio.addProcessedDocuments.addDocuments',
    defaultMessage: 'Add documents',
    description: 'Submit button of the add processed documents dialog while no document is selected.',
  },
  addCount: {
    id: 'testStudio.addProcessedDocuments.addCount',
    defaultMessage: 'Add {count, plural, one {# document} other {# documents}}',
    description: 'Submit button of the add processed documents dialog once documents are selected. {count} is how many are selected.',
  },
  fixedIntro: {
    id: 'testStudio.addProcessedDocuments.fixedIntro',
    defaultMessage:
      'Pick documents that have finished processing. Each one is copied into the set together with any ground truth already saved for it; one without ground truth is added unlabeled so it can be draft-labeled here afterwards. Documents already in this set are skipped, so labels reviewed here are kept.',
    description: 'Introduction of the add processed documents dialog opened from a test set, above the list of finished documents.',
  },
  loadError: {
    id: 'testStudio.addProcessedDocuments.loadError',
    defaultMessage: 'Could not load documents: {error}',
    description: 'Error shown when the list of finished documents fails to load. {error} is the error message from the server.',
  },
  loadingDocuments: {
    id: 'testStudio.addProcessedDocuments.loadingDocuments',
    defaultMessage: 'Loading documents',
    description: 'Shown in the documents table while the documents load.',
  },
  noCompleted: {
    id: 'testStudio.addProcessedDocuments.noCompleted',
    defaultMessage: 'No completed documents',
    description: 'Shown in the documents table when there is no document that finished processing.',
  },
  noMatch: {
    id: 'testStudio.addProcessedDocuments.noMatch',
    defaultMessage: 'No documents match the filter',
    description: 'Shown in the documents table when the text filter matches no document.',
  },
  selectionGroup: {
    id: 'testStudio.addProcessedDocuments.selectionGroup',
    defaultMessage: 'Document selection',
    description: 'Screen reader label of the group of checkboxes that select documents in the table.',
  },
  selectAll: {
    id: 'testStudio.addProcessedDocuments.selectAll',
    defaultMessage: 'select all documents on this page',
    description: 'Screen reader label of the checkbox in the table header that selects every document on the page.',
  },
  selectItem: {
    id: 'testStudio.addProcessedDocuments.selectItem',
    defaultMessage: 'select {key}',
    description: 'Screen reader label of the checkbox of one document row. {key} is the document name.',
  },
  loadOlder: {
    id: 'testStudio.addProcessedDocuments.loadOlder',
    defaultMessage: 'Load older documents',
    description: 'Button in the table header that fetches the next, older page of finished documents.',
  },
  completedHeader: {
    id: 'testStudio.addProcessedDocuments.completedHeader',
    defaultMessage: 'Completed documents',
    description: 'Header of the table that lists the documents that finished processing.',
  },
  findPlaceholder: {
    id: 'testStudio.addProcessedDocuments.findPlaceholder',
    defaultMessage: 'Find documents',
    description: 'Placeholder of the text filter above the documents table.',
  },
  findAriaLabel: {
    id: 'testStudio.addProcessedDocuments.findAriaLabel',
    defaultMessage: 'Find documents',
    description: 'Screen reader label of the text filter above the documents table.',
  },
  matchCount: {
    id: 'testStudio.addProcessedDocuments.matchCount',
    defaultMessage: '{count, plural, one {# match} other {# matches}}',
    description: 'Count shown beside the text filter of the documents table. {count} is how many documents match the filter text.',
  },
  colDocument: {
    id: 'testStudio.addProcessedDocuments.colDocument',
    defaultMessage: 'Document',
    description: 'Column header of the documents table: the document name.',
  },
  colGroundTruth: {
    id: 'testStudio.addProcessedDocuments.colGroundTruth',
    defaultMessage: 'Ground truth',
    description: 'Column header of the documents table: whether a document has saved ground truth (the correct labels).',
  },
  groundTruthAvailable: {
    id: 'testStudio.addProcessedDocuments.groundTruthAvailable',
    defaultMessage: 'Available',
    description: 'Cell of the Ground truth column: the document has ground truth saved.',
  },
  groundTruthNone: {
    id: 'testStudio.addProcessedDocuments.groundTruthNone',
    defaultMessage: 'None yet',
    description: 'Cell of the Ground truth column: the document has no ground truth saved yet.',
  },
  colConfigProfile: {
    id: 'testStudio.addProcessedDocuments.colConfigProfile',
    defaultMessage: 'Configuration profile',
    description: 'Column header of the documents table: the configuration profile the document was processed with.',
  },
  colSubmitted: {
    id: 'testStudio.addProcessedDocuments.colSubmitted',
    defaultMessage: 'Submitted',
    description: 'Column header of the documents table: when the document was submitted for processing.',
  },
  submitted: {
    id: 'testStudio.addProcessedDocuments.submitted',
    defaultMessage: 'Adding {count, plural, one {# document} other {# documents}} to test set "{name}".',
    description: 'Message shown on the page after documents were submitted to a test set. {count} is how many, {name} the test set name.',
  },
  submittedUnlabeled: {
    id: 'testStudio.addProcessedDocuments.submittedUnlabeled',
    defaultMessage:
      'Adding {count, plural, one {# document} other {# documents}} to test set "{name}". {unlabeledCount, plural, one {# has} other {# have}} no ground truth and will read as unlabeled until draft labels are generated.',
    description:
      'Message shown on the page after documents were submitted to a test set when some have no ground truth. {count} is how many were submitted, {name} the test set name, {unlabeledCount} how many of them have no ground truth.',
  },
  willReadUnlabeled: {
    id: 'testStudio.addProcessedDocuments.willReadUnlabeled',
    defaultMessage: '"{name}" will read as unlabeled',
    description:
      'Header of the warning that adding unlabeled documents turns a labeled test set into an unlabeled one. {name} is the test set name.',
  },
  someUnlabeled: {
    id: 'testStudio.addProcessedDocuments.someUnlabeled',
    defaultMessage:
      '{unlabeledCount, plural, one {# of {selectedCount} has no ground truth yet} other {# of {selectedCount} have no ground truth yet}}',
    description:
      'Header of the notice that some selected documents have no ground truth. {unlabeledCount} is how many of the {selectedCount} selected documents have none.',
  },
  labelStateLabeled: {
    id: 'testStudio.addProcessedDocuments.labelStateLabeled',
    defaultMessage: 'labeled',
    description:
      'The label state of a test set whose documents all have ground truth, inside the sentence "This set is …". Lower case, a single word or phrase.',
  },
  labelStateDraft: {
    id: 'testStudio.addProcessedDocuments.labelStateDraft',
    defaultMessage: 'draft-labeled',
    description:
      'The label state of a test set whose labels are drafts, inside the sentence "This set is …". Lower case, a single word or phrase.',
  },
  losesLabelsBody: {
    id: 'testStudio.addProcessedDocuments.losesLabelsBody',
    defaultMessage:
      "This set is {labelState}. {unlabeledCount, plural, one {# of {selectedCount} selected document has no ground truth, and adding it changes the set''s label state to Unlabeled until it is draft-labeled.} other {# of {selectedCount} selected documents have no ground truth, and adding them changes the set''s label state to Unlabeled until they are draft-labeled.}} Its existing labels are kept.",
    description:
      'Warning body when adding documents without ground truth would turn a labeled test set into an unlabeled one. {labelState} is the set\'s current label state (labeled, draft-labeled, or the raw state name); {unlabeledCount} of {selectedCount} selected documents have no ground truth. "Unlabeled" is the name of a label state.',
  },
  addedUnlabeledBody: {
    id: 'testStudio.addProcessedDocuments.addedUnlabeledBody',
    defaultMessage:
      '{count, plural, one {It is added unlabeled.} other {They are added unlabeled.}} Generate draft labels for the set afterwards.',
    description: 'Body of the notice about selected documents with no ground truth. {count} is how many there are.',
  },
  withoutGroundTruth: {
    id: 'testStudio.addProcessedDocuments.withoutGroundTruth',
    defaultMessage: 'Without ground truth:',
    description: 'Caption above the list of selected documents that have no ground truth.',
  },
  withoutGroundTruthList: {
    id: 'testStudio.addProcessedDocuments.withoutGroundTruthList',
    defaultMessage: 'Documents without ground truth',
    description: 'Screen reader label of the list of selected documents that have no ground truth.',
  },
  andMore: {
    id: 'testStudio.addProcessedDocuments.andMore',
    defaultMessage: 'and {count, number} more',
    description: 'Last item of the list of documents without ground truth, when the list is cut. {count} is how many more there are.',
  },
});

/** Label states with a name of their own; any other state is shown as the server sends it. */
const LABEL_STATE_MESSAGES: Record<string, MessageDescriptor> = {
  labeled: messages.labelStateLabeled,
  draft: messages.labelStateDraft,
};

export interface ProcessedDocument {
  objectKey: string;
  submitted: string;
  evaluationStatus: string;
  configVersion: string;
}

/** A document chosen before the dialog opened, with the status that decides whether it can be added. */
export interface PreselectedDocument extends ProcessedDocument {
  objectStatus: string;
}

interface TestSetOption {
  id: string;
  name: string;
  fileCount: number;
  labelState: string;
  status: string;
}

interface AddProcessedDocumentsModalProps {
  visible: boolean;
  /** The set to add to. Null together with `preselected` shows a test-set picker instead. */
  testSet: AddDocumentsTarget | null;
  /**
   * Documents already chosen elsewhere (the Document List's selection). When set,
   * nothing is listed from the API: these are offered, all selected, and any that
   * have not finished processing are left out and counted.
   */
  preselected?: readonly PreselectedDocument[];
  onDismiss: () => void;
  onSubmitted: (result: AddDocumentsResult) => void;
}

/**
 * Only a finished document can be added: the resolver refuses the whole selection
 * if any key is unfinished, so both entry points filter with this before submitting.
 */
export const isAddableStatus = (status: string | null | undefined): boolean => status === 'COMPLETED';

/** The append guard in the resolver accepts a COMPLETED set only. */
const canTakeDocuments = (set: TestSetOption): boolean => set.status === 'COMPLETED';

export const hasGroundTruth = (doc: ProcessedDocument): boolean => isBaselineAvailable(doc);

export const formatSubmitted = (value: string, locale: Locale): string => {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? formatDateTime(date, locale) : value || '-';
};

/** The submitted time in the UI locale; a column's `cell` cannot call a hook, so this is a component. */
const SubmittedCell = ({ value }: { value: string }): React.JSX.Element => {
  const { locale } = useFormatters();
  return <>{formatSubmitted(value, locale)}</>;
};

const buildColumns = (intl: IntlShape): TableProps.ColumnDefinition<ProcessedDocument>[] => [
  {
    id: 'objectKey',
    header: intl.formatMessage(messages.colDocument),
    cell: (d) => d.objectKey,
    sortingField: 'objectKey',
    isRowHeader: true,
  },
  {
    id: 'groundTruth',
    header: intl.formatMessage(messages.colGroundTruth),
    cell: (d) =>
      hasGroundTruth(d) ? (
        <StatusIndicator type="success">{intl.formatMessage(messages.groundTruthAvailable)}</StatusIndicator>
      ) : (
        <StatusIndicator type="info">{intl.formatMessage(messages.groundTruthNone)}</StatusIndicator>
      ),
  },
  {
    id: 'configVersion',
    header: intl.formatMessage(messages.colConfigProfile),
    cell: (d) => d.configVersion || '-',
    sortingField: 'configVersion',
  },
  {
    id: 'submitted',
    header: intl.formatMessage(messages.colSubmitted),
    cell: (d) => <SubmittedCell value={d.submitted} />,
    sortingField: 'submitted',
  },
];

const AddProcessedDocumentsModal = ({
  visible,
  testSet,
  preselected,
  onDismiss,
  onSubmitted,
}: AddProcessedDocumentsModalProps): React.JSX.Element => {
  const intl = useIntl();
  const { formatNumber } = useFormatters();
  const columns = useMemo(() => buildColumns(intl), [intl]);
  // Computed once: the dialog is mounted when it opens, so the selection it was
  // opened with is the one it works on.
  const [initialDocuments] = useState<ProcessedDocument[]>(() =>
    (preselected ?? [])
      .filter((d) => isAddableStatus(d.objectStatus))
      .map(({ objectKey, submitted, evaluationStatus, configVersion }) => ({ objectKey, submitted, evaluationStatus, configVersion })),
  );
  const [documents, setDocuments] = useState<ProcessedDocument[]>(initialDocuments);
  const [nextToken, setNextToken] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  // The server refused the token for the next page (BAD_CURSOR, e.g. one more than
  // an hour old): the documents already listed stay, and the list can be loaded
  // again from the start.
  const [tokenRefused, setTokenRefused] = useState(false);
  const [testSets, setTestSets] = useState<TestSetOption[] | null>(null);
  const [testSetsError, setTestSetsError] = useState('');
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  const fetchPage = useCallback(async (token: string | null) => {
    setLoading(true);
    setLoadError('');
    try {
      const variables: Record<string, unknown> = { limit: FETCH_LIMIT, view: 'PRODUCTION' };
      if (token) variables.nextToken = token;
      const response = await client.graphql({ query: listDocuments, variables });
      const page = response.data?.listDocuments;
      const rows = (page?.Documents ?? [])
        .filter((d): d is NonNullable<typeof d> => d != null && !!d.ObjectKey && isAddableStatus(d.ObjectStatus))
        .map((d) => ({
          objectKey: d.ObjectKey as string,
          submitted: d.InitialEventTime ?? '',
          evaluationStatus: d.EvaluationStatus ?? '',
          configVersion: d.ConfigVersion ?? '',
        }));
      setDocuments((current) => {
        const seen = new Set(current.map((d) => d.objectKey));
        return [...current, ...rows.filter((r) => !seen.has(r.objectKey))];
      });
      setNextToken(page?.nextToken ?? null);
      setTokenRefused(false);
    } catch (err) {
      if (token && isRefusedPageToken(err)) {
        setTokenRefused(true);
        setNextToken(null);
      } else {
        logger.error('Could not load processed documents', err);
        setLoadError(getErrorMessage(err, intl));
      }
    } finally {
      setLoading(false);
    }
  }, []);

  const isPicking = !testSet && preselected !== undefined;
  const fixedTestSetId = testSet?.id;
  const targetId = fixedTestSetId ?? pickedId;

  useEffect(() => {
    if (!visible || (!fixedTestSetId && !isPicking)) return;
    let cancelled = false;
    if (preselected === undefined) void fetchPage(null);
    client
      .graphql({ query: getTestSets })
      .then((result) => {
        if (cancelled) return;
        setTestSets(
          (result.data.getTestSets || [])
            .filter((t): t is NonNullable<typeof t> => t != null && !!t.id)
            .map((t) => ({
              id: t.id,
              name: t.name,
              fileCount: t.fileCount ?? 0,
              labelState: t.labelState ?? 'unlabeled',
              status: t.status ?? '',
            })),
        );
      })
      .catch((err) => {
        logger.warn('Could not read the test sets', err);
        if (!cancelled) setTestSetsError(getErrorMessage(err, intl));
      });
    return () => {
      cancelled = true;
    };
  }, [visible, fixedTestSetId, isPicking, fetchPage]);

  const { items, collectionProps, filterProps, paginationProps, filteredItemsCount } = useLocaleCollection(documents, {
    filtering: {
      empty: intl.formatMessage(loading ? messages.loadingDocuments : messages.noCompleted),
      noMatch: intl.formatMessage(messages.noMatch),
    },
    pagination: { pageSize: PAGE_SIZE },
    sorting: { defaultState: { sortingColumn: columns[3], isDescending: true } },
    selection: { keepSelection: true, trackBy: 'objectKey', defaultSelectedItems: initialDocuments },
  });

  const target = useMemo(() => testSets?.find((t) => t.id === targetId) ?? null, [testSets, targetId]);
  const notCompletedCount = (preselected ?? []).length - initialDocuments.length;
  const testSetOptions: SelectProps.Option[] = (testSets ?? []).map((t) =>
    canTakeDocuments(t)
      ? { value: t.id, label: t.name, description: intl.formatMessage(messages.testSetDocumentCount, { count: t.fileCount }) }
      : { value: t.id, label: t.name, disabled: true, description: intl.formatMessage(messages.testSetUnavailable, { status: t.status }) },
  );
  const pickedOption = testSetOptions.find((o) => o.value === pickedId) ?? null;

  const selected = collectionProps.selectedItems ?? [];
  const selectedCount = selected.length;
  const unlabeled = useMemo(() => selected.filter((d) => !hasGroundTruth(d)).map((d) => d.objectKey), [selected]);
  const unlabeledCount = unlabeled.length;
  const listedUnlabeled = unlabeled.slice(0, MAX_LISTED);
  const unlistedUnlabeled = unlabeledCount - listedUnlabeled.length;
  const losesLabels = !!target && target.fileCount > 0 && target.labelState !== 'unlabeled' && unlabeledCount > 0;
  const targetName = target?.name ?? testSet?.name ?? '';

  const handleSubmit = async () => {
    if (!targetId || selectedCount === 0) return;
    setSubmitting(true);
    setError('');
    try {
      const response = await client.graphql({
        query: addDocumentsToTestSetByKey,
        variables: { testSetId: targetId, objectKeys: selected.map((d) => d.objectKey) },
      });
      const updated = response.data?.addDocumentsToTestSetByKey;
      onSubmitted({
        kind: 'documents',
        message:
          unlabeledCount === 0
            ? intl.formatMessage(messages.submitted, { count: selectedCount, name: targetName })
            : intl.formatMessage(messages.submittedUnlabeled, { count: selectedCount, name: targetName, unlabeledCount }),
        testSet: {
          id: targetId,
          status: 'UPDATING',
          ...(updated?.fileCount != null ? { fileCount: updated.fileCount } : {}),
        },
      });
    } catch (err) {
      logger.error('Add processed documents failed', err);
      setError(getErrorMessage(err, intl));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      size="large"
      header={isPicking ? intl.formatMessage(messages.pickerHeader) : intl.formatMessage(messages.title, { name: targetName })}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={submitting}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            <Button variant="primary" onClick={handleSubmit} loading={submitting} disabled={selectedCount === 0 || !targetId || submitting}>
              {selectedCount === 0
                ? intl.formatMessage(messages.addDocuments)
                : intl.formatMessage(messages.addCount, { count: selectedCount })}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {error ? (
          <Alert type="error" dismissible onDismiss={() => setError('')}>
            {error}
          </Alert>
        ) : null}
        {isPicking ? <Box>{intl.formatMessage(messages.pickerIntro)}</Box> : <Box>{intl.formatMessage(messages.fixedIntro)}</Box>}
        {isPicking ? (
          <FormField label={intl.formatMessage(messages.testSetLabel)} description={intl.formatMessage(messages.testSetDescription)}>
            <Select
              selectedOption={pickedOption}
              onChange={({ detail }) => setPickedId(detail.selectedOption.value ?? null)}
              options={testSetOptions}
              placeholder={intl.formatMessage(messages.testSetPlaceholder)}
              statusType={testSetsError ? 'error' : testSets === null ? 'loading' : 'finished'}
              loadingText={intl.formatMessage(messages.testSetsLoading)}
              errorText={testSetsError ? intl.formatMessage(messages.testSetsLoadError, { error: testSetsError }) : undefined}
              empty={intl.formatMessage(messages.testSetsEmpty)}
              disabled={submitting}
            />
          </FormField>
        ) : null}
        {notCompletedCount > 0 ? (
          <Alert type="info" header={intl.formatMessage(messages.notCompletedHeader, { count: notCompletedCount })}>
            {intl.formatMessage(messages.notCompletedBody)}
          </Alert>
        ) : null}
        {loadError ? <Alert type="error">{intl.formatMessage(messages.loadError, { error: loadError })}</Alert> : null}
        {tokenRefused ? (
          <ListRestartAlert
            restarting={loading}
            onRestart={() => {
              setDocuments(initialDocuments);
              void fetchPage(null);
            }}
          />
        ) : null}
        <Table
          {...collectionProps}
          items={items}
          columnDefinitions={columns}
          selectionType="multi"
          trackBy="objectKey"
          variant="embedded"
          loading={loading && documents.length === 0}
          loadingText={intl.formatMessage(messages.loadingDocuments)}
          ariaLabels={{
            selectionGroupLabel: intl.formatMessage(messages.selectionGroup),
            allItemsSelectionLabel: () => intl.formatMessage(messages.selectAll),
            itemSelectionLabel: (_, item) => intl.formatMessage(messages.selectItem, { key: item.objectKey }),
          }}
          header={
            <Header
              counter={
                selectedCount > 0
                  ? `(${formatNumber(selectedCount)}/${formatNumber(documents.length)})`
                  : `(${formatNumber(documents.length)})`
              }
              actions={
                nextToken ? (
                  <Button onClick={() => void fetchPage(nextToken)} loading={loading}>
                    {intl.formatMessage(messages.loadOlder)}
                  </Button>
                ) : undefined
              }
            >
              {preselected !== undefined ? intl.formatMessage(messages.selectedHeader) : intl.formatMessage(messages.completedHeader)}
            </Header>
          }
          filter={
            <TextFilter
              {...filterProps}
              filteringPlaceholder={intl.formatMessage(messages.findPlaceholder)}
              filteringAriaLabel={intl.formatMessage(messages.findAriaLabel)}
              countText={intl.formatMessage(messages.matchCount, { count: filteredItemsCount ?? 0 })}
            />
          }
          pagination={<Pagination {...paginationProps} />}
        />
        {unlabeledCount > 0 ? (
          <Alert
            type={losesLabels ? 'warning' : 'info'}
            header={
              losesLabels
                ? intl.formatMessage(messages.willReadUnlabeled, { name: targetName })
                : intl.formatMessage(messages.someUnlabeled, { unlabeledCount, selectedCount })
            }
          >
            <SpaceBetween size="xxs">
              {losesLabels && target ? (
                <Box>
                  {intl.formatMessage(messages.losesLabelsBody, {
                    labelState: LABEL_STATE_MESSAGES[target.labelState]
                      ? intl.formatMessage(LABEL_STATE_MESSAGES[target.labelState])
                      : target.labelState,
                    unlabeledCount,
                    selectedCount,
                  })}
                </Box>
              ) : (
                <Box>{intl.formatMessage(messages.addedUnlabeledBody, { count: unlabeledCount })}</Box>
              )}
              <Box variant="small">{intl.formatMessage(messages.withoutGroundTruth)}</Box>
              <Box>
                <ul aria-label={intl.formatMessage(messages.withoutGroundTruthList)} style={{ margin: 0 }}>
                  {listedUnlabeled.map((key) => (
                    <li key={key}>{key}</li>
                  ))}
                  {unlistedUnlabeled > 0 ? <li>{intl.formatMessage(messages.andMore, { count: unlistedUnlabeled })}</li> : null}
                </ul>
              </Box>
            </SpaceBetween>
          </Alert>
        ) : null}
      </SpaceBetween>
    </Modal>
  );
};

export default AddProcessedDocumentsModal;
