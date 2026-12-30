// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * GenerateDraftLabelsModal — choose what to label, and with which configuration profile.
 *
 * Documents carrying authored ground truth (uploaded or generated) are listed but
 * not selectable, because the server refuses to overwrite them. Prior machine
 * drafts are selectable: replacing a draft is the point of re-running.
 */

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  FormField,
  Header,
  Modal,
  Select,
  SpaceBetween,
  Pagination,
  Spinner,
  Table,
} from '@cloudscape-design/components';
import ConfigRevisionSelector from '../common/ConfigRevisionSelector';
import useUserRole from '../../hooks/use-user-role';
import { mayWriteProfile } from '../discovery/writableProfiles';
import type { ConfigVersion } from './utils/configVersionUtils';
import type { SelectProps } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import { getConfigVersions, getTestSetDocuments } from '../../graphql/generated';
import { isRefusedPageToken } from '../../hooks/utils/graphql-error';
import ListRestartAlert from '../common/ListRestartAlert';
import { renderConfidence, renderLabelSource } from './TestSetDetail';
import type { TestSetDocumentItem } from './TestSetDetail';
import { useFormatters } from '../../i18n/format';

const client = generateClient();
const logger = new ConsoleLogger('GenerateDraftLabelsModal');

const ACTIVE_CONFIG = '__active__';

