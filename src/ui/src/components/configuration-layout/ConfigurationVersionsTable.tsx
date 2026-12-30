// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useMemo } from 'react';
import {
  Table,
  Box,
  SpaceBetween,
  Link,
  Button,
  Header,
  Pagination,
  TextFilter,
  Alert,
  Badge,
  SegmentedControl,
  CollectionPreferences,
  Modal,
} from '@cloudscape-design/components';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { compareByShownText } from '../../i18n/collate';
import { useFormatters } from '../../i18n/format';
import { configurationProfileHref } from '../../routes/constants';

interface ConfigVersion {
  versionName: string;
  isActive?: boolean;
  createdAt?: string;
  updatedAt?: string;
  description?: string;
  managed?: boolean;
  /** Highest revision cut for this profile (null before revision history). */
  latestRevision?: number | null;
  /** Revision the profile's current configuration reflects. */
  publishedRevision?: number | null;
}

interface ConfigurationVersionsTableProps {
  versions?: ConfigVersion[];
  loading?: boolean;
  selectedVersionsForCompare?: string[];
  onVersionSelectForCompare?: (versionName: string, selected: boolean) => void;
  onCompareVersions?: () => void;
  onActivateVersion?: (versionName: string) => void;
  onDeleteVersions?: (versionNames: string[]) => void;
  onImportAsNewVersion?: () => void;
  /**
   * Open the "create a profile as a copy of an existing one" modal. Offered when
   * set: an Admin, an Author with no scope and an Author scoped by pattern may
   * create a profile (see `useProfileCreateAbility`).
   */
  onCreateProfile?: () => void;
  /** Why Create profile is offered but disabled (an Author scoped to exact names). */
  createProfileDisabledReason?: string;
  /** Open the revision history for one profile. */
  onShowHistory?: (versionName: string) => void;
  isAdmin?: boolean;
  /** Offer Activate: the caller may activate a profile (Admin or Author, as the API admits). */
  canActivate?: boolean;
  /** Offer Delete Selected: the caller may delete a profile (Admin only, as the API admits). */
  canDelete?: boolean;
}

type TypeFilter = 'all' | 'managed' | 'custom';

type Count = { readonly count: number };
type Profile = { readonly profile: string };

