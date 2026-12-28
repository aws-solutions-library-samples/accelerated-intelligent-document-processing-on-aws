// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';

import { GET_EXTENSION_TERRAFORM_RUN } from '../graphql/feature-platform';
import type { ExtensionTerraformRun } from '../types/feature-platform';
import { extractGraphQLErrorMessage, raisedErrorMessages, UiError } from './utils/graphql-error';
import { usePolling } from './use-polling';
import { terraformRunStatusIs } from '../types/feature-platform';

const logger = new ConsoleLogger('useExtensionTerraformRun');

/** How often a run that has not finished is read again. */
export const EXTENSION_TERRAFORM_RUN_POLL_MS = 3000;

/**
 * How many more reads a run gets after the first read that reports it finished, at
 * most, while its log is still growing.
 */
export const EXTENSION_TERRAFORM_RUN_TRAILING_READS = 20;

/**
 * How many reads in a row of a finished run must add nothing before reading stops.
 * The runner records the run finished seconds before CloudWatch Logs has taken in
 * its last lines (measured at about four seconds), and those lines are usually the
 * error, so one empty read is not the end of the log.
 */
export const EXTENSION_TERRAFORM_RUN_QUIET_READS = 4;

/** A run in one of these states will not change again; only its log may still grow. */
export const isTerminalRunStatus = (status: string | null | undefined): boolean =>
  terraformRunStatusIs(status, 'SUCCEEDED') || terraformRunStatusIs(status, 'FAILED');

interface UseExtensionTerraformRunOptions {
  /** Poll interval in milliseconds; defaults to `EXTENSION_TERRAFORM_RUN_POLL_MS`. */
  pollIntervalMs?: number;
}

interface UseExtensionTerraformRunReturn {
  /** The run as last read, or null before the first answer. */
  run: ExtensionTerraformRun | null;
  /** Every log line read so far, oldest first. */
  logLines: string[];
  /**
   * True while a run is attached and has not reached a terminal state. Reading can
   * carry on for a few polls after that, for log lines that arrive late.
   */
  polling: boolean;
  /** The last read that failed; polling carries on, and the next success clears it. */
  error: Error | null;
  /**
   * Follow a run: `runId`, or the extension's latest run when null (the run a
   * conflict reported). `seed` is shown until the first read answers. The log is read
   * from its start, so attaching twice never duplicates a line.
   */
  attach: (runId: string | null, seed?: ExtensionTerraformRun | null) => void;
  /** Stop following the run and forget it. */
  detach: () => void;
}

/**
 * Admin-only, Terraform host: follows one run of the extension Terraform runner.
 * While the run is PENDING or RUNNING it is read every few seconds (paused while
 * the tab is hidden, by `usePolling`), each read asking only for the log after the
 * last `nextLogToken`, and the pages are joined. It stops when the run SUCCEEDS or
 * FAILS, and on unmount, after which a late answer is dropped.
 */
export default function useExtensionTerraformRun(
  featureId: string,
  { pollIntervalMs = EXTENSION_TERRAFORM_RUN_POLL_MS }: UseExtensionTerraformRunOptions = {},
): UseExtensionTerraformRunReturn {
  const [attached, setAttached] = useState(false);
  const [run, setRun] = useState<ExtensionTerraformRun | null>(null);
  const [logLines, setLogLines] = useState<string[]>([]);
  const [error, setError] = useState<Error | null>(null);
  const [hasRead, setHasRead] = useState(false);
  // True once a finished run's log has stopped growing, or the trailing reads ran out.
  const [drained, setDrained] = useState(false);

  // Mutable read state: kept in refs so a poll never reads a stale closure.
  const runIdRef = useRef<string | null>(null);
  const logTokenRef = useRef<string | null>(null);
  const inFlightRef = useRef(false);
  // Lines read so far, and reads that reported the run finished, for the drain rule.
  const lineCountRef = useRef(0);
  const terminalReadsRef = useRef(0);
  // Reads in a row of the finished run that added no line.
  const quietReadsRef = useRef(0);
  // Bumped on attach, detach and unmount; an answer from an older generation is dropped.
  const generationRef = useRef(0);

  useEffect(
    () => () => {
      generationRef.current += 1;
    },
    [],
  );

  const read = useCallback(async () => {
    if (inFlightRef.current) return;
    const generation = generationRef.current;
    inFlightRef.current = true;
    try {
      const client = generateClient();
      const resp = (await client.graphql({
        query: GET_EXTENSION_TERRAFORM_RUN,
        variables: { featureId, runId: runIdRef.current, logToken: logTokenRef.current },
      })) as { data?: { getExtensionTerraformRun?: ExtensionTerraformRun | null } };
      if (generation !== generationRef.current) return;
      const next = resp.data?.getExtensionTerraformRun;
      if (!next) {
        throw new UiError(raisedErrorMessages.noRun);
      }
      runIdRef.current = next.runId;
      // Keep the old token when the page carries none, so the next read does not
      // start the log again from the top.
      if (next.nextLogToken) logTokenRef.current = next.nextLogToken;
      const page = next.logLines ?? [];
      lineCountRef.current += page.length;
      if (page.length > 0) setLogLines((lines) => [...lines, ...page]);
      if (isTerminalRunStatus(next.status)) {
        terminalReadsRef.current += 1;
        quietReadsRef.current = page.length === 0 ? quietReadsRef.current + 1 : 0;
        // Stop once several reads in a row of the finished run add nothing, or at the
        // trailing cap while lines still arrive.
        const quiet = quietReadsRef.current >= EXTENSION_TERRAFORM_RUN_QUIET_READS;
        if (quiet || terminalReadsRef.current > EXTENSION_TERRAFORM_RUN_TRAILING_READS) setDrained(true);
      }
      setRun(next);
      setHasRead(true);
      setError(null);
    } catch (e) {
      if (generation !== generationRef.current) return;
      logger.warn(`getExtensionTerraformRun failed for ${featureId}:`, e);
      // An error raised here is kept as it is, so the screen words it in the UI's language.
      setError(e instanceof UiError ? e : new Error(extractGraphQLErrorMessage(e)));
    } finally {
      if (generation === generationRef.current) inFlightRef.current = false;
    }
  }, [featureId]);

  const attach = useCallback((runId: string | null, seed?: ExtensionTerraformRun | null) => {
    generationRef.current += 1;
    inFlightRef.current = false;
    runIdRef.current = runId;
    logTokenRef.current = null;
    lineCountRef.current = 0;
    terminalReadsRef.current = 0;
    quietReadsRef.current = 0;
    setDrained(false);
    setRun(seed ?? null);
    setLogLines([]);
    setError(null);
    setHasRead(false);
    setAttached(true);
  }, []);

  const detach = useCallback(() => {
    generationRef.current += 1;
    inFlightRef.current = false;
    runIdRef.current = null;
    logTokenRef.current = null;
    lineCountRef.current = 0;
    terminalReadsRef.current = 0;
    quietReadsRef.current = 0;
    setDrained(false);
    setHasRead(false);
    setAttached(false);
    setRun(null);
    setLogLines([]);
    setError(null);
  }, []);

  // `run` is the seed until the first read answers, and a seed may already be
  // terminal, so the run counts as finished only once a READ has said so: the first
  // read always happens (`immediate`), which is what shows the log. Reading then
  // carries on until the finished run's log is drained.
  const polling = attached && !(hasRead && isTerminalRunStatus(run?.status));

  usePolling(read, { enabled: attached && !drained, intervalMs: pollIntervalMs, immediate: true });

  return { run, logLines, polling, error, attach, detach };
}
