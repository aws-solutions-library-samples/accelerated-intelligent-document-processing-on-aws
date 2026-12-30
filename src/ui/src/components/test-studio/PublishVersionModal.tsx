// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * PublishVersionModal — record a numbered version of a test set's current documents
 * and labels.
 *
 * It sits on the set's own page, beside the label and annotation controls, because
 * publishing is the last step of the labelling pass those two start: generate draft
 * labels, review them, then mark the result as a version.
 *
 * The dialog exists because the outcome is not self-evident from a menu item.
 * Publishing writes a numbered version and, by default, also moves the set's active
 * reference — the version the Test Sets table reports as the set's reference point,
 * and one a run can be pinned to by choosing it in the runner. It collects the label
 * and notes the mutation accepts, which is the only way a reader of the version list
 * later knows what a version was for.
 *
 * ⚠️ Do **not** describe the active reference as what test runs are scored against.
 * Nothing scores against it: `test_runner` never reads it, and its version picker
 * defaults to the set's *current* labels precisely so the ordinary loop scores the
 * corrections just made rather than the last published state.
 *
 * Publishing does copy bytes: the resolver writes the version row *and* copies the set's
 * labels to `{testSetId}/versions/{n}/baseline/`, which is why the dialog can say the
 * version's content is settled and why it warns that a large set takes a moment. The copy
 * is bounded — an oversize set is refused with that as the reason rather than recorded as
 * a version it cannot back with bytes — so the mutation can fail for a reason that is not
 * the caller's fault, and the error is surfaced rather than swallowed.
 *
 * ⚠️ A failure message does not prove nothing happened. The copy can outlast the request
 * budget the dispatcher allows, so the caller can be told it failed after it succeeded.
 * `TestSetDetail` therefore sends a `clientToken` that survives a retry, which is what stops
 * the retry creating a second version and a second copy — do not drop it from the call.
 */

