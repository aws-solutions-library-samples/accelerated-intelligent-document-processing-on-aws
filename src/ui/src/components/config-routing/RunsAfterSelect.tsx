// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// When a routing table runs, as a list of the stages: OCR, Classification and Policy rule
// validation (the table runs among the step's Lambda hooks), Extraction (once, after the
// sections), and the Review Routing step.
// A stage this editor does not know, read from the profile, stays shown as it is written.
import React from 'react';
import { Select, type SelectProps } from '@cloudscape-design/components';
import { defineMessages, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';

import {
  REVIEW_ROUTING_STAGE,
  STAGES,
  STAGE_POST_CLASSIFICATION,
  STAGE_POST_EXTRACTION,
  STAGE_POST_OCR,
  STAGE_POST_RULE_VALIDATION,
} from './routing-stages';

const messages = defineMessages<{
  label: NoMessageValues;
  postOcr: NoMessageValues;
  postClassification: NoMessageValues;
  postExtraction: NoMessageValues;
  postRuleValidation: NoMessageValues;
  reviewRouting: NoMessageValues;
}>({
  label: {
    id: 'routing.runsAfter.label',
    defaultMessage: 'Runs after',
    description: 'Label of the list that sets when a routing table runs: after which processing step.',
  },
  postOcr: {
    id: 'routing.stage.postOcr',
    defaultMessage: 'OCR',
    description: 'When a routing table runs: after OCR, among the Lambda hooks of the OCR step.',
  },
  postClassification: {
    id: 'routing.stage.postClassification',
    defaultMessage: 'Classification',
    description: 'When a routing table runs: after classification, among the Lambda hooks of the classification step.',
  },
  postExtraction: {
    id: 'routing.stage.postExtraction',
    defaultMessage: 'Extraction (after all sections)',
    description:
      'When a routing table runs: once per document, after extraction and assessment of its sections, before policy rule validation. Not among the per-section Lambda hooks of the extraction step.',
  },
  postRuleValidation: {
    id: 'routing.stage.postRuleValidation',
    defaultMessage: 'Policy rule validation',
    description: 'When a routing table runs: after policy rule validation, among the Lambda hooks of that step.',
  },
  reviewRouting: {
    id: 'routing.stage.reviewRouting',
    defaultMessage: 'Review Routing step',
    description: 'When a routing table runs: at the Review Routing step, which decides whether a document is reviewed.',
  },
});

const STAGE_MESSAGES: Readonly<Record<string, MessageDescriptor>> = {
  [STAGE_POST_OCR]: messages.postOcr,
  [STAGE_POST_CLASSIFICATION]: messages.postClassification,
  [STAGE_POST_EXTRACTION]: messages.postExtraction,
  [STAGE_POST_RULE_VALIDATION]: messages.postRuleValidation,
  [REVIEW_ROUTING_STAGE]: messages.reviewRouting,
};

/** The name of a stage; none for a stage this editor does not know. */
export const stageMessage = (stage: string): MessageDescriptor | undefined => STAGE_MESSAGES[stage];

/** The label of the list, for a caller that shows it beside the list. */
export const runsAfterMessage: MessageDescriptor = messages.label;

interface RunsAfterSelectProps {
  value: string;
  onChange: (stage: string) => void;
  readOnly?: boolean;
}

const RunsAfterSelect = ({ value, onChange, readOnly = false }: RunsAfterSelectProps): React.JSX.Element => {
  const intl = useIntl();
  const stageLabel = (stage: string): string => {
    const message = stageMessage(stage);
    return message ? intl.formatMessage(message) : stage;
  };
  const options: SelectProps.Option[] = [
    ...STAGES.map((stage) => ({ value: stage, label: stageLabel(stage) })),
    ...(STAGES.includes(value) ? [] : [{ value, label: value }]),
  ];
  return (
    <Select
      selectedOption={options.find((option) => option.value === value) ?? null}
      options={options}
      readOnly={readOnly}
      ariaLabel={intl.formatMessage(messages.label)}
      expandToViewport
      onChange={({ detail }) => onChange(detail.selectedOption.value ?? value)}
    />
  );
};

export default RunsAfterSelect;
