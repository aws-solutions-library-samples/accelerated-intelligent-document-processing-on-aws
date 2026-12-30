// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Types of ./vite-plugin-module-graph.mjs.

/** The environment variable naming the file the graph is written to. */
export const MODULE_GRAPH_VARIABLE: string;
/** Bumped when the file's shape changes. */
export const MODULE_GRAPH_SCHEMA: number;
/** The Vite plugin. */
export default function moduleGraph(options?: { copiedPackages?: string[] }): object;