import React, { useEffect, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { Alert, Box, Button, Checkbox, FormField, Input, Modal, SpaceBetween, Textarea } from '@cloudscape-design/components';

const messages = defineMessages<{
  headerUnknownNumber: { readonly testSetId: string };
  header: { readonly version: number; readonly testSetId: string };
  cancel: NoMessageValues;
  publishVersion: NoMessageValues;
  failedHeader: NoMessageValues;
  failedBody: { readonly error: string };
  bodyUnknownCount: NoMessageValues;
  body: { readonly count: number };
  labelLabel: NoMessageValues;
  labelDescription: NoMessageValues;
  labelPlaceholderExample: NoMessageValues;
  labelPlaceholderDefault: { readonly version: number };
  notesLabel: NoMessageValues;
  notesDescription: NoMessageValues;
  activeReference: NoMessageValues;
  activeReferenceDescription: NoMessageValues;
  referenceKept: NoMessageValues;
  emptySet: NoMessageValues;
}>({
  headerUnknownNumber: {
    id: 'testStudio.publishVersion.headerUnknownNumber',
    defaultMessage: 'Publish a version of {testSetId}',
    description: "Header of the Publish version dialog while the next version number is not known. {testSetId} is the test set's name.",
  },
  header: {
    id: 'testStudio.publishVersion.header',
    defaultMessage: 'Publish version {version} of {testSetId}',
    description:
      "Header of the Publish version dialog. {version} is the number the new version will get; {testSetId} is the test set's name.",
  },
  cancel: {
    id: 'testStudio.publishVersion.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Publish version dialog: closes it without publishing. Short.',
  },
  publishVersion: {
    id: 'testStudio.publishVersion.publishVersion',
    defaultMessage: 'Publish version',
    description: 'Confirm button of the Publish version dialog. Short.',
  },
  failedHeader: {
    id: 'testStudio.publishVersion.failedHeader',
    defaultMessage: 'This publish did not complete',
    description: 'Header of the warning in the Publish version dialog after a publish attempt reported a failure.',
  },
  failedBody: {
    id: 'testStudio.publishVersion.failedBody',
    defaultMessage:
      '{error} It may still be running and may yet succeed. Your entries are kept — publishing again retries the same attempt, so it returns the version that attempt created rather than creating a second one.',
    description:
      'Body of the warning in the Publish version dialog after a publish attempt reported a failure. {error} is the reason, as the server sent it.',
  },
  bodyUnknownCount: {
    id: 'testStudio.publishVersion.bodyUnknownCount',
    defaultMessage:
      'Records a numbered version of this test set and copies the ground truth they currently carry, so a test run can name the state of the labels it was scored against. Later annotation and later draft-labelling runs do not change what this version holds. Publishing a large set takes a moment while the labels are copied.',
    description: "Body of the Publish version dialog while the set's number of documents is not known: what publishing does.",
  },
  body: {
    id: 'testStudio.publishVersion.body',
    defaultMessage:
      "Records a numbered version of this test set's {count, plural, one {# document} other {# documents}} and copies the ground truth they currently carry, so a test run can name the state of the labels it was scored against. Later annotation and later draft-labelling runs do not change what this version holds. Publishing a large set takes a moment while the labels are copied.",
    description: "Body of the Publish version dialog: what publishing does. {count} is the set's number of documents.",
  },
  labelLabel: {
    id: 'testStudio.publishVersion.labelLabel',
    defaultMessage: 'Label (optional)',
    description: 'Label of the Publish version dialog field that names the version.',
  },
  labelDescription: {
    id: 'testStudio.publishVersion.labelDescription',
    defaultMessage: 'A short name for this version, shown wherever versions are listed.',
    description: 'Help under the Label field of the Publish version dialog.',
  },
  labelPlaceholderExample: {
    id: 'testStudio.publishVersion.labelPlaceholderExample',
    defaultMessage: 'e.g. reviewed by finance',
    description:
      'Placeholder of the Label field of the Publish version dialog, while the next version number is not known: an example name.',
  },
  labelPlaceholderDefault: {
    id: 'testStudio.publishVersion.labelPlaceholderDefault',
    defaultMessage: 'Defaults to v{version}',
    description:
      'Placeholder of the Label field of the Publish version dialog: the label a version gets when none is typed. "v{version}" is that label, such as v3; keep it as is.',
  },
  notesLabel: {
    id: 'testStudio.publishVersion.notesLabel',
    defaultMessage: 'Notes (optional)',
    description: 'Label of the Publish version dialog field for notes about the version.',
  },
  notesDescription: {
    id: 'testStudio.publishVersion.notesDescription',
    defaultMessage: 'What changed in this version, for whoever reads the list later.',
    description: 'Help under the Notes field of the Publish version dialog.',
  },
  activeReference: {
    id: 'testStudio.publishVersion.activeReference',
    defaultMessage: 'Make this the active reference',
    description: "Checkbox of the Publish version dialog: make the new version the test set's active reference.",
  },
  activeReferenceDescription: {
    id: 'testStudio.publishVersion.activeReferenceDescription',
    defaultMessage:
      "The version the Test Sets table reports as this set's reference point. It does not decide what a test run is scored against — the runner picks that, defaulting to the set's current labels.",
    description: 'Help under the Make this the active reference checkbox of the Publish version dialog.',
  },
  referenceKept: {
    id: 'testStudio.publishVersion.referenceKept',
    defaultMessage: "The set's reference point is left where it is, so the Test Sets table keeps reporting the version it already names.",
    description: 'Note in the Publish version dialog when Make this the active reference is cleared.',
  },
  emptySet: {
    id: 'testStudio.publishVersion.emptySet',
    defaultMessage: 'This test set has no documents. Add documents before publishing a version.',
    description: 'Warning in the Publish version dialog for an empty test set.',
  },
});

export interface PublishVersionInput {
  label?: string;
  notes?: string;
  setAsActiveReference: boolean;
}

interface PublishVersionModalProps {
  visible: boolean;
  testSetId: string;
  /** Documents the version will cover. `null` while the set's size is unknown. */
  documentCount: number | null;
  /**
   * Highest version already published: `0` when none has been, `null` while it is
   * not known. The server assigns the real number, so this is context rather than
   * an input — the dialog stays usable without it.
   */
  latestVersion: number | null;
  submitting: boolean;
  /**
   * A failed publish, shown here rather than on the page behind. The dialog stays open on
   * failure so a retry keeps the label, notes and active-reference choice the user entered —
   * a retry carries the same client token, so sending different input would publish, or
   * report, something they did not choose.
   */
  error?: string | null;
  onDismiss: () => void;
  onConfirm: (input: PublishVersionInput) => void;
}

const PublishVersionModal = ({
  visible,
  testSetId,
  documentCount,
  latestVersion,
  submitting,
  error = null,
  onDismiss,
  onConfirm,
}: PublishVersionModalProps): React.JSX.Element => {
  const intl = useIntl();
  const [label, setLabel] = useState('');
  const [notes, setNotes] = useState('');
  const [setAsActiveReference, setSetAsActiveReference] = useState(true);

  // A dialog reopened after a publish must not still hold the previous entry, and
  // the active-reference choice is per-publish rather than per-session.
  useEffect(() => {
    if (visible) {
      setLabel('');
      setNotes('');
      setSetAsActiveReference(true);
    }
  }, [visible]);

  const nextVersion = latestVersion === null ? null : latestVersion + 1;

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={
        nextVersion === null ? (
          <FormattedMessage {...messages.headerUnknownNumber} values={{ testSetId }} />
        ) : (
          <FormattedMessage {...messages.header} values={{ version: nextVersion, testSetId }} />
        )
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={submitting}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button
              variant="primary"
              onClick={() => onConfirm({ label: label.trim() || undefined, notes: notes.trim() || undefined, setAsActiveReference })}
              loading={submitting}
              disabled={documentCount === 0}
            >
              <FormattedMessage {...messages.publishVersion} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {error && (
          <Alert type="warning" header={<FormattedMessage {...messages.failedHeader} />}>
            <FormattedMessage {...messages.failedBody} values={{ error }} />
          </Alert>
        )}

        <Box>
          {documentCount === null ? (
            <FormattedMessage {...messages.bodyUnknownCount} />
          ) : (
            <FormattedMessage {...messages.body} values={{ count: documentCount }} />
          )}
        </Box>

        <FormField label={<FormattedMessage {...messages.labelLabel} />} description={<FormattedMessage {...messages.labelDescription} />}>
          <Input
            value={label}
            onChange={({ detail }) => setLabel(detail.value)}
            placeholder={
              nextVersion === null
                ? intl.formatMessage(messages.labelPlaceholderExample)
                : intl.formatMessage(messages.labelPlaceholderDefault, { version: nextVersion })
            }
            disabled={submitting}
          />
        </FormField>

        <FormField label={<FormattedMessage {...messages.notesLabel} />} description={<FormattedMessage {...messages.notesDescription} />}>
          <Textarea value={notes} onChange={({ detail }) => setNotes(detail.value)} rows={3} disabled={submitting} />
        </FormField>

        <Checkbox
          checked={setAsActiveReference}
          onChange={({ detail }) => setSetAsActiveReference(detail.checked)}
          disabled={submitting}
          description={<FormattedMessage {...messages.activeReferenceDescription} />}
        >
          <FormattedMessage {...messages.activeReference} />
        </Checkbox>

        {!setAsActiveReference && (
          <Alert type="info">
            <FormattedMessage {...messages.referenceKept} />
          </Alert>
        )}

        {documentCount === 0 && (
          <Alert type="warning">
            <FormattedMessage {...messages.emptySet} />
          </Alert>
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default PublishVersionModal;
