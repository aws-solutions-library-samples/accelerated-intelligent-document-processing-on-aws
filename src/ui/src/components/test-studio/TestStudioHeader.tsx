// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Header, SpaceBetween, Button } from '@cloudscape-design/components';
import type { IconProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';
import handlePrint from './PrintUtils';

const messages = defineMessages<{ back: NoMessageValues; print: NoMessageValues }>({
  back: {
    id: 'testStudio.header.back',
    defaultMessage: 'Back to Test Results',
    description: 'Button in the header of a Test Studio page that returns to the list of test runs.',
  },
  print: {
    id: 'testStudio.header.print',
    defaultMessage: 'Print',
    description: 'Button in the header of a Test Studio page that prints the page.',
  },
});

interface TestStudioHeaderProps {
  title: string;
  description?: React.ReactNode;
  showBackButton?: boolean;
  showPrintButton?: boolean;
  additionalActions?: React.ReactNode[];
  onBackClick?: () => void;
  preferences?: React.ReactNode;
}

const TestStudioHeader = ({
  title,
  description,
  showBackButton = true,
  showPrintButton = false,
  additionalActions = [],
  onBackClick,
  preferences: _preferences,
}: TestStudioHeaderProps): React.JSX.Element => {
  const actions = [];

  if (showBackButton) {
    const handleBackClick = onBackClick || (() => window.location.replace('#/test-studio?tab=executions'));

    actions.push(
      <Button key="back" onClick={handleBackClick} iconName="arrow-left">
        <FormattedMessage {...messages.back} />
      </Button>,
    );
  }

  actions.push(...additionalActions);

  if (showPrintButton) {
    actions.push(
      <Button key="print" onClick={handlePrint} iconName={'print' as unknown as IconProps.Name}>
        <FormattedMessage {...messages.print} />
      </Button>,
    );
  }

  return (
    <Header
      variant="h2"
      actions={
        actions.length > 0 ? (
          <SpaceBetween direction="horizontal" size="xs">
            {actions}
          </SpaceBetween>
        ) : undefined
      }
    >
      {title}
      {description}
    </Header>
  );
};

export default TestStudioHeader;
