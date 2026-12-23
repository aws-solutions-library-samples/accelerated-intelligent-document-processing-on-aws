// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The History dialog. For a document (`objectKey`), the document's History report: its
// Timeline, the Field Edits of all its sections and its Review Results, read from the
// document's history on the server. The Test Studio label editor, which has no document
// history, passes the open section instead: its Field Edits (the label's `_editHistory`,
// prediction and baseline) and the Review Activity (who claimed, skipped or completed
// it, and why). Processing Report is its own button.
import React from 'react';
import { Box, Button, Modal, Tabs } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import type { ReviewItemDetail } from '../../graphql/generated/operation-types';
import DocumentHistoryReport, { tabBody } from '../document-history/DocumentHistoryReport';
import { ReviewHistoryTable } from '../review-queues/ReviewHistoryModal';
import { REPORT_MODAL_SIZE, reportModalMessages } from '../common/ReportModal';
import { editScreenSharedMessages } from './edit-messages';
import FieldEditsTable from './FieldEditsTable';

const messages = defineMessages<{ tabFieldEdits: NoMessageValues; tabReviewActivity: NoMessageValues }>({
  tabFieldEdits: {
    id: 'editScreen.history.tab.fieldEdits',
    defaultMessage: 'Field Edits',
    description: "Tab of the edit page's History dialog that lists every saved change to the open section's fields.",
  },
  tabReviewActivity: {
    id: 'editScreen.history.tab.reviewActivity',
    defaultMessage: 'Review Activity',
    description: "Tab of the edit page's History dialog that lists who claimed, was assigned, skipped or completed the item, and why.",
  },
});

type EditorHistoryModalProps = {
  visible: boolean;
  onDismiss: () => void;
} & (
  | {
      /** The document whose History report is shown. */
      objectKey: string;
    }
  | {
      objectKey?: undefined;
      /** The open section's result, whose `_editHistory` is shown. */
      sectionData: Record<string, unknown> | null;
      baselineData?: Record<string, unknown> | null;
      /** The review activity (claims, skips, completions); empty shows an empty state. */
      reviewHistory?: ReviewItemDetail['history'];
    }
);

const EditorHistoryModal = (props: EditorHistoryModalProps): React.JSX.Element => {
  const intl = useIntl();
  const { visible, onDismiss } = props;
  return (
    <Modal
      visible={visible}
      size={REPORT_MODAL_SIZE}
      onDismiss={onDismiss}
      header={intl.formatMessage(editScreenSharedMessages.history)}
      footer={
        <Box float="right">
          <Button variant="primary" onClick={onDismiss}>
            <FormattedMessage {...reportModalMessages.close} />
          </Button>
        </Box>
      }
    >
      {props.objectKey !== undefined ? (
        <DocumentHistoryReport objectKey={props.objectKey} />
      ) : (
        <Tabs
          tabs={[
            {
              id: 'fields',
              label: intl.formatMessage(messages.tabFieldEdits),
              // The same table as Review Activity: one row per changed field, newest first.
              content: tabBody(<FieldEditsTable sectionData={props.sectionData} baselineData={props.baselineData} />),
            },
            {
              id: 'review',
              label: intl.formatMessage(messages.tabReviewActivity),
              content: tabBody(<ReviewHistoryTable history={props.reviewHistory ?? []} />),
            },
          ]}
        />
      )}
    </Modal>
  );
};

export default EditorHistoryModal;
