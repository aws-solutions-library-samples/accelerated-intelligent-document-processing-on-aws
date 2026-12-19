// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Whether the configuration profile being EDITED is hook-only
 * (`model_routing.require_lambda_hook`), for the editors the Configuration page hosts
 * that do not read the profile's form values themselves: the class-schema editor's
 * model override pickers. ConfigBuilder provides it from the form.
 *
 * Not the active profile: that is `useActiveProfileHookOnly`.
 */
import { createContext, useContext } from 'react';

export const HookOnlyProfileContext = createContext<boolean>(false);

export const useEditedProfileHookOnly = (): boolean => useContext(HookOnlyProfileContext);
