// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * The text the Run Test Set form writes into a run rather than onto the screen: the context it
 * fills in by default, which is saved with the run and shown to every user of the run list,
 * whatever their language. It stays English, like the rest of the stored run data; the user may
 * edit it before starting the run. Nothing here is a message.
 */

/** The default context of a run of `testSetName` with configuration `versionName` on `files` documents. */
export const defaultRunContext = (testSetName: string, versionName: string | undefined, files: number): string =>
  `Test set: ${testSetName} using version (${versionName}) with ${files} files`;
