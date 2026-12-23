// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Yes and No, the values of a yes/no question: shown by the queue settings' question
// editor and list (a Show when value) and by the Questionnaire panel (the answer), so
// declared once here.
import { defineMessages, type NoMessageValues } from 'react-intl';

export const yesNoMessages = defineMessages<{ yes: NoMessageValues; no: NoMessageValues }>({
  yes: { id: 'questionnaire.answer.yes', defaultMessage: 'Yes', description: 'The Yes answer of a yes/no question.' },
  no: { id: 'questionnaire.answer.no', defaultMessage: 'No', description: 'The No answer of a yes/no question.' },
});