const messages = defineMessages<{
  tooltipManaged: NoMessageValues;
  tooltipCustom: NoMessageValues;
  tooltipActive: NoMessageValues;
  pageSizeOption: Count;
  columnName: NoMessageValues;
  columnType: NoMessageValues;
  columnDescription: NoMessageValues;
  columnCreated: NoMessageValues;
  columnUpdated: NoMessageValues;
  columnHistory: NoMessageValues;
  badgeManaged: NoMessageValues;
  badgeCustom: NoMessageValues;
  badgeActive: NoMessageValues;
  historyAriaLabel: Profile;
  revisionCount: Count;
  historyButton: NoMessageValues;
  noMatchTitle: NoMessageValues;
  noMatchBody: NoMessageValues;
  deleteErrorHeader: NoMessageValues;
  loading: NoMessageValues;
  selectionGroupLabel: NoMessageValues;
  selectAll: NoMessageValues;
  selectProfile: Profile;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  header: Count;
  compare: Count;
  activate: NoMessageValues;
  import: NoMessageValues;
  cannotDeleteActive: { readonly profiles: string };
  cannotDeleteManaged: { readonly profiles: string };
  deleteSelected: Count;
  createProfile: NoMessageValues;
  searchPlaceholder: NoMessageValues;
  filterAll: Count;
  filterManaged: Count;
  filterCustom: Count;
  preferencesTitle: NoMessageValues;
  preferencesConfirm: NoMessageValues;
  cancel: NoMessageValues;
  pageSize: NoMessageValues;
  visibleColumns: NoMessageValues;
  profileProperties: NoMessageValues;
  wrapLines: NoMessageValues;
  wrapLinesDescription: NoMessageValues;
  deleteHeader: NoMessageValues;
  delete: NoMessageValues;
  deleteOne: Profile;
  deleteMany: Count;
}>({
  tooltipManaged: {
    id: 'configuration.versionsTable.tooltipManaged',
    defaultMessage:
      'Stack-managed: shipped with the solution. A stack update records a new revision of it rather than overwriting silently; not directly editable.',
    description: 'Configuration Profiles table: hover text of the Managed badge in the Type column.',
  },
  tooltipCustom: {
    id: 'configuration.versionsTable.tooltipCustom',
    defaultMessage: 'Custom: a user-created profile you can freely edit, save, and delete.',
    description: 'Configuration Profiles table: hover text of the Custom badge in the Type column.',
  },
  tooltipActive: {
    id: 'configuration.versionsTable.tooltipActive',
    defaultMessage: 'Active: the profile used to process newly uploaded documents.',
    description: 'Configuration Profiles table: hover text of the Active badge in the Type column.',
  },
  pageSizeOption: {
    id: 'configuration.versionsTable.pageSizeOption',
    defaultMessage: '{count, plural, one {# profile} other {# profiles}}',
    description:
      'Configuration Profiles table preferences: one page-size choice. {count} is the number of configuration profiles per page.',
  },
  columnName: {
    id: 'configuration.versionsTable.columnName',
    defaultMessage: 'Profile Name',
    description: 'Configuration Profiles table: column header, and its entry in the visible-columns preference, for the profile name.',
  },
  columnType: {
    id: 'configuration.versionsTable.columnType',
    defaultMessage: 'Type',
    description: 'Configuration Profiles table: column header showing whether a profile is Managed or Custom, and whether it is Active.',
  },
  columnDescription: {
    id: 'configuration.versionsTable.columnDescription',
    defaultMessage: 'Description',
    description: "Configuration Profiles table: column header for the profile's description.",
  },
  columnCreated: {
    id: 'configuration.versionsTable.columnCreated',
    defaultMessage: 'Created',
    description: 'Configuration Profiles table: column header for the date and time the profile was created.',
  },
  columnUpdated: {
    id: 'configuration.versionsTable.columnUpdated',
    defaultMessage: 'Updated',
    description: 'Configuration Profiles table: column header for the date and time the profile was last updated.',
  },
  columnHistory: {
    id: 'configuration.versionsTable.columnHistory',
    defaultMessage: 'History',
    description: "Configuration Profiles table: column header for the link that opens a profile's revision history.",
  },
  badgeManaged: {
    id: 'configuration.versionsTable.badgeManaged',
    defaultMessage: 'Managed',
    description: 'Configuration Profiles table, Type column: badge on a stack-managed configuration profile.',
  },
  badgeCustom: {
    id: 'configuration.versionsTable.badgeCustom',
    defaultMessage: 'Custom',
    description: 'Configuration Profiles table, Type column: badge on a user-created configuration profile.',
  },
  badgeActive: {
    id: 'configuration.versionsTable.badgeActive',
    defaultMessage: 'Active',
    description: 'Configuration Profiles table, Type column: badge on the active configuration profile (masculine: le profil).',
  },
  historyAriaLabel: {
    id: 'configuration.versionsTable.historyAriaLabel',
    defaultMessage: 'Revision history for {profile}',
    description: 'Configuration Profiles table: screen-reader label of the History link of one row. {profile} is the profile name.',
  },
  revisionCount: {
    id: 'configuration.versionsTable.revisionCount',
    defaultMessage: '{count, plural, one {# revision} other {# revisions}}',
    description:
      "Configuration Profiles table, History column: link text opening a profile's revision history. {count} is the number of revisions recorded (1 or more).",
  },
  historyButton: {
    id: 'configuration.versionsTable.historyButton',
    defaultMessage: 'History',
    description:
      'Configuration Profiles table, History column: link text for a profile with no revisions recorded yet; opens its revision history.',
  },
  noMatchTitle: {
    id: 'configuration.versionsTable.noMatchTitle',
    defaultMessage: 'No matches',
    description: 'Configuration Profiles table: title shown when the search matches no profile.',
  },
  noMatchBody: {
    id: 'configuration.versionsTable.noMatchBody',
    defaultMessage: "We can't find a match.",
    description: 'Configuration Profiles table: text under "No matches" when the search matches no profile.',
  },
  deleteErrorHeader: {
    id: 'configuration.versionsTable.deleteErrorHeader',
    defaultMessage: 'Cannot Delete Profile',
    description: 'Configuration Profiles page: header of the error shown when the selected profiles cannot be deleted.',
  },
  loading: {
    id: 'configuration.versionsTable.loading',
    defaultMessage: 'Loading profiles...',
    description: 'Configuration Profiles table: shown while the list of configuration profiles loads.',
  },
  selectionGroupLabel: {
    id: 'configuration.versionsTable.selectionGroupLabel',
    defaultMessage: 'Profile selection',
    description: 'Configuration Profiles table: screen-reader label of the group of row selection checkboxes.',
  },
  selectAll: {
    id: 'configuration.versionsTable.selectAll',
    defaultMessage: 'Select all profiles',
    description: 'Configuration Profiles table: screen-reader label of the checkbox that selects every profile.',
  },
  selectProfile: {
    id: 'configuration.versionsTable.selectProfile',
    defaultMessage: 'Select profile {profile}',
    description: "Configuration Profiles table: screen-reader label of one row's selection checkbox. {profile} is the profile name.",
  },
  emptyTitle: {
    id: 'configuration.versionsTable.emptyTitle',
    defaultMessage: 'No profiles',
    description: 'Configuration Profiles table: title shown when there are no configuration profiles.',
  },
  emptyBody: {
    id: 'configuration.versionsTable.emptyBody',
    defaultMessage: 'No configuration profiles found.',
    description: 'Configuration Profiles table: text under "No profiles" when there are no configuration profiles.',
  },
  header: {
    id: 'configuration.versionsTable.header',
    defaultMessage: 'Configuration Profiles ({count})',
    description: 'Heading of the Configuration Profiles table. {count} is the number of profiles the current filter shows.',
  },
  compare: {
    id: 'configuration.versionsTable.compare',
    defaultMessage: 'Compare profiles ({count})',
    description:
      'Configuration Profiles table: button that compares the selected profiles with each other (not the revisions of one profile). {count} is the number of profiles selected.',
  },
  activate: {
    id: 'configuration.versionsTable.activate',
    defaultMessage: 'Activate',
    description: 'Configuration Profiles table: button that makes the selected profile the active one, used for newly uploaded documents.',
  },
  import: {
    id: 'configuration.versionsTable.import',
    defaultMessage: 'Import',
    description: 'Configuration Profiles table: button that imports a configuration file or library configuration as a new profile.',
  },
  cannotDeleteActive: {
    id: 'configuration.versionsTable.cannotDeleteActive',
    defaultMessage: 'Cannot delete active or default profiles: {profiles}',
    description: 'Configuration Profiles page: delete error. {profiles} is a comma-separated list of the selected profile names refused.',
  },
  cannotDeleteManaged: {
    id: 'configuration.versionsTable.cannotDeleteManaged',
    defaultMessage: 'Cannot delete stack-managed profiles: {profiles}',
    description:
      'Configuration Profiles page: delete error. {profiles} is a comma-separated list of the selected stack-managed profile names.',
  },
  deleteSelected: {
    id: 'configuration.versionsTable.deleteSelected',
    defaultMessage: 'Delete Selected ({count})',
    description: 'Configuration Profiles table: button that deletes the selected profiles. {count} is the number of profiles selected.',
  },
  createProfile: {
    id: 'configuration.versionsTable.createProfile',
    defaultMessage: 'Create profile',
    description: 'Configuration Profiles table: button that opens the dialog creating a new profile as a copy of an existing one.',
  },
  searchPlaceholder: {
    id: 'configuration.versionsTable.searchPlaceholder',
    defaultMessage: 'Search profiles...',
    description: 'Configuration Profiles table: placeholder of the search box.',
  },
  filterAll: {
    id: 'configuration.versionsTable.filterAll',
    defaultMessage: 'All ({count})',
    description: 'Configuration Profiles table: filter choice showing every profile (les profils). {count} is the number of profiles.',
  },
  filterManaged: {
    id: 'configuration.versionsTable.filterManaged',
    defaultMessage: 'Managed ({count})',
    description: 'Configuration Profiles table: filter choice showing only stack-managed profiles (plural). {count} is how many there are.',
  },
  filterCustom: {
    id: 'configuration.versionsTable.filterCustom',
    defaultMessage: 'Custom ({count})',
    description: 'Configuration Profiles table: filter choice showing only user-created profiles (plural). {count} is how many there are.',
  },
  preferencesTitle: {
    id: 'configuration.versionsTable.preferencesTitle',
    defaultMessage: 'Preferences',
    description: 'Title of the Configuration Profiles table preferences dialog.',
  },
  preferencesConfirm: {
    id: 'configuration.versionsTable.preferencesConfirm',
    defaultMessage: 'Confirm',
    description: 'Configuration Profiles table preferences dialog: button that applies the preferences.',
  },
  cancel: {
    id: 'configuration.versionsTable.cancel',
    defaultMessage: 'Cancel',
    description: 'Configuration Profiles table: button that closes the preferences dialog or the delete confirmation without changes.',
  },
  pageSize: {
    id: 'configuration.versionsTable.pageSize',
    defaultMessage: 'Page size',
    description: 'Configuration Profiles table preferences dialog: title of the page-size choice.',
  },
  visibleColumns: {
    id: 'configuration.versionsTable.visibleColumns',
    defaultMessage: 'Visible columns',
    description: 'Configuration Profiles table preferences dialog: title of the column choice.',
  },
  profileProperties: {
    id: 'configuration.versionsTable.profileProperties',
    defaultMessage: 'Profile properties',
    description: 'Configuration Profiles table preferences dialog: heading of the group of columns that can be shown.',
  },
  wrapLines: {
    id: 'configuration.versionsTable.wrapLines',
    defaultMessage: 'Wrap lines',
    description: 'Configuration Profiles table preferences dialog: label of the option that wraps long text in cells.',
  },
  wrapLinesDescription: {
    id: 'configuration.versionsTable.wrapLinesDescription',
    defaultMessage: 'Select to wrap long text in table cells',
    description: 'Configuration Profiles table preferences dialog: explanation under "Wrap lines".',
  },
  deleteHeader: {
    id: 'configuration.versionsTable.deleteHeader',
    defaultMessage: 'Delete configuration profiles',
    description: 'Header of the dialog that confirms deleting the selected configuration profiles.',
  },
  delete: {
    id: 'configuration.versionsTable.delete',
    defaultMessage: 'Delete',
    description: 'Button of the delete confirmation dialog that deletes the selected configuration profiles.',
  },
  deleteOne: {
    id: 'configuration.versionsTable.deleteOne',
    defaultMessage: 'Permanently delete the configuration profile "{profile}" and its revision history? This action cannot be undone.',
    description: 'Delete confirmation dialog, when one configuration profile is selected. {profile} is its name.',
  },
  deleteMany: {
    id: 'configuration.versionsTable.deleteMany',
    defaultMessage: 'Permanently delete these {count} configuration profiles and their revision histories? This action cannot be undone.',
    description:
      'Delete confirmation dialog, when two or more configuration profiles are selected; their names are listed below it. {count} is how many.',
  },
});

