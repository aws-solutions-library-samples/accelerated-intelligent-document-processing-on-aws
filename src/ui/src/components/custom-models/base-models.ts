// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { defineMessages, type MessageDescriptor, type NoMessageValues } from 'react-intl';

// The base models' names, for the Custom Models page and a job's page. They are product names, the
// same in every language, and catalog messages: no ALL_CAPS constant holds text a user reads, since
// the string-debt gate skips the strings of those.
export const baseModelMessages = defineMessages<{
  nova2Pro: NoMessageValues;
  nova2Lite: NoMessageValues;
  novaProV1: NoMessageValues;
  novaLiteV1: NoMessageValues;
}>({
  nova2Pro: {
    id: 'customModels.layout.baseModelProLabel',
    defaultMessage: 'Amazon Nova 2 Pro',
    description:
      "Name of a base model: in the Base Model drop-down of the Create Fine-tuning Job dialog, the Base Model column of the jobs table and a job's page. A product name: keep it as it is.",
  },
  nova2Lite: {
    id: 'customModels.layout.baseModelLiteLabel',
    defaultMessage: 'Amazon Nova 2 Lite',
    description:
      "Name of a base model: in the Base Model drop-down of the Create Fine-tuning Job dialog, the Base Model column of the jobs table and a job's page. A product name: keep it as it is.",
  },
  novaProV1: {
    id: 'customModels.jobDetail.baseModelNovaProV1',
    defaultMessage: 'Amazon Nova Pro (v1)',
    description:
      'Name of an earlier base model, shown as the Base Model on the page of a fine-tuning job made from it. A product name: keep it as it is.',
  },
  novaLiteV1: {
    id: 'customModels.jobDetail.baseModelNovaLiteV1',
    defaultMessage: 'Amazon Nova Lite (v1)',
    description:
      'Name of an earlier base model, shown as the Base Model on the page of a fine-tuning job made from it. A product name: keep it as it is.',
  },
});

/** A job's base model by its model id: the Nova 2 models a job starts from, and the v1 ones of older jobs. */
export const baseModelNames: Readonly<Record<string, MessageDescriptor>> = {
  'us.amazon.nova-2-pro-v1:0': baseModelMessages.nova2Pro,
  'us.amazon.nova-2-lite-v1:0': baseModelMessages.nova2Lite,
  'us.amazon.nova-pro-v1:0': baseModelMessages.novaProV1,
  'us.amazon.nova-lite-v1:0': baseModelMessages.novaLiteV1,
};
