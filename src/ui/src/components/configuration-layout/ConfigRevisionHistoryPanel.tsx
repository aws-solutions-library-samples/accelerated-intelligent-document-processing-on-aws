// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  ButtonDropdown,
  FormField,
  Header,
  Input,
  Modal,
  SpaceBetween,
  StatusIndicator,
  Table,
  Textarea,
} from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';
import useConfigProfileRevisions, { ConfigProfileRevision } from '../../hooks/use-config-profile-revisions';
import useUserRole from '../../hooks/use-user-role';
import ConfigurationComparison from './ConfigurationComparison';
import ResizableModal from '../common/ResizableModal';
import UnrecordedChangesAlert from '../common/UnrecordedChangesAlert';
import { formatDateTime, formatFixed, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

interface ConfigRevisionHistoryPanelProps {
  /** Configuration Profile whose history is shown. */
  profileName: string;
  visible: boolean;
  onDismiss: () => void;
  /** Called after a restore so the parent can reload the open configuration. */
  onRestored?: (newRevision: number) => void;
  /**
   * The profile is `default` or stack-managed, which only an Admin may write, so a
   * restore is offered to Admins only. The server refuses it to anyone else.
   */
  adminOnly?: boolean;
}

type Revision = { readonly revision: string };
type Strong = { readonly strong: MessageTag };

const messages = defineMessages<{
  tooltipCurrent: NoMessageValues;
  tooltipDiffers: NoMessageValues;
  tooltipPinned: NoMessageValues;
  tooltipLabeled: NoMessageValues;
  sizeBytes: { readonly size: number };
  sizeKilobytes: { readonly size: string };
  sizeMegabytes: { readonly size: string };
  header: { readonly profile: string };
  close: NoMessageValues;
  loading: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  tableDescription: NoMessageValues;
  refresh: NoMessageValues;
  compare: { readonly count: number };
  tableHeader: NoMessageValues;
  columnRevision: NoMessageValues;
  badgeCurrent: NoMessageValues;
  badgeDiffers: NoMessageValues;
  badgePinned: NoMessageValues;
  columnSaved: NoMessageValues;
  columnBy: NoMessageValues;
  columnNotes: NoMessageValues;
  columnSize: NoMessageValues;
  columnActions: NoMessageValues;
  actionsAriaLabel: Revision;
  restoreItem: NoMessageValues;
  alreadyCurrent: NoMessageValues;
  noPermission: NoMessageValues;
  editLabel: NoMessageValues;
  addLabel: NoMessageValues;
  deleteItem: NoMessageValues;
  cannotDeleteCurrent: NoMessageValues;
  deleteAdminOnly: NoMessageValues;
  compareHeader: { readonly from: string; readonly to: string; readonly profile: string };
  compareHeaderFallback: NoMessageValues;
  loadingBoth: NoMessageValues;
  restoreHeader: NoMessageValues;
  cancel: NoMessageValues;
  restore: NoMessageValues;
  restoreInfo: Revision;
  restoreQuestion: Revision & Strong & { readonly profile: string };
  deleteHeader: NoMessageValues;
  delete: NoMessageValues;
  deleteWarning: NoMessageValues;
  deleteQuestion: Revision & Strong & { readonly profile: string };
  labelHeader: Revision;
  save: NoMessageValues;
  labelInfo: NoMessageValues;
  labelField: NoMessageValues;
  labelDescription: NoMessageValues;
  labelPlaceholder: NoMessageValues;
  notesField: NoMessageValues;
  notesDescription: NoMessageValues;
}>({
  tooltipCurrent: {
    id: 'configuration.revisionHistory.tooltipCurrent',
    defaultMessage: 'Current: the revision new documents processed with this profile run.',
    description: 'Configuration revisions dialog: hover text of the Current badge on a revision.',
  },
  tooltipDiffers: {
    id: 'configuration.revisionHistory.tooltipDiffers',
    defaultMessage:
      'The profile was changed after this revision was recorded, without recording a new one. New documents still run this revision, not the configuration shown in the editor.',
    description: 'Configuration revisions dialog: hover text of the "Differs from profile" badge on the current revision.',
  },
  tooltipPinned: {
    id: 'configuration.revisionHistory.tooltipPinned',
    defaultMessage:
      'Pinned by a test run — exempt from the revision limit, but its stored configuration still expires after DataRetentionInDays.',
    description:
      'Configuration revisions dialog: hover text of the Pinned badge on a revision a test run uses. DataRetentionInDays is a stack parameter name; keep it as is.',
  },
  tooltipLabeled: {
    id: 'configuration.revisionHistory.tooltipLabeled',
    defaultMessage: 'Labeled — exempt from the revision limit, but its stored configuration still expires after DataRetentionInDays.',
    description:
      "Configuration revisions dialog: hover text of a revision's label badge. DataRetentionInDays is a stack parameter name; keep it as is.",
  },
  sizeBytes: {
    id: 'configuration.revisionHistory.sizeBytes',
    defaultMessage: '{size} B',
    description: "Configuration revisions dialog, Size column: a revision's stored size in bytes. {size} is the number.",
  },
  sizeKilobytes: {
    id: 'configuration.revisionHistory.sizeKilobytes',
    defaultMessage: '{size} KB',
    description: "Configuration revisions dialog, Size column: a revision's stored size in kilobytes. {size} is the formatted number.",
  },
  sizeMegabytes: {
    id: 'configuration.revisionHistory.sizeMegabytes',
    defaultMessage: '{size} MB',
    description: "Configuration revisions dialog, Size column: a revision's stored size in megabytes. {size} is the formatted number.",
  },
  header: {
    id: 'configuration.revisionHistory.header',
    defaultMessage: 'Configuration revisions — {profile}',
    description: 'Header of the revision history dialog of a configuration profile. {profile} is the profile name.',
  },
  close: {
    id: 'configuration.revisionHistory.close',
    defaultMessage: 'Close',
    description: 'Button that closes the configuration revisions dialog, or the revision comparison over it.',
  },
  loading: {
    id: 'configuration.revisionHistory.loading',
    defaultMessage: 'Loading configuration revisions...',
    description: "Configuration revisions dialog: shown while a profile's revisions load.",
  },
  emptyTitle: {
    id: 'configuration.revisionHistory.emptyTitle',
    defaultMessage: 'No revisions yet',
    description: 'Configuration revisions dialog: title shown when the profile has no revisions recorded.',
  },
  emptyBody: {
    id: 'configuration.revisionHistory.emptyBody',
    defaultMessage: "A revision is recorded each time this profile's configuration is saved.",
    description: 'Configuration revisions dialog: text under "No revisions yet".',
  },
  tableDescription: {
    id: 'configuration.revisionHistory.tableDescription',
    defaultMessage:
      'Every save records an immutable revision. Compare any two, restore an earlier one, or label a revision to keep it beyond the revision limit (a label does not stop it expiring after DataRetentionInDays).',
    description:
      'Configuration revisions dialog: description under the table heading. DataRetentionInDays is a stack parameter name; keep it as is.',
  },
  refresh: {
    id: 'configuration.revisionHistory.refresh',
    defaultMessage: 'Refresh',
    description: "Configuration revisions dialog: button that reloads the profile's revisions.",
  },
  compare: {
    id: 'configuration.revisionHistory.compare',
    defaultMessage: 'Compare revisions ({count})',
    description:
      'Configuration revisions dialog: button that compares the two selected revisions of this profile. {count} is the number of revisions selected (0 to 2).',
  },
  tableHeader: {
    id: 'configuration.revisionHistory.tableHeader',
    defaultMessage: 'Configuration revisions',
    description: 'Configuration revisions dialog: heading of the table of revisions.',
  },
  columnRevision: {
    id: 'configuration.revisionHistory.columnRevision',
    defaultMessage: 'Revision',
    description: 'Configuration revisions dialog: column header for the revision number (r1, r2...) and its badges.',
  },
  badgeCurrent: {
    id: 'configuration.revisionHistory.badgeCurrent',
    defaultMessage: 'Current',
    description: 'Configuration revisions dialog: badge on the revision new documents run (la révision, feminine).',
  },
  badgeDiffers: {
    id: 'configuration.revisionHistory.badgeDiffers',
    defaultMessage: 'Differs from profile',
    description:
      'Configuration revisions dialog: badge on the current revision when the profile was changed afterwards without recording a new revision.',
  },
  badgePinned: {
    id: 'configuration.revisionHistory.badgePinned',
    defaultMessage: 'Pinned',
    description: 'Configuration revisions dialog: badge on a revision a test run uses (la révision, feminine).',
  },
  columnSaved: {
    id: 'configuration.revisionHistory.columnSaved',
    defaultMessage: 'Saved',
    description: 'Configuration revisions dialog: column header for the date and time the revision was saved.',
  },
  columnBy: {
    id: 'configuration.revisionHistory.columnBy',
    defaultMessage: 'By',
    description: 'Configuration revisions dialog: column header for the user who saved the revision.',
  },
  columnNotes: {
    id: 'configuration.revisionHistory.columnNotes',
    defaultMessage: 'Notes',
    description: "Configuration revisions dialog: column header for the revision's notes.",
  },
  columnSize: {
    id: 'configuration.revisionHistory.columnSize',
    defaultMessage: 'Size',
    description: "Configuration revisions dialog: column header for the revision's stored size.",
  },
  columnActions: {
    id: 'configuration.revisionHistory.columnActions',
    defaultMessage: 'Actions',
    description: "Configuration revisions dialog: column header for each revision's actions menu.",
  },
  actionsAriaLabel: {
    id: 'configuration.revisionHistory.actionsAriaLabel',
    defaultMessage: 'Actions for revision r{revision}',
    description: "Configuration revisions dialog: screen-reader label of one revision's actions menu. {revision} is the revision number.",
  },
  restoreItem: {
    id: 'configuration.revisionHistory.restoreItem',
    defaultMessage: 'Restore this revision',
    description: "Configuration revisions dialog: item of a revision's actions menu.",
  },
  alreadyCurrent: {
    id: 'configuration.revisionHistory.alreadyCurrent',
    defaultMessage: 'This is already the current configuration',
    description: 'Configuration revisions dialog: why "Restore this revision" is disabled on the current revision.',
  },
  noPermission: {
    id: 'configuration.revisionHistory.noPermission',
    defaultMessage: 'You do not have permission to change this configuration',
    description: "Configuration revisions dialog: why a revision's restore or label action is disabled for the user's role.",
  },
  editLabel: {
    id: 'configuration.revisionHistory.editLabel',
    defaultMessage: 'Edit label',
    description: "Configuration revisions dialog: item of a revision's actions menu when the revision has a label.",
  },
  addLabel: {
    id: 'configuration.revisionHistory.addLabel',
    defaultMessage: 'Add label',
    description: "Configuration revisions dialog: item of a revision's actions menu when the revision has no label.",
  },
  deleteItem: {
    id: 'configuration.revisionHistory.deleteItem',
    defaultMessage: 'Delete revision',
    description: "Configuration revisions dialog: item of a revision's actions menu.",
  },
  cannotDeleteCurrent: {
    id: 'configuration.revisionHistory.cannotDeleteCurrent',
    defaultMessage: 'Cannot delete the current configuration',
    description: 'Configuration revisions dialog: why "Delete revision" is disabled on the current revision.',
  },
  deleteAdminOnly: {
    id: 'configuration.revisionHistory.deleteAdminOnly',
    defaultMessage: 'Deleting a revision is an Admin-only operation',
    description: 'Configuration revisions dialog: why "Delete revision" is disabled for a user who is not an Admin. Admin is a role name.',
  },
  compareHeader: {
    id: 'configuration.revisionHistory.compareHeader',
    defaultMessage: 'Compare {from} → {to} — {profile}',
    description:
      'Header of the dialog comparing two revisions of a profile. {from} and {to} are the revisions (r3, r5), older first; {profile} is the profile name.',
  },
  compareHeaderFallback: {
    id: 'configuration.revisionHistory.compareHeaderFallback',
    defaultMessage: 'Compare revisions',
    description: 'Header of the dialog comparing two revisions of a profile, while they load.',
  },
  loadingBoth: {
    id: 'configuration.revisionHistory.loadingBoth',
    defaultMessage: 'Loading both revisions...',
    description: 'Revision comparison dialog: shown while the two revisions load.',
  },
  restoreHeader: {
    id: 'configuration.revisionHistory.restoreHeader',
    defaultMessage: 'Restore revision',
    description: 'Header of the dialog that confirms restoring a revision of a configuration profile.',
  },
  cancel: {
    id: 'configuration.revisionHistory.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes a restore, delete or label dialog of the configuration revisions without changes.',
  },
  restore: {
    id: 'configuration.revisionHistory.restore',
    defaultMessage: 'Restore',
    description: 'Button of the restore confirmation dialog that restores the revision.',
  },
  restoreInfo: {
    id: 'configuration.revisionHistory.restoreInfo',
    defaultMessage:
      'Restoring saves r{revision} as a new revision — the configuration being replaced stays in this history and can be restored again.',
    description: 'Restore confirmation dialog: information note. {revision} is the number of the revision being restored.',
  },
  restoreQuestion: {
    id: 'configuration.revisionHistory.restoreQuestion',
    defaultMessage: 'Restore <strong>r{revision}</strong> as the current configuration of <strong>{profile}</strong>?',
    description:
      'Restore confirmation dialog: the question. {revision} is the revision number and {profile} the profile name, each shown in bold.',
  },
  deleteHeader: {
    id: 'configuration.revisionHistory.deleteHeader',
    defaultMessage: 'Delete revision',
    description: 'Header of the dialog that confirms deleting a revision of a configuration profile.',
  },
  delete: {
    id: 'configuration.revisionHistory.delete',
    defaultMessage: 'Delete',
    description: 'Button of the delete confirmation dialog that deletes the revision.',
  },
  deleteWarning: {
    id: 'configuration.revisionHistory.deleteWarning',
    defaultMessage:
      'This permanently deletes the stored configuration for this revision. It cannot be undone, and any test run that scored against it will no longer be reproducible.',
    description: 'Delete confirmation dialog of a configuration revision: warning.',
  },
  deleteQuestion: {
    id: 'configuration.revisionHistory.deleteQuestion',
    defaultMessage: 'Delete <strong>r{revision}</strong> of <strong>{profile}</strong>?',
    description:
      'Delete confirmation dialog of a configuration revision: the question. {revision} is the revision number and {profile} the profile name, each shown in bold.',
  },
  labelHeader: {
    id: 'configuration.revisionHistory.labelHeader',
    defaultMessage: 'Label r{revision}',
    description:
      'Header of the dialog that sets the label and notes of a revision. {revision} is the revision number. "Label" is a verb here.',
  },
  save: {
    id: 'configuration.revisionHistory.save',
    defaultMessage: 'Save',
    description: "Button of the label dialog that saves the revision's label and notes.",
  },
  labelInfo: {
    id: 'configuration.revisionHistory.labelInfo',
    defaultMessage:
      'A labeled revision is exempt from the revision limit, but its stored configuration still expires after DataRetentionInDays.',
    description:
      'Label dialog of a configuration revision: information note. DataRetentionInDays is a stack parameter name; keep it as is.',
  },
  labelField: {
    id: 'configuration.revisionHistory.labelField',
    defaultMessage: 'Label',
    description: 'Label dialog of a configuration revision: label of the label field (a noun).',
  },
  labelDescription: {
    id: 'configuration.revisionHistory.labelDescription',
    defaultMessage: 'Short marker shown in the history, e.g. “known good”.',
    description: 'Label dialog of a configuration revision: hint under the Label field. “known good” is an example label.',
  },
  labelPlaceholder: {
    id: 'configuration.revisionHistory.labelPlaceholder',
    defaultMessage: 'known good',
    description:
      'Label dialog of a configuration revision: placeholder of the Label field, an example label meaning a configuration that worked.',
  },
  notesField: {
    id: 'configuration.revisionHistory.notesField',
    defaultMessage: 'Notes',
    description: 'Label dialog of a configuration revision: label of the notes field.',
  },
  notesDescription: {
    id: 'configuration.revisionHistory.notesDescription',
    defaultMessage: 'Optional detail about what changed in this revision.',
    description: 'Label dialog of a configuration revision: hint under the Notes field.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

const formatSize = (bytes: number | null | undefined, locale: Locale, intl: IntlShape): string => {
  if (!bytes) return '-';
  if (bytes < 1024) return intl.formatMessage(messages.sizeBytes, { size: bytes });
  if (bytes < 1024 * 1024) return intl.formatMessage(messages.sizeKilobytes, { size: formatFixed(bytes / 1024, locale, 1) });
  return intl.formatMessage(messages.sizeMegabytes, { size: formatFixed(bytes / (1024 * 1024), locale, 1) });
};

const formatWhen = (iso: string | null | undefined, locale: Locale): string => (iso ? formatDateTime(new Date(iso), locale) : '-');

/**
 * Revision history for one Configuration Profile.
 *
 * Every save cuts a revision, so this is where a user recovers the previous
 * configuration — the reason an in-place save is safe. Restore is forward-only:
 * it saves the chosen revision as a NEW revision rather than rewriting history.
 */
const ConfigRevisionHistoryPanel = ({
  profileName,
  visible,
  onDismiss,
  onRestored,
  adminOnly = false,
}: ConfigRevisionHistoryPanelProps): React.JSX.Element => {
  const { isAdmin, canWrite } = useUserRole();
  const intl = useIntl();
  const { locale } = useFormatters();
  const {
    revisions,
    profileMatchesPublished,
    loading,
    error,
    setError,
    loadRevisions,
    fetchRevisionConfig,
    restoreRevision,
    labelRevision,
    deleteRevision,
  } = useConfigProfileRevisions();

  const [selected, setSelected] = useState<ConfigProfileRevision[]>([]);
  const [compareConfigs, setCompareConfigs] = useState<Record<string, unknown> | null>(null);
  const [comparing, setComparing] = useState(false);
  const [busyRevision, setBusyRevision] = useState<number | null>(null);

  const [restoreTarget, setRestoreTarget] = useState<ConfigProfileRevision | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ConfigProfileRevision | null>(null);
  const [labelTarget, setLabelTarget] = useState<ConfigProfileRevision | null>(null);
  const [labelValue, setLabelValue] = useState('');
  const [notesValue, setNotesValue] = useState('');

  useEffect(() => {
    if (visible && profileName) {
      setSelected([]);
      setCompareConfigs(null);
      loadRevisions(profileName);
    }
  }, [visible, profileName, loadRevisions]);

  const handleCompare = useCallback(async () => {
    if (selected.length !== 2) return;
    // Compare oldest → newest so the left column is the earlier revision.
    const [a, b] = [...selected].sort((x, y) => x.revision - y.revision);
    setComparing(true);
    setCompareConfigs(null);
    const [configA, configB] = await Promise.all([
      fetchRevisionConfig(profileName, a.revision),
      fetchRevisionConfig(profileName, b.revision),
    ]);
    setComparing(false);
    if (configA && configB) {
      setCompareConfigs({ [`r${a.revision}`]: configA, [`r${b.revision}`]: configB });
    }
  }, [selected, profileName, fetchRevisionConfig]);

  const handleRestore = async () => {
    if (!restoreTarget) return;
    setBusyRevision(restoreTarget.revision);
    const newRevision = await restoreRevision(profileName, restoreTarget.revision);
    setBusyRevision(null);
    setRestoreTarget(null);
    if (newRevision !== null) {
      setSelected([]);
      setCompareConfigs(null);
      onRestored?.(newRevision);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setBusyRevision(deleteTarget.revision);
    await deleteRevision(profileName, deleteTarget.revision);
    setBusyRevision(null);
    setDeleteTarget(null);
    setSelected([]);
  };

  const handleLabelSave = async () => {
    if (!labelTarget) return;
    setBusyRevision(labelTarget.revision);
    await labelRevision(profileName, labelTarget.revision, labelValue, notesValue);
    setBusyRevision(null);
    setLabelTarget(null);
  };

  const compareVersionKeys = compareConfigs ? Object.keys(compareConfigs) : [];

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      size="max"
      header={intl.formatMessage(messages.header, { profile: profileName })}
      footer={
        <Box float="right">
          <Button variant="primary" onClick={onDismiss}>
            <FormattedMessage {...messages.close} />
          </Button>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {error && (
          <Alert type="error" dismissible onDismiss={() => setError(null)}>
            {error}
          </Alert>
        )}
        <UnrecordedChangesAlert
          profileName={profileName}
          publishedRevision={revisions.find((r) => r.published)?.revision}
          profileMatchesPublished={profileMatchesPublished}
        />

        <Table
          variant="embedded"
          loading={loading}
          loadingText={intl.formatMessage(messages.loading)}
          selectionType="multi"
          selectedItems={selected}
          onSelectionChange={({ detail }) => {
            // Cap at two: comparison is pairwise.
            setSelected((detail.selectedItems as ConfigProfileRevision[]).slice(-2));
          }}
          trackBy="revision"
          items={revisions}
          empty={
            <Box textAlign="center" color="inherit">
              <b>
                <FormattedMessage {...messages.emptyTitle} />
              </b>
              <Box variant="p" color="inherit">
                <FormattedMessage {...messages.emptyBody} />
              </Box>
            </Box>
          }
          header={
            <Header
              variant="h3"
              counter={revisions.length ? `(${revisions.length})` : undefined}
              description={intl.formatMessage(messages.tableDescription)}
              actions={
                <SpaceBetween direction="horizontal" size="xs">
                  <Button iconName="refresh" onClick={() => loadRevisions(profileName)} loading={loading}>
                    <FormattedMessage {...messages.refresh} />
                  </Button>
                  <Button variant="primary" disabled={selected.length !== 2} loading={comparing} onClick={handleCompare}>
                    <FormattedMessage {...messages.compare} values={{ count: selected.length }} />
                  </Button>
                </SpaceBetween>
              }
            >
              <FormattedMessage {...messages.tableHeader} />
            </Header>
          }
          columnDefinitions={[
            {
              id: 'revision',
              header: intl.formatMessage(messages.columnRevision),
              cell: (item: ConfigProfileRevision) => (
                <SpaceBetween direction="horizontal" size="xxs">
                  <Box fontWeight={item.published ? 'bold' : 'normal'}>r{item.revision}</Box>
                  {item.published && (
                    <span title={intl.formatMessage(messages.tooltipCurrent)}>
                      <Badge color="green">
                        <FormattedMessage {...messages.badgeCurrent} />
                      </Badge>
                    </span>
                  )}
                  {item.published && profileMatchesPublished === false && (
                    <span title={intl.formatMessage(messages.tooltipDiffers)}>
                      <Badge color="red">
                        <FormattedMessage {...messages.badgeDiffers} />
                      </Badge>
                    </span>
                  )}
                  {item.pinned && (
                    <span title={intl.formatMessage(messages.tooltipPinned)}>
                      <Badge color="blue">
                        <FormattedMessage {...messages.badgePinned} />
                      </Badge>
                    </span>
                  )}
                  {item.label && (
                    <span title={intl.formatMessage(messages.tooltipLabeled)}>
                      <Badge color="grey">{item.label}</Badge>
                    </span>
                  )}
                </SpaceBetween>
              ),
            },
            {
              id: 'createdAt',
              header: intl.formatMessage(messages.columnSaved),
              cell: (item: ConfigProfileRevision) => formatWhen(item.createdAt, locale),
            },
            {
              id: 'createdBy',
              header: intl.formatMessage(messages.columnBy),
              cell: (item: ConfigProfileRevision) => item.createdBy || '-',
            },
            {
              id: 'notes',
              header: intl.formatMessage(messages.columnNotes),
              cell: (item: ConfigProfileRevision) => item.notes || '-',
            },
            {
              id: 'size',
              header: intl.formatMessage(messages.columnSize),
              cell: (item: ConfigProfileRevision) => formatSize(item.sizeBytes, locale, intl),
            },
            {
              id: 'actions',
              header: intl.formatMessage(messages.columnActions),
              cell: (item: ConfigProfileRevision) => (
                <ButtonDropdown
                  variant="inline-icon"
                  expandToViewport
                  loading={busyRevision === item.revision}
                  ariaLabel={intl.formatMessage(messages.actionsAriaLabel, { revision: String(item.revision) })}
                  items={[
                    {
                      id: 'restore',
                      text: intl.formatMessage(messages.restoreItem),
                      disabled: !canWrite || (adminOnly && !isAdmin) || !!item.published,
                      disabledReason: item.published
                        ? intl.formatMessage(messages.alreadyCurrent)
                        : intl.formatMessage(messages.noPermission),
                    },
                    {
                      id: 'label',
                      text: intl.formatMessage(item.label ? messages.editLabel : messages.addLabel),
                      disabled: !canWrite,
                      disabledReason: intl.formatMessage(messages.noPermission),
                    },
                    {
                      id: 'delete',
                      text: intl.formatMessage(messages.deleteItem),
                      disabled: !isAdmin || !!item.published,
                      disabledReason: item.published
                        ? intl.formatMessage(messages.cannotDeleteCurrent)
                        : intl.formatMessage(messages.deleteAdminOnly),
                    },
                  ]}
                  onItemClick={({ detail }) => {
                    if (detail.id === 'restore') setRestoreTarget(item);
                    if (detail.id === 'delete') setDeleteTarget(item);
                    if (detail.id === 'label') {
                      setLabelValue(item.label || '');
                      setNotesValue(item.notes || '');
                      setLabelTarget(item);
                    }
                  }}
                />
              ),
            },
          ]}
        />
      </SpaceBetween>

      {/* Comparison in its own modal: with a long history the diff would
          otherwise sit below a table the user has to scroll past to reach it. */}
      <ResizableModal
        visible={comparing || compareConfigs !== null}
        onDismiss={() => setCompareConfigs(null)}
        header={
          compareVersionKeys.length === 2
            ? intl.formatMessage(messages.compareHeader, { from: compareVersionKeys[0], to: compareVersionKeys[1], profile: profileName })
            : intl.formatMessage(messages.compareHeaderFallback)
        }
        footer={
          <Box float="right">
            <Button variant="primary" onClick={() => setCompareConfigs(null)}>
              <FormattedMessage {...messages.close} />
            </Button>
          </Box>
        }
      >
        {comparing && (
          <StatusIndicator type="loading">
            <FormattedMessage {...messages.loadingBoth} />
          </StatusIndicator>
        )}
        {!comparing && compareConfigs && compareVersionKeys.length === 2 && (
          <ConfigurationComparison versions={compareVersionKeys} configs={compareConfigs} />
        )}
      </ResizableModal>

      {/* Restore confirmation */}
      <Modal
        visible={restoreTarget !== null}
        onDismiss={() => setRestoreTarget(null)}
        header={intl.formatMessage(messages.restoreHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setRestoreTarget(null)} disabled={busyRevision !== null}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={handleRestore} loading={busyRevision !== null}>
                <FormattedMessage {...messages.restore} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Alert type="info">
            <FormattedMessage {...messages.restoreInfo} values={{ revision: String(restoreTarget?.revision ?? '') }} />
          </Alert>
          <Box>
            <FormattedMessage
              {...messages.restoreQuestion}
              values={{ revision: String(restoreTarget?.revision ?? ''), profile: profileName, strong }}
            />
          </Box>
        </SpaceBetween>
      </Modal>

      {/* Delete confirmation */}
      <Modal
        visible={deleteTarget !== null}
        onDismiss={() => setDeleteTarget(null)}
        header={intl.formatMessage(messages.deleteHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setDeleteTarget(null)} disabled={busyRevision !== null}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={handleDelete} loading={busyRevision !== null}>
                <FormattedMessage {...messages.delete} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Alert type="warning">
            <FormattedMessage {...messages.deleteWarning} />
          </Alert>
          <Box>
            <FormattedMessage
              {...messages.deleteQuestion}
              values={{ revision: String(deleteTarget?.revision ?? ''), profile: profileName, strong }}
            />
          </Box>
        </SpaceBetween>
      </Modal>

      {/* Label editor */}
      <Modal
        visible={labelTarget !== null}
        onDismiss={() => setLabelTarget(null)}
        header={intl.formatMessage(messages.labelHeader, { revision: String(labelTarget?.revision ?? '') })}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setLabelTarget(null)} disabled={busyRevision !== null}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={handleLabelSave} loading={busyRevision !== null}>
                <FormattedMessage {...messages.save} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          <Alert type="info">
            <FormattedMessage {...messages.labelInfo} />
          </Alert>
          <FormField label={intl.formatMessage(messages.labelField)} description={intl.formatMessage(messages.labelDescription)}>
            <Input
              value={labelValue}
              onChange={({ detail }) => setLabelValue(detail.value)}
              placeholder={intl.formatMessage(messages.labelPlaceholder)}
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.notesField)} description={intl.formatMessage(messages.notesDescription)}>
            <Textarea value={notesValue} onChange={({ detail }) => setNotesValue(detail.value)} rows={3} />
          </FormField>
        </SpaceBetween>
      </Modal>
    </Modal>
  );
};

export default ConfigRevisionHistoryPanel;
