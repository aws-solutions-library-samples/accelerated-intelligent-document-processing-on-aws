// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { createContext, useContext, useMemo, useState } from 'react';

/**
 * Lets a feature page supply the host AppLayout's right-hand tools panel and ask
 * the host to open it (`FeatureContext.setToolsContent` / `openTools`).
 *
 * The state and the actions are two contexts on purpose. The feature page reads
 * only the actions, whose identity never changes, so a feature calling
 * `setToolsContent` does not re-render the feature page itself; only the layout
 * shell that reads the state does. With one context, a feature that sets its
 * tools content from an effect with no dependency list would re-render itself
 * into a loop.
 */
export interface FeatureToolsState {
  /** Content a feature supplied for the tools panel; null means "use the host's panel". */
  content: React.ReactNode | null;
  toolsOpen: boolean;
}

export interface FeatureToolsActions {
  setContent: (content: React.ReactNode | null) => void;
  setToolsOpen: React.Dispatch<React.SetStateAction<boolean>>;
}

const FeatureToolsStateContext = createContext<FeatureToolsState | null>(null);
const FeatureToolsActionsContext = createContext<FeatureToolsActions | null>(null);

export const FeatureToolsProvider = ({ children }: { children: React.ReactNode }): React.JSX.Element => {
  const [content, setContentState] = useState<React.ReactNode | null>(null);
  const [toolsOpen, setToolsOpen] = useState(false);

  const actions = useMemo<FeatureToolsActions>(
    () => ({
      setContent: (next) => setContentState(next ?? null),
      setToolsOpen,
    }),
    [],
  );
  const state = useMemo<FeatureToolsState>(() => ({ content, toolsOpen }), [content, toolsOpen]);

  return (
    <FeatureToolsActionsContext.Provider value={actions}>
      <FeatureToolsStateContext.Provider value={state}>{children}</FeatureToolsStateContext.Provider>
    </FeatureToolsActionsContext.Provider>
  );
};

/** The tools-panel state, or null outside a FeatureToolsProvider. */
export const useFeatureToolsState = (): FeatureToolsState | null => useContext(FeatureToolsStateContext);

/**
 * The tools-panel actions, or null outside a FeatureToolsProvider (FeaturePage
 * rendered on its own, as in its unit tests), where the feature's calls are no-ops.
 */
export const useFeatureToolsActions = (): FeatureToolsActions | null => useContext(FeatureToolsActionsContext);