const PAGE_SIZES = [5, 10, 20, 50];

const VISIBLE_CONTENT_OPTIONS: { id: string; label: MessageDescriptor; editable?: boolean }[] = [
  { id: 'versionName', label: messages.columnName, editable: false },
  { id: 'type', label: messages.columnType },
  { id: 'description', label: messages.columnDescription },
  { id: 'createdAt', label: messages.columnCreated },
  { id: 'updatedAt', label: messages.columnUpdated },
  { id: 'history', label: messages.columnHistory },
];

const DEFAULT_PREFERENCES = {
  pageSize: 10,
  // Created is available in the preferences gear but off by default: two
  // timestamps cost a whole column for information the Updated column already
  // answers, and the extra column is what squeezed the others into wrapping.
  visibleContent: ['versionName', 'type', 'description', 'updatedAt', 'history'],
  wrapLines: false,
};

const ConfigurationVersionsTable = ({
  versions = [],
  loading = false,
  selectedVersionsForCompare = [],
  onVersionSelectForCompare,
  onCompareVersions,
  onActivateVersion,
  onDeleteVersions,
  onImportAsNewVersion,
  onCreateProfile,
  onShowHistory,
  isAdmin = false,
  createProfileDisabledReason,
  canActivate = false,
  canDelete = false,
}: ConfigurationVersionsTableProps): React.JSX.Element => {
  const intl = useIntl();
  const { formatDateTime } = useFormatters();
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [typeFilter, setTypeFilter] = useState<TypeFilter>('all');
  const [preferences, setPreferences] = useState(DEFAULT_PREFERENCES);
  // Versions confirmed for deletion (drives the confirmation modal).
  const [pendingDeleteVersions, setPendingDeleteVersions] = useState<string[] | null>(null);

  // Helper: treat both managed flag and 'default' version as managed
  const isVersionManaged = (v: ConfigVersion): boolean => v.managed === true || v.versionName === 'default';

  // Filter versions by type (managed/custom) before passing to useCollection
  const filteredByType = useMemo(() => {
    if (typeFilter === 'all') return versions;
    if (typeFilter === 'managed') return versions.filter((v) => isVersionManaged(v));
    return versions.filter((v) => !isVersionManaged(v));
  }, [versions, typeFilter]);

  // Compute type counts for the segmented control labels
  const managedCount = useMemo(() => versions.filter((v) => isVersionManaged(v)).length, [versions]);
  const customCount = useMemo(() => versions.filter((v) => !isVersionManaged(v)).length, [versions]);

  const allColumnDefinitions = [
    {
      id: 'versionName',
      header: intl.formatMessage(messages.columnName),
      cell: (item: ConfigVersion) => (
        <Box color={item.isActive ? 'text-status-success' : 'inherit'}>
          {/* A real link, so the profile's page opens in a new tab on a modifier-click. */}
          <Link href={configurationProfileHref(item.versionName)}>{item.versionName}</Link>
        </Box>
      ),
      sortingField: 'versionName',
    },
    {
      id: 'type',
      header: intl.formatMessage(messages.columnType),
      cell: (item: ConfigVersion) => (
        <SpaceBetween direction="horizontal" size="xxs">
          {isVersionManaged(item) ? (
            <span title={intl.formatMessage(messages.tooltipManaged)}>
              <Badge color="blue">
                <FormattedMessage {...messages.badgeManaged} />
              </Badge>
            </span>
          ) : (
            <span title={intl.formatMessage(messages.tooltipCustom)}>
              <Badge color="grey">
                <FormattedMessage {...messages.badgeCustom} />
              </Badge>
            </span>
          )}
          {item.isActive && (
            <span title={intl.formatMessage(messages.tooltipActive)}>
              <Badge color="green">
                <FormattedMessage {...messages.badgeActive} />
              </Badge>
            </span>
          )}
        </SpaceBetween>
      ),
      // By the badge as it reads (Managed or Custom), in the UI's language.
      sortingComparator: compareByShownText(
        (item: ConfigVersion) => intl.formatMessage(isVersionManaged(item) ? messages.badgeManaged : messages.badgeCustom),
        intl.locale,
      ),
      width: 150,
    },
    {
      id: 'description',
      header: intl.formatMessage(messages.columnDescription),
      cell: (item: ConfigVersion) => item.description || '-',
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(messages.columnCreated),
      cell: (item: ConfigVersion) => (item.createdAt ? formatDateTime(new Date(item.createdAt)) : '-'),
      sortingField: 'createdAt',
      // 226 rather than 200: the French (Canada) date (`2026-12-28 23 h 58 min 58 s`) is 184 px
      // wide at the default 14 px font (Noto Sans digits are 8 px each, so every date is the
      // same width) and the cell adds 19 px of padding on each side, so 200 cut it off at
      // `05 h 38 min ...`. 184 + 38 = 222, plus 4 px to spare for a font with wider letters.
      // The Korean date (`2026. 12. 28. 오후 11:58:58`, 171 px) and the English one
      // (`12/28/2026, 11:58:58 PM`, 162 px) fit in it too. Before that, 200 rather than 180: the
      // Korean date was cut off at 180 by 5 px.
      width: 226,
    },
    {
      id: 'updatedAt',
      header: intl.formatMessage(messages.columnUpdated),
      cell: (item: ConfigVersion) => (item.updatedAt ? formatDateTime(new Date(item.updatedAt)) : '-'),
      sortingField: 'updatedAt',
      // 226, as for `createdAt` above.
      width: 226,
    },
    {
      id: 'history',
      header: intl.formatMessage(messages.columnHistory),
      cell: (item: ConfigVersion) => (
        <Button
          variant="inline-link"
          iconName="undo"
          onClick={() => onShowHistory?.(item.versionName)}
          ariaLabel={intl.formatMessage(messages.historyAriaLabel, { profile: item.versionName })}
        >
          {item.latestRevision
            ? intl.formatMessage(messages.revisionCount, { count: item.latestRevision })
            : intl.formatMessage(messages.historyButton)}
        </Button>
      ),
      width: 130,
    },
  ];

  // Filter column definitions based on visible content preferences.
  // (Row selection is handled by the Table's native selectionType, not a column.)
  const columnDefinitions = allColumnDefinitions.filter((col) => preferences.visibleContent.includes(col.id));

  // Map the parent's selectedVersionsForCompare (names) to the item objects the
  // Cloudscape Table expects for controlled multi-selection.
  const selectedItems = useMemo(
    () => filteredByType.filter((v) => selectedVersionsForCompare.includes(v.versionName)),
    [filteredByType, selectedVersionsForCompare],
  );

  const { items, collectionProps, paginationProps, filteredItemsCount, filterProps } = useLocaleCollection(filteredByType, {
    pagination: { pageSize: preferences.pageSize },
    sorting: {
      defaultState: {
        sortingColumn: allColumnDefinitions.find((col) => col.id === 'updatedAt')!,
        isDescending: true,
      },
    },
    filtering: {
      empty: (
        <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
          <SpaceBetween size="m">
            <b>
              <FormattedMessage {...messages.noMatchTitle} />
            </b>
            <Box variant="p" color="inherit">
              <FormattedMessage {...messages.noMatchBody} />
            </Box>
          </SpaceBetween>
        </Box>
      ),
      noMatch: (
        <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
          <SpaceBetween size="m">
            <b>
              <FormattedMessage {...messages.noMatchTitle} />
            </b>
            <Box variant="p" color="inherit">
              <FormattedMessage {...messages.noMatchBody} />
            </Box>
          </SpaceBetween>
        </Box>
      ),
    },
  });

  return (
    <SpaceBetween size="s">
      {deleteError && (
        <Alert type="error" dismissible onDismiss={() => setDeleteError(null)} header={intl.formatMessage(messages.deleteErrorHeader)}>
          {deleteError}
        </Alert>
      )}
      <Table
        {...collectionProps}
        columnDefinitions={columnDefinitions}
        items={items}
        loading={loading}
        loadingText={intl.formatMessage(messages.loading)}
        resizableColumns
        stripedRows
        // The profile table sits ABOVE the configuration editor, so its vertical
        // footprint is what pushes the thing you came to edit off-screen.
        contentDensity="compact"
        selectionType="multi"
        selectedItems={selectedItems}
        onSelectionChange={({ detail }) => {
          const newNames = detail.selectedItems.map((v) => v.versionName);
          // Diff against current selection and emit per-item toggles so the
          // parent's existing handler contract is preserved.
          filteredByType.forEach((v) => {
            const wasSelected = selectedVersionsForCompare.includes(v.versionName);
            const isSelected = newNames.includes(v.versionName);
            if (wasSelected !== isSelected) {
              onVersionSelectForCompare?.(v.versionName, isSelected);
            }
          });
        }}
        trackBy="versionName"
        ariaLabels={{
          selectionGroupLabel: intl.formatMessage(messages.selectionGroupLabel),
          allItemsSelectionLabel: () => intl.formatMessage(messages.selectAll),
          itemSelectionLabel: (_sel, item) => intl.formatMessage(messages.selectProfile, { profile: item.versionName }),
        }}
        wrapLines={preferences.wrapLines}
        empty={
          <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
            <SpaceBetween size="m">
              <b>
                <FormattedMessage {...messages.emptyTitle} />
              </b>
              <Box variant="p" color="inherit">
                <FormattedMessage {...messages.emptyBody} />
              </Box>
            </SpaceBetween>
          </Box>
        }
        header={
          <SpaceBetween size="s">
            <Header variant="h1">
              <FormattedMessage {...messages.header} values={{ count: filteredItemsCount ?? 0 }} />
            </Header>
            {/* Action buttons row */}
            <SpaceBetween direction="horizontal" size="xs">
              {/* "profiles" is explicit because the revision-history panel has its
                  own Compare button that compares WITHIN one profile. Two
                  identically-labelled compare actions on different axes is the
                  ambiguity this feature exists to remove. */}
              <Button onClick={onCompareVersions} disabled={selectedVersionsForCompare.length < 2}>
                <FormattedMessage {...messages.compare} values={{ count: selectedVersionsForCompare.length }} />
              </Button>
              {canActivate && (
                <Button
                  onClick={() => onActivateVersion?.(selectedVersionsForCompare[0])}
                  disabled={
                    selectedVersionsForCompare.length !== 1 ||
                    versions.find((v) => v.versionName === selectedVersionsForCompare[0])?.isActive
                  }
                >
                  <FormattedMessage {...messages.activate} />
                </Button>
              )}
              {isAdmin && (
                <Button variant="normal" onClick={() => onImportAsNewVersion?.()} iconName="upload">
                  <FormattedMessage {...messages.import} />
                </Button>
              )}
              {/* Delete is deliberately NOT the primary button: a destructive action
                  should not be the visual default on a table whose main job is
                  creating and opening profiles. */}
              {canDelete && (
                <Button
                  variant="normal"
                  onClick={() => {
                    // Check if any selected versions are active, default, or managed
                    const activeVersions = selectedVersionsForCompare.filter((vId) => {
                      const version = versions.find((v) => v.versionName === vId);
                      return version?.isActive || vId === 'default';
                    });
                    const managedVersions = selectedVersionsForCompare.filter((vId) => {
                      const version = versions.find((v) => v.versionName === vId);
                      return version?.managed === true;
                    });

                    if (activeVersions.length > 0) {
                      setDeleteError(intl.formatMessage(messages.cannotDeleteActive, { profiles: activeVersions.join(', ') }));
                      return;
                    }
                    if (managedVersions.length > 0) {
                      setDeleteError(intl.formatMessage(messages.cannotDeleteManaged, { profiles: managedVersions.join(', ') }));
                      return;
                    }

                    setDeleteError(null);
                    // Confirm before the destructive delete (S5).
                    setPendingDeleteVersions(selectedVersionsForCompare);
                  }}
                  disabled={selectedVersionsForCompare.length === 0}
                >
                  <FormattedMessage {...messages.deleteSelected} values={{ count: selectedVersionsForCompare.length }} />
                </Button>
              )}
              {/* Creating a profile from an existing one used to require opening the
                  source profile in the editor and finding "Save as Profile" in the
                  Actions menu. It is the most common way a profile gets made, so it
                  belongs here, on the profile-management surface. */}
              {onCreateProfile && (
                <Button
                  variant="primary"
                  onClick={() => onCreateProfile()}
                  iconName="add-plus"
                  disabled={!!createProfileDisabledReason}
                  disabledReason={createProfileDisabledReason}
                >
                  <FormattedMessage {...messages.createProfile} />
                </Button>
              )}
            </SpaceBetween>
          </SpaceBetween>
        }
        filter={
          <SpaceBetween direction="horizontal" size="m">
            <TextFilter
              {...filterProps}
              {...({ placeholder: intl.formatMessage(messages.searchPlaceholder) } as Record<string, unknown>)}
            />
            <SegmentedControl
              selectedId={typeFilter}
              onChange={({ detail }) => setTypeFilter(detail.selectedId as TypeFilter)}
              options={[
                { id: 'all', text: intl.formatMessage(messages.filterAll, { count: versions.length }) },
                { id: 'managed', text: intl.formatMessage(messages.filterManaged, { count: managedCount }) },
                { id: 'custom', text: intl.formatMessage(messages.filterCustom, { count: customCount }) },
              ]}
            />
          </SpaceBetween>
        }
        pagination={<Pagination {...paginationProps} />}
        preferences={
          <CollectionPreferences
            title={intl.formatMessage(messages.preferencesTitle)}
            confirmLabel={intl.formatMessage(messages.preferencesConfirm)}
            cancelLabel={intl.formatMessage(messages.cancel)}
            preferences={preferences}
            onConfirm={({ detail }) =>
              setPreferences({
                pageSize: detail.pageSize ?? DEFAULT_PREFERENCES.pageSize,
                visibleContent: (detail.visibleContent as string[]) ?? DEFAULT_PREFERENCES.visibleContent,
                wrapLines: detail.wrapLines ?? DEFAULT_PREFERENCES.wrapLines,
              })
            }
            pageSizePreference={{
              title: intl.formatMessage(messages.pageSize),
              options: PAGE_SIZES.map((value) => ({ value, label: intl.formatMessage(messages.pageSizeOption, { count: value }) })),
            }}
            visibleContentPreference={{
              title: intl.formatMessage(messages.visibleColumns),
              options: [
                {
                  label: intl.formatMessage(messages.profileProperties),
                  options: VISIBLE_CONTENT_OPTIONS.map((option) => ({ ...option, label: intl.formatMessage(option.label) })),
                },
              ],
            }}
            wrapLinesPreference={{
              label: intl.formatMessage(messages.wrapLines),
              description: intl.formatMessage(messages.wrapLinesDescription),
            }}
          />
        }
      />

      {/* Delete confirmation (S5): destructive delete requires explicit confirm. */}
      <Modal
        visible={!!pendingDeleteVersions}
        onDismiss={() => setPendingDeleteVersions(null)}
        header={intl.formatMessage(messages.deleteHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setPendingDeleteVersions(null)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button
                variant="primary"
                onClick={() => {
                  if (pendingDeleteVersions) {
                    onDeleteVersions?.(pendingDeleteVersions);
                  }
                  setPendingDeleteVersions(null);
                }}
              >
                <FormattedMessage {...messages.delete} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Box>
            {pendingDeleteVersions && pendingDeleteVersions.length === 1
              ? intl.formatMessage(messages.deleteOne, { profile: pendingDeleteVersions[0] })
              : intl.formatMessage(messages.deleteMany, { count: pendingDeleteVersions?.length ?? 0 })}
          </Box>
          {pendingDeleteVersions && pendingDeleteVersions.length > 1 && (
            <ul>
              {pendingDeleteVersions.map((name) => (
                <li key={name}>{name}</li>
              ))}
            </ul>
          )}
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default ConfigurationVersionsTable;