const messages = defineMessages<{
  activeConfiguration: NoMessageValues;
  activeDescription: NoMessageValues;
  loadFailed: NoMessageValues;
  headerDescription: { readonly testSetId: string; readonly count: number };
  header: NoMessageValues;
  cancel: NoMessageValues;
  nothingToLabel: NoMessageValues;
  labelEveryDocument: NoMessageValues;
  labelCount: { readonly count: number };
  intro: NoMessageValues;
  allLabeledHeader: NoMessageValues;
  allLabeledBody: NoMessageValues;
  replaceHeader: { readonly count: number };
  replaceBody: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  loadingProfiles: NoMessageValues;
  revisionDescription: NoMessageValues;
  documentsToLabel: NoMessageValues;
  extractAllInSet: { readonly total: number };
  extractAll: { readonly count: number };
  extractAllSkipping: { readonly count: number; readonly skipped: number };
  partialNote: NoMessageValues;
  selected: { readonly count: number };
  selectedAcrossPages: { readonly count: number };
  loadingDocuments: NoMessageValues;
  noDocuments: NoMessageValues;
  columnDocument: NoMessageValues;
  columnExtractionLabels: NoMessageValues;
  columnConfidence: NoMessageValues;
  notReplaceable: NoMessageValues;
  willBeReplaced: NoMessageValues;
  loadingProfilesBelow: NoMessageValues;
}>({
  activeConfiguration: {
    id: 'testStudio.generateDraftLabels.activeConfiguration',
    defaultMessage: 'Active configuration',
    description:
      'First option of the Configuration profile list of the Generate draft labels dialog: label with whichever configuration profile is active.',
  },
  activeDescription: {
    id: 'testStudio.generateDraftLabels.activeDescription',
    defaultMessage: 'active',
    description:
      'Generate draft labels dialog, Configuration profile list: note under the name of the profile that is currently active. Lowercase, one word.',
  },
  loadFailed: {
    id: 'testStudio.generateDraftLabels.loadFailed',
    defaultMessage: 'Could not load documents. Close and reopen the dialog to retry.',
    description: 'Error in the Generate draft labels dialog when the documents to choose from could not be loaded.',
  },
  headerDescription: {
    id: 'testStudio.generateDraftLabels.headerDescription',
    defaultMessage: '{testSetId} · {count, plural, one {# document} other {# documents}}',
    description: "Under the Generate draft labels dialog's header: the test set's name, {testSetId}, and its number of documents, {count}.",
  },
  header: {
    id: 'testStudio.generateDraftLabels.header',
    defaultMessage: 'Generate draft labels',
    description: "Header of the dialog, opened from a test set's page, that drafts labels for its documents with a configuration.",
  },
  cancel: {
    id: 'testStudio.generateDraftLabels.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Generate draft labels dialog: closes it without labeling. Short.',
  },
  nothingToLabel: {
    id: 'testStudio.generateDraftLabels.nothingToLabel',
    defaultMessage: 'Nothing to label',
    description: 'Disabled confirm button of the Generate draft labels dialog when no chosen document can be labeled. Short.',
  },
  labelEveryDocument: {
    id: 'testStudio.generateDraftLabels.labelEveryDocument',
    defaultMessage: 'Label every document that needs it',
    description:
      'Confirm button of the Generate draft labels dialog when every document of a set larger than one page is chosen; the server counts them. Short.',
  },
  labelCount: {
    id: 'testStudio.generateDraftLabels.labelCount',
    defaultMessage: 'Label {count, plural, one {# document} other {# documents}}',
    description: 'Confirm button of the Generate draft labels dialog. {count} is how many documents will be labeled. Short.',
  },
  intro: {
    id: 'testStudio.generateDraftLabels.intro',
    defaultMessage:
      "Generated labels are written to this set's ground truth immediately, as draft labels to review. Its current labels are preserved in the set's published version.",
    description: 'First paragraph of the Generate draft labels dialog: where the drafted labels go.',
  },
  allLabeledHeader: {
    id: 'testStudio.generateDraftLabels.allLabeledHeader',
    defaultMessage: 'Every document already has ground truth',
    description: 'Header of the notice in the Generate draft labels dialog when no document of the set needs labels.',
  },
  allLabeledBody: {
    id: 'testStudio.generateDraftLabels.allLabeledBody',
    defaultMessage: 'There is nothing to draft-label. Run a test to score the pipeline against this set instead.',
    description: 'Body of the notice in the Generate draft labels dialog when no document of the set needs labels.',
  },
  replaceHeader: {
    id: 'testStudio.generateDraftLabels.replaceHeader',
    defaultMessage:
      '{count, plural, one {# document will have its draft labels replaced} other {# documents will have their draft labels replaced}}',
    description:
      'Header of the warning in the Generate draft labels dialog: {count} of the chosen documents already have machine-drafted labels.',
  },
  replaceBody: {
    id: 'testStudio.generateDraftLabels.replaceBody',
    defaultMessage:
      'These already carry machine-drafted labels. Re-labeling overwrites them — useful for correcting a config mistake, but any draft you have not reviewed yet will be discarded. Human-reviewed and uploaded ground truth is never replaced.',
    description: 'Body of the warning in the Generate draft labels dialog about replacing earlier drafts.',
  },
  profileLabel: {
    id: 'testStudio.generateDraftLabels.profileLabel',
    defaultMessage: 'Configuration profile',
    description: 'Label of the Generate draft labels dialog field that picks the configuration profile to label with.',
  },
  profileDescription: {
    id: 'testStudio.generateDraftLabels.profileDescription',
    defaultMessage:
      'Which configuration to label with. Pick a different profile to compare, or to redo a run that used the wrong settings.',
    description: 'Help under the Configuration profile field of the Generate draft labels dialog.',
  },
  loadingProfiles: {
    id: 'testStudio.generateDraftLabels.loadingProfiles',
    defaultMessage: 'Loading configuration profiles',
    description: 'Shown in the Configuration profile list of the Generate draft labels dialog while the profiles load.',
  },
  revisionDescription: {
    id: 'testStudio.generateDraftLabels.revisionDescription',
    defaultMessage:
      'Defaults to the profile’s current configuration. Labels record which revision drafted them, so a later save cannot change what they were drafted with.',
    description:
      'Help under the revision field of the Generate draft labels dialog, which picks a saved revision of the configuration profile.',
  },
  documentsToLabel: {
    id: 'testStudio.generateDraftLabels.documentsToLabel',
    defaultMessage: 'Documents to label',
    description: 'Label of the Generate draft labels dialog field that chooses the documents.',
  },
  extractAllInSet: {
    id: 'testStudio.generateDraftLabels.extractAllInSet',
    defaultMessage: 'Extract labels for every document in the set that needs them (of {total, number})',
    description:
      "Checkbox of the Generate draft labels dialog for a set larger than one page: label all documents that need it, out of the set's {total}.",
  },
  extractAll: {
    id: 'testStudio.generateDraftLabels.extractAll',
    defaultMessage: 'Extract labels for every document that needs them ({count, number})',
    description: 'Checkbox of the Generate draft labels dialog: label all {count} documents that need it.',
  },
  extractAllSkipping: {
    id: 'testStudio.generateDraftLabels.extractAllSkipping',
    defaultMessage:
      'Extract labels for every document that needs them ({count, number}) — skipping {skipped, number} with existing ground truth',
    description:
      'Checkbox of the Generate draft labels dialog: label all {count} documents that need it, leaving out {skipped} that already have ground truth.',
  },
  partialNote: {
    id: 'testStudio.generateDraftLabels.partialNote',
    defaultMessage:
      'Documents already carrying reviewed or uploaded ground truth are skipped. The exact number is counted server-side when the job starts, and reported on the progress banner.',
    description: 'Note under the label-every-document checkbox of the Generate draft labels dialog, for a set larger than one page.',
  },
  selected: {
    id: 'testStudio.generateDraftLabels.selected',
    defaultMessage: '{count, plural, one {# document} other {# documents}} selected. Paging keeps your selection.',
    description: 'Generate draft labels dialog, above the document table: {count} documents are chosen.',
  },
  selectedAcrossPages: {
    id: 'testStudio.generateDraftLabels.selectedAcrossPages',
    defaultMessage: '{count, plural, one {# document} other {# documents}} selected across all pages. Paging keeps your selection.',
    description:
      'Generate draft labels dialog, above the document table of a set larger than one page: {count} documents are chosen, on any page.',
  },
  loadingDocuments: {
    id: 'testStudio.generateDraftLabels.loadingDocuments',
    defaultMessage: 'Loading documents',
    description: "Shown in the Generate draft labels dialog's document table while its documents load.",
  },
  noDocuments: {
    id: 'testStudio.generateDraftLabels.noDocuments',
    defaultMessage: 'No documents.',
    description: "Empty state of the Generate draft labels dialog's document table.",
  },
  columnDocument: {
    id: 'testStudio.generateDraftLabels.columnDocument',
    defaultMessage: 'Document',
    description: "Column header of the Generate draft labels dialog's document table: the document's name. Tight.",
  },
  columnExtractionLabels: {
    id: 'testStudio.generateDraftLabels.columnExtractionLabels',
    defaultMessage: 'Extraction labels',
    description: "Column header of the Generate draft labels dialog's document table: where the document's labels came from. Tight.",
  },
  columnConfidence: {
    id: 'testStudio.generateDraftLabels.columnConfidence',
    defaultMessage: 'Confidence',
    description: "Column header of the Generate draft labels dialog's document table: the document's lowest confidence. Tight.",
  },
  notReplaceable: {
    id: 'testStudio.generateDraftLabels.notReplaceable',
    defaultMessage: 'Ground truth — not replaceable',
    description:
      "Generate draft labels dialog's document table, last column: the document's ground truth is uploaded or reviewed, so it cannot be chosen.",
  },
  willBeReplaced: {
    id: 'testStudio.generateDraftLabels.willBeReplaced',
    defaultMessage: 'Will be replaced',
    description: "Generate draft labels dialog's document table, last column: the document's machine draft will be replaced. Short.",
  },
  loadingProfilesBelow: {
    id: 'testStudio.generateDraftLabels.loadingProfilesBelow',
    defaultMessage: 'Loading configuration profiles…',
    description: 'Shown beside a spinner at the foot of the Generate draft labels dialog while the configuration profiles load.',
  },
});

