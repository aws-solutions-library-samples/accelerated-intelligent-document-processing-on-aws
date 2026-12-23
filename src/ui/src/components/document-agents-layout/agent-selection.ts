// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The agents whose results make the other agents of a query refuse: `DATA_AGENT_IDS` in
 * `idp_common/chat_session_agents.py`, which a test reads to keep the two equal. The agents page
 * lists no Quick Start agent, so every other agent it lists is a Code Intelligence or External
 * MCP agent, and once one of these has returned results in a query those answer that they are
 * not available. The list the page reads carries no `opt_in`, so this rests on that premise: an
 * agent registered later that needs no opt-in would show the note when nothing is refused, and
 * the note should then key on `opt_in` from the list instead.
 */
export const DATA_AGENT_IDS: ReadonlySet<string> = new Set(['Analytics-Agent', 'Error-Analyzer-Agent']);

/** Whether a selection holds a data agent and another agent, which may then refuse to answer. */
export const selectionMayRefuse = (agentIds: readonly string[]): boolean =>
  agentIds.some((id) => DATA_AGENT_IDS.has(id)) && agentIds.some((id) => !DATA_AGENT_IDS.has(id));
