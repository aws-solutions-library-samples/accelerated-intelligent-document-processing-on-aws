// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import useUserRole from './use-user-role';
import useActiveProfileHookOnly from './use-active-profile-hook-only';
import { isQuickStartEnabled } from '../utils/quick-start-flag';

/**
 * Whether this user is offered Quick Start: the stack leaves it on, the user is an
 * Admin, and the active configuration profile is not hook-only. Quick Start creates and
 * activates a configuration profile, which through Quick Start only an Admin may do, and the chat
 * routes refuse a Quick Start turn from anyone else. Its agent's model calls have no
 * hook path, so the routes refuse it too while the active profile is hook-only
 * (`model_routing.require_lambda_hook`).
 *
 * The widget, the side-navigation button, the Welcome page's buttons and the guided
 * tour's Quick Start step all read this.
 */
const useQuickStartAvailable = (): boolean => {
  const { isAdmin } = useUserRole();
  const hookOnly = useActiveProfileHookOnly();
  return isQuickStartEnabled() && isAdmin && !hookOnly;
};

export default useQuickStartAvailable;