/**
 * Documents per page inside this dialog.
 *
 * Deliberately its own paging rather than borrowing the caller's page: which
 * documents you can *choose* should not depend on where the list behind the
 * dialog happens to be scrolled to. Before this, picking a specific document
 * meant it had to already be on the caller's page — document 75 of 100 was
 * simply unreachable.
 */
const MODAL_PAGE_SIZE = 50;

/** Ground truth the server will not overwrite, so it must not be selectable. */
const isProtected = (doc: TestSetDocumentItem): boolean => Boolean(doc.labelSource) && doc.labelSource !== 'draft-machine';

interface Props {
  visible: boolean;
  testSetId: string;
  /**
   * Documents in the whole set, from the server — used for the header count and
   * to decide whether paging is needed. The dialog fetches its own pages, so it
   * deliberately does NOT take the caller's page: what you can select must not
   * depend on where the list behind the dialog is scrolled to.
   */
  setTotalCount?: number | null;
  onDismiss: () => void;
  onSubmit: (configVersion: string | undefined, objectKeys: string[] | undefined, configRevision?: number) => void;
  submitting?: boolean;
}

const GenerateDraftLabelsModal = ({ visible, testSetId, setTotalCount, onDismiss, onSubmit, submitting }: Props): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  // null = the profile's current configuration.
  const [configRevision, setConfigRevision] = useState<number | null>(null);
  // The chosen option, by value: the label shown is the listed option's own, worded when the list renders.
  const [configVersion, setConfigVersion] = useState<SelectProps.Option>({ value: ACTIVE_CONFIG });
  // The listed profiles as read, made into options when the list renders; `null` until the first read ends.
  const [profileChoices, setProfileChoices] = useState<{ name: string; isActive: boolean; description?: string }[] | null>(null);
  // The listed profiles, for whether the user may write the one selected.
  const [profiles, setProfiles] = useState<ConfigVersion[]>([]);
  const { isAdmin } = useUserRole();
  const [loadingVersions, setLoadingVersions] = useState(false);
  // Selection is keyed by objectKey and kept OUTSIDE the current page, so paging
  // does not silently drop what was already ticked. A Cloudscape Table only knows
  // about the items it is given, so if this lived in the page it would look like
  // the user had deselected everything the moment they turned the page.
  const [selectedByKey, setSelectedByKey] = useState<Map<string, TestSetDocumentItem>>(new Map());
  const [selectAll, setSelectAll] = useState(true);

  // The dialog's own page of documents.
  const [pageDocs, setPageDocs] = useState<TestSetDocumentItem[]>([]);
  const [pageTokens, setPageTokens] = useState<(string | null)[]>([null]);
  const [pageIndex, setPageIndex] = useState(1);
  const [loadingDocs, setLoadingDocs] = useState(false);
  const [docsFailed, setDocsFailed] = useState(false);
  // The server refused the token for the page asked for (BAD_CURSOR, e.g. one more
  // than an hour old): the documents shown stay, and the list can be loaded again
  // from its first page.
  const [tokenRefused, setTokenRefused] = useState(false);

  const selected = useMemo(() => [...selectedByKey.values()], [selectedByKey]);
  // Only the current page can be shown as ticked; the rest of the selection is
  // still counted and still submitted.
  const selectedOnPage = useMemo(() => pageDocs.filter((d) => selectedByKey.has(d.objectKey)), [pageDocs, selectedByKey]);
  const pageLabelable = useMemo(() => pageDocs.filter((d) => !isProtected(d)), [pageDocs]);
  const protectedOnPage = pageDocs.length - pageLabelable.length;
  // True when the dialog is showing part of the set, so no count derived from the
  // page describes what select-all will actually do.
  const isPartialView = typeof setTotalCount === 'number' && setTotalCount > pageDocs.length;
  // S3 continuation tokens are SEQUENTIAL: page 5's token only exists once pages
  // 1-4 have been fetched. So offer one page ahead and no arbitrary jumps —
  // ceil(total / pageSize) would let a user click page 5 and be shown page 1's
  // documents labelled as page 5. Same idiom as the list behind this dialog.
  const hasMorePages = Boolean(pageTokens[pageIndex]);
  // Must track what will actually be submitted: in select-all mode the selection
  // is empty, so keying the replace-warning on it would hide the warning.
  const targeted = selectAll ? pageLabelable : selected;
  const redoCount = useMemo(() => targeted.filter((d) => d.labelSource === 'draft-machine').length, [targeted]);

  const fetchDocPage = useCallback(
    async (index: number, tokens: (string | null)[]) => {
      setLoadingDocs(true);
      setDocsFailed(false);
      try {
        const response = await client.graphql({
          query: getTestSetDocuments,
          variables: { testSetId, limit: MODAL_PAGE_SIZE, nextToken: tokens[index - 1] ?? undefined },
        });
        const page = response.data?.getTestSetDocuments;
        setPageDocs((page?.documents ?? []) as TestSetDocumentItem[]);
        setTokenRefused(false);
        setPageTokens((prev) => {
          const next = [...prev];
          next[index] = page?.nextToken ?? null;
          return next;
        });
      } catch (err) {
        if (tokens[index - 1] && isRefusedPageToken(err)) {
          setTokenRefused(true);
          setPageTokens([null]);
          setPageIndex(1);
        } else {
          logger.error('Could not load documents for selection:', err);
          setDocsFailed(true);
        }
      } finally {
        setLoadingDocs(false);
      }
    },
    [testSetId],
  );

  const loadVersions = useCallback(async () => {
    setLoadingVersions(true);
    try {
      const response = await client.graphql({ query: getConfigVersions });
      const versions = response.data?.getConfigVersions?.versions ?? [];
      setProfiles(
        versions
          .filter((v): v is NonNullable<typeof v> => Boolean(v?.versionName))
          .map((v) => ({ versionName: v.versionName, adminOnlyWrite: v.adminOnlyWrite })),
      );
      setProfileChoices(
        versions
          .filter((v): v is NonNullable<typeof v> => Boolean(v?.versionName))
          .map((v) => ({ name: v.versionName as string, isActive: Boolean(v.isActive), description: v.description ?? undefined })),
      );
    } catch (err) {
      logger.error('Could not load configuration profiles:', err);
      setProfileChoices([]);
    } finally {
      setLoadingVersions(false);
    }
  }, []);

  useEffect(() => {
    if (!visible) return;
    loadVersions();
    setSelectAll(true);
    setSelectedByKey(new Map());
    // Always start at page 1: the dialog's paging is its own, so it must not
    // inherit whatever page the list behind it was on.
    setPageTokens([null]);
    setPageIndex(1);
    setPageDocs([]);
    fetchDocPage(1, [null]);
  }, [visible, loadVersions, fetchDocPage]);

  const effectiveKeys = selectAll ? undefined : selected.map((d) => d.objectKey);
  // In select-all mode the SERVER decides the scope, so a count from this page
  // cannot disable the button: on a 100-document set whose first page happens to
  // be entirely protected, pageLabelable.length is 0 and the button read "Nothing
  // to label" while documents 51-100 still needed labels — the same page-vs-set
  // confusion this dialog exists to fix.
  const targetCount = selectAll ? (isPartialView ? (setTotalCount ?? pageLabelable.length) : pageLabelable.length) : selected.length;
  // Option.value is `string | undefined`, so the type guard is required: a
  // non-string reaching the API pins the run to a bogus configuration profile.
  const rawConfigVersion = configVersion.value;
  const selectedConfigVersion = typeof rawConfigVersion === 'string' && rawConfigVersion !== ACTIVE_CONFIG ? rawConfigVersion : undefined;
  const versionOptions: SelectProps.Option[] =
    profileChoices === null
      ? []
      : [
          { label: intl.formatMessage(messages.activeConfiguration), value: ACTIVE_CONFIG },
          ...profileChoices.map((p) => ({
            label: p.name,
            value: p.name,
            description: p.isActive ? intl.formatMessage(messages.activeDescription) : p.description,
          })),
        ];
  // The chosen option as listed, so its label follows the language; before the list is read, the active configuration.
  const activeOption = { label: intl.formatMessage(messages.activeConfiguration), value: ACTIVE_CONFIG };
  const selectedOption =
    versionOptions.find((o) => o.value === configVersion.value) ?? (configVersion.value === ACTIVE_CONFIG ? activeOption : configVersion);

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      size="large"
      header={
        <Header
          variant="h2"
          description={intl.formatMessage(messages.headerDescription, { testSetId, count: setTotalCount ?? pageDocs.length })}
        >
          <FormattedMessage {...messages.header} />
        </Header>
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button
              variant="primary"
              loading={submitting}
              disabled={targetCount === 0}
              onClick={() => onSubmit(selectedConfigVersion, effectiveKeys, configRevision ?? undefined)}
            >
              {targetCount === 0 ? (
                <FormattedMessage {...messages.nothingToLabel} />
              ) : selectAll && isPartialView ? (
                <FormattedMessage {...messages.labelEveryDocument} />
              ) : (
                <FormattedMessage {...messages.labelCount} values={{ count: targetCount }} />
              )}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="l">
        <Box>
          <FormattedMessage {...messages.intro} />
        </Box>
        {pageLabelable.length === 0 && !loadingDocs && !isPartialView && (
          <Alert type="info" header={<FormattedMessage {...messages.allLabeledHeader} />}>
            <FormattedMessage {...messages.allLabeledBody} />
          </Alert>
        )}

        {redoCount > 0 && (
          <Alert type="warning" header={<FormattedMessage {...messages.replaceHeader} values={{ count: redoCount }} />}>
            <FormattedMessage {...messages.replaceBody} />
          </Alert>
        )}

        <FormField
          label={<FormattedMessage {...messages.profileLabel} />}
          description={<FormattedMessage {...messages.profileDescription} />}
        >
          <Select
            selectedOption={selectedOption}
            onChange={({ detail }) => setConfigVersion(detail.selectedOption)}
            options={versionOptions}
            loadingText={intl.formatMessage(messages.loadingProfiles)}
            statusType={loadingVersions ? 'loading' : 'finished'}
            filteringType="auto"
          />
        </FormField>

        <ConfigRevisionSelector
          profileName={selectedConfigVersion}
          value={configRevision}
          onChange={setConfigRevision}
          // Another revision of a profile the user may not write is Admin-only to
          // run (ConfigurationManager.revision_run_refusal), so it is not offered.
          currentOnly={
            !mayWriteProfile(
              profiles.find((v) => v.versionName === selectedConfigVersion),
              isAdmin,
            )
          }
          description={intl.formatMessage(messages.revisionDescription)}
        />

        <FormField label={<FormattedMessage {...messages.documentsToLabel} />}>
          <SpaceBetween size="s">
            {/* The count is shown only when this page IS the set. Otherwise the
                server decides the scope — select-all sends no object keys and it
                walks the whole set — so a number from the page would be wrong in
                the one direction that matters: too small. */}
            <Checkbox checked={selectAll} onChange={({ detail }) => setSelectAll(detail.checked)}>
              {isPartialView ? (
                <FormattedMessage {...messages.extractAllInSet} values={{ total: setTotalCount ?? 0 }} />
              ) : protectedOnPage > 0 ? (
                <FormattedMessage {...messages.extractAllSkipping} values={{ count: pageLabelable.length, skipped: protectedOnPage }} />
              ) : (
                <FormattedMessage {...messages.extractAll} values={{ count: pageLabelable.length }} />
              )}
            </Checkbox>
            {selectAll && isPartialView && (
              <Box variant="small" color="text-body-secondary">
                <FormattedMessage {...messages.partialNote} />
              </Box>
            )}

            {!selectAll && docsFailed && (
              <Alert type="error">
                <FormattedMessage {...messages.loadFailed} />
              </Alert>
            )}
            {!selectAll && tokenRefused && (
              <ListRestartAlert
                restarting={loadingDocs}
                onRestart={() => {
                  setTokenRefused(false);
                  setPageTokens([null]);
                  setPageIndex(1);
                  fetchDocPage(1, [null]);
                }}
              />
            )}

            {!selectAll && selected.length > 0 && (
              <Box variant="small" color="text-body-secondary">
                <FormattedMessage
                  {...(isPartialView ? messages.selectedAcrossPages : messages.selected)}
                  values={{ count: selected.length }}
                />
              </Box>
            )}

            {!selectAll && (
              <Table
                variant="embedded"
                items={pageDocs}
                loading={loadingDocs}
                loadingText={intl.formatMessage(messages.loadingDocuments)}
                trackBy="objectKey"
                selectionType="multi"
                selectedItems={selectedOnPage}
                onSelectionChange={({ detail }) => {
                  // Merge, never replace: the event reports only THIS page's
                  // ticks, so assigning it would wipe every selection made on
                  // another page.
                  const nowSelected = new Set(
                    (detail.selectedItems as TestSetDocumentItem[]).filter((d) => !isProtected(d)).map((d) => d.objectKey),
                  );
                  setSelectedByKey((prev) => {
                    const next = new Map(prev);
                    pageDocs.forEach((doc) => {
                      if (nowSelected.has(doc.objectKey)) next.set(doc.objectKey, doc);
                      else next.delete(doc.objectKey);
                    });
                    return next;
                  });
                }}
                isItemDisabled={isProtected}
                empty={
                  <Box textAlign="center">
                    <FormattedMessage {...messages.noDocuments} />
                  </Box>
                }
                pagination={
                  hasMorePages || pageIndex > 1 ? (
                    <Pagination
                      currentPageIndex={pageIndex}
                      pagesCount={hasMorePages ? pageIndex + 1 : pageIndex}
                      openEnd={hasMorePages}
                      disabled={loadingDocs || tokenRefused}
                      onChange={({ detail }) => {
                        setPageIndex(detail.currentPageIndex);
                        fetchDocPage(detail.currentPageIndex, pageTokens);
                      }}
                    />
                  ) : undefined
                }
                columnDefinitions={[
                  {
                    id: 'name',
                    header: intl.formatMessage(messages.columnDocument),
                    cell: (item: TestSetDocumentItem) => item.objectKey,
                  },
                  {
                    id: 'labels',
                    header: intl.formatMessage(messages.columnExtractionLabels),
                    cell: (item: TestSetDocumentItem) => renderLabelSource(item.labelSource),
                  },
                  {
                    id: 'confidence',
                    header: intl.formatMessage(messages.columnConfidence),
                    cell: (item: TestSetDocumentItem) => renderConfidence(item.minConfidence, item.confidenceThreshold, locale),
                  },
                  {
                    id: 'note',
                    header: '',
                    cell: (item: TestSetDocumentItem) =>
                      isProtected(item) ? (
                        <Box fontSize="body-s" color="text-body-secondary">
                          <FormattedMessage {...messages.notReplaceable} />
                        </Box>
                      ) : item.labelSource === 'draft-machine' ? (
                        <Box fontSize="body-s" color="text-status-warning">
                          <FormattedMessage {...messages.willBeReplaced} />
                        </Box>
                      ) : (
                        ''
                      ),
                  },
                ]}
              />
            )}
          </SpaceBetween>
        </FormField>

        {loadingVersions && (
          <Box textAlign="center">
            <Spinner /> <FormattedMessage {...messages.loadingProfilesBelow} />
          </Box>
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default GenerateDraftLabelsModal;
