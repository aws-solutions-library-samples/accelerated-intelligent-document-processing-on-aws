// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Whether the schema builder (the Document Schema and Policy Schema editors) shows its
 * classes without letting them change. SchemaBuilder provides it from its `readOnly`
 * prop, which the Configuration page sets for a profile that cannot be saved (`default`
 * and the stack-managed profiles) and for a role that cannot write.
 *
 * Read by the canvas, the inspector and the constraint editors, so that every input is
 * rendered read-only (focusable and announced, unlike a disabled one) and every control
 * that adds, removes or reorders is left out. SchemaBuilder also drops every change
 * while it is on - each update, rename, removal, reorder and wipe, and each of the add
 * actions (a class, the standard classes, an attribute) - so a control this misses
 * still changes nothing.
 */
import { createContext, useContext } from 'react';

export const SchemaBuilderReadOnlyContext = createContext<boolean>(false);

export const useSchemaBuilderReadOnly = (): boolean => useContext(SchemaBuilderReadOnlyContext);
