// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The page of a case item, a review item about a step of a workflow case: the case
// model (case-item-edit-model.tsx) over the editor session, rendered by EditPage.
import React from 'react';

import { useCaseItemEditModel } from './case-item-edit-model';
import EditPage from './EditPage';
import useEditorSession from './use-editor-session';

const CaseItemEdit = ({ objectKey }: { objectKey: string }): React.JSX.Element => {
  const session = useEditorSession();
  return <EditPage model={useCaseItemEditModel(objectKey, session)} session={session} />;
};

export default CaseItemEdit;
