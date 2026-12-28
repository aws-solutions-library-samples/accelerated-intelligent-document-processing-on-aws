// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { getRuntimeConfig } from '../runtime-config';

/** Whether the stack's `EnableQuickStartWidget` parameter leaves Quick Start on. */
export const isQuickStartEnabled = (): boolean => {
  return getRuntimeConfig().enableQuickStartWidget;
};
