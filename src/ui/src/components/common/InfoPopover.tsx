// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * An inline info icon that opens a popover: the explanation of a setting next to its
 * label, for example a reason list in the queue settings dialog (FormField `info`).
 *
 * It is the pattern of FieldGeometryAffordance: a real button (an inline-icon
 * `status-info` Button), so it costs one tab stop and opens from the keyboard, inside a
 * `triggerType="custom"` Popover with no dismiss button. The click is stopped on a span
 * OUTSIDE the Popover, never on the button: Cloudscape opens a custom popover from a
 * handler on the wrapper around its child, so stopping the event on the button would leave
 * a control that does nothing. The span keeps the click from reaching what contains the
 * icon (a form field label, an expandable header, a table row).
 *
 * The caller passes its text already translated: `content`, the `ariaLabel` the button is
 * announced by (say what it explains, "About accepted reasons"), and an optional `header`.
 */

import React from 'react';
import { Button, Popover, type PopoverProps } from '@cloudscape-design/components';

export interface InfoPopoverProps {
  /** What the popover says. */
  content: React.ReactNode;
  /** The accessible name of the info button. */
  ariaLabel: string;
  /** A title over the content. */
  header?: string;
  size?: PopoverProps.Size;
  position?: PopoverProps.Position;
}

const InfoPopover = ({ content, ariaLabel, header, size = 'medium', position = 'top' }: InfoPopoverProps): React.JSX.Element => (
  <span role="presentation" onClick={(e) => e.stopPropagation()}>
    <Popover dismissButton={false} position={position} size={size} triggerType="custom" header={header} content={content}>
      <Button variant="inline-icon" iconName="status-info" ariaLabel={ariaLabel} />
    </Popover>
  </span>
);

export default InfoPopover;
