// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Config Pairing wizard — the primary UX for enabling PII redaction.
 *
 * An admin picks an EXISTING working configuration profile and a mode; the wizard
 * derives a matched PAIR by cloning that base:
 *   - initiating profile  (<base>__pii_stop | <base>__pii_go):
 *       a copy of the base + a `preprocessing` block (mode, model, redaction,
 *       companion pointer) and this feature's preprocessing.preHook entry.
 *   - companion profile   (<base>__pii_target):
 *       a copy of the base with its `preprocessing` section switched off — the
 *       redacted copy is processed under this profile.
 *
 * Both are written NON-ACTIVE via the host updateConfiguration mutation. The
 * admin then activates the initiating profile (optionally in one click here).
 *
 * This keeps the customer's real extraction settings authoritative and layers
 * redaction on top, instead of forking a whole config they must keep in sync.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Container,
  FormField,
  Header,
  Link,
  Multiselect,
  Select,
  Textarea,
  SpaceBetween,
  Spinner,
  StatusIndicator,
} from '@cloudscape-design/components';

import {
  activateVersion,
  getConfig,
  graphqlErrorMessage,
  listConfigVersions,
  saveConfigVersion,
  type ConfigVersion,
} from './hostGraphql';
import { companionConfig } from './companionConfig';
import { customPatternProblems, customPatternWarnings, tokenizeProfile } from './tokenizeConfig';
import { HOOK_ONLY_DOCS_URL, hookOnlyBaseWarning } from './hookOnly';

const HOOK_FEATURE_ID = 'pii-anonymizer';

const MODE_OPTIONS = [
  {
    value: 'redactcopy_and_stop',
    label: 'Redact copy and stop',
    description:
      'Write the de-identified copy, then DELETE the original entirely so only the redacted version remains — the processing pipeline sees no PII (the detection pass itself does see the original).',
  },
  {
    value: 'redactcopy_and_continue',
    label: 'Redact copy and continue',
    description:
      'Write the de-identified copy AND keep processing the original as a separate document. Scope each to different users via allowedConfigVersions RBAC.',
  },
  {
    value: 'tokenize_and_restore',
    label: 'Tokenize and restore',
    description:
      'Replace PII in the OCR output with tokens (Comprehend and regex; no LLM unless selected), process only the tokens, and write restored extraction results. One profile, Pipeline mode with Textract OCR. Reviewers in the PiiRevealer group can show real values.',
  },
];

const METHOD_OPTIONS = [
  { value: 'comprehend', label: 'Amazon Comprehend' },
  { value: 'regex', label: 'Regex patterns (built-in and custom)' },
  { value: 'llm', label: 'LLM (text only; sends page text to the model)' },
];

const IMAGE_MODE_OPTIONS = [
  { value: 'text_only', label: 'Text only (no page pixels reach any model; reviewers see the page with tokens drawn in)' },
  {
    value: 'masked',
    label: 'Tokenized images to models too (tokens drawn over PII, signatures and figures blacked out; anything missed is visible)',
  },
];

// The shipped options are US inference profiles, which an EU Region rejects.
// Region-name prefix -> {US id: the id callable from that Region}, a copy of
// `_REGIONAL_MODEL_IDS` in ../../ui-deployer/handler.py, held equal to it (and it
// to the host's deploy-time swap) by ui-deployer/tests/test_regional_models.py.
const REGIONAL_MODEL_IDS: Record<string, Record<string, string>> = {
  'eu-': {
    'us.anthropic.claude-haiku-4-5-20251001-v1:0': 'eu.anthropic.claude-haiku-4-5-20251001-v1:0',
    'us.anthropic.claude-sonnet-5': 'eu.anthropic.claude-sonnet-5',
    'us.amazon.nova-lite-v1:0': 'eu.amazon.nova-lite-v1:0',
  },
  'ca-': {
    'us.amazon.nova-lite-v1:0': 'ca.amazon.nova-lite-v1:0',
  },
};

function regionalModelId(modelId: string, region: string | null | undefined): string {
  if (!region) return modelId;
  for (const [prefix, row] of Object.entries(REGIONAL_MODEL_IDS)) {
    if (region.startsWith(prefix)) {
      return Object.prototype.hasOwnProperty.call(row, modelId) ? row[modelId] : modelId;
    }
  }
  return modelId;
}

const MODEL_OPTIONS = [
  { value: 'us.anthropic.claude-haiku-4-5-20251001-v1:0', label: 'Claude Haiku 4.5 (recommended — large output, strong recall)' },
  { value: 'us.anthropic.claude-sonnet-5', label: 'Claude Sonnet 5 (best quality, highest cost)' },
  { value: 'us.amazon.nova-lite-v1:0', label: 'Amazon Nova Lite (cheapest — may truncate on dense docs)' },
];

const REDACTION_OPTIONS = [
  { value: 'synthetic', label: 'Synthetic (structure-preserving fake values — keeps extraction accuracy)' },
  { value: 'blackout', label: 'Blackout (solid boxes / [REDACTED])' },
];

interface Opt {
  value: string;
  label: string;
  description?: string;
}

const ConfigPairingView: React.FC<{
  enabled: boolean;
  hookFunctionArn: string | null;
  region?: string | null;
  tokenizerFunctionArn?: string | null;
}> = ({ enabled, hookFunctionArn, region, tokenizerFunctionArn }) => {
  const modelOptions = React.useMemo(
    () => MODEL_OPTIONS.map((o) => ({ ...o, value: regionalModelId(o.value, region) })),
    [region],
  );
  const [versions, setVersions] = useState<ConfigVersion[]>([]);
  const [loading, setLoading] = useState(false);
  const [base, setBase] = useState<Opt | null>(null);
  const [mode, setMode] = useState<Opt>(MODE_OPTIONS[0]);
  const [model, setModel] = useState<Opt>(modelOptions[0]);
  // The Region arrives after the first render; move the selection with it.
  useEffect(() => {
    setModel((current) => modelOptions.find((o) => o.label === current.label) ?? modelOptions[0]);
  }, [modelOptions]);
  const [redaction, setRedaction] = useState<Opt>(REDACTION_OPTIONS[0]);
  const [storeMapping, setStoreMapping] = useState(false);
  const [methods, setMethods] = useState<Opt[]>(METHOD_OPTIONS.slice(0, 2));
  const [imageMode, setImageMode] = useState<Opt>(IMAGE_MODE_OPTIONS[0]);
  const [customPatterns, setCustomPatterns] = useState('');
  const tokenize = mode.value === 'tokenize_and_restore';
  const regexSelected = methods.some((m) => m.value === 'regex');
  const patternProblems = tokenize && regexSelected ? customPatternProblems(customPatterns) : [];
  const patternWarnings = tokenize && regexSelected ? customPatternWarnings(customPatterns) : [];
  const llmSelected = methods.some((m) => m.value === 'llm');
  const hookOnlyWarning = hookOnlyBaseWarning(
    base ? versions.find((v) => v.versionName === base.value) : null,
    { tokenize, methods: methods.map((m) => m.value) },
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{
    initiating: string;
    companion: string;
    warnings: string[];
  } | null>(null);

  const refresh = React.useCallback(() => {
    if (!enabled) return;
    setLoading(true);
    setError(null);
    listConfigVersions()
      .then((v) => setVersions(v))
      .catch((e) => setError(graphqlErrorMessage(e)))
      .finally(() => setLoading(false));
  }, [enabled]);

  useEffect(refresh, [refresh]);

  // Short, intuitive suffixes (profile names are capped at 50 chars):
  //   __pii_stop    initiating, redactcopy_and_stop
  //   __pii_go      initiating, redactcopy_and_continue
  //   __pii_target  companion (processes the redacted copy)
  const suffix = tokenize ? '__pii_tokens' : mode.value === 'redactcopy_and_stop' ? '__pii_stop' : '__pii_go';
  // Truncate the base so the full name (with the longest suffix) stays <= 50.
  const maxBase = 50 - '__pii_target'.length;
  const baseTrunc = base ? base.value.slice(0, maxBase) : '';
  const initiatingName = base ? `${baseTrunc}${suffix}` : '';
  const companionName = base ? `${baseTrunc}__pii_target` : '';

  async function createTokenizeProfile() {
    if (!base) return;
    if (!tokenizerFunctionArn) {
      setError('The feature API did not report the tokenizer ARN. Update the extension to a version with tokenize-and-restore mode.');
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const baseConfig = await getConfig(base.value);
      const built = tokenizeProfile(baseConfig, tokenizerFunctionArn, {
        methods: methods.map((m) => m.value),
        imageMode: imageMode.value as 'text_only' | 'masked',
        customPatterns,
        llmModelId: model.value,
      });
      const saveWarnings = await saveConfigVersion(
        initiatingName,
        built.config,
        `PII tokenize-and-restore of ${base.value} — tokens after OCR, restored results at the end.`,
        base.value,
      );
      setResult({
        initiating: initiatingName,
        companion: '',
        warnings: [...new Set([...(hookOnlyWarning ? [hookOnlyWarning] : []), ...built.warnings, ...saveWarnings])],
      });
      refresh();
    } catch (e) {
      setError(graphqlErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function createPair() {
    if (!base) return;
    if (tokenize) return createTokenizeProfile();
    if (!hookFunctionArn) {
      setError(
        'The feature API did not report the hook function ARN. Reload the page; if it persists, check the feature stack deployed cleanly.',
      );
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      // Fetch the base config once; both derived versions start from it.
      const baseConfig = await getConfig(base.value);

      const companion = companionConfig(baseConfig);
      const companionWarnings = await saveConfigVersion(
        companionName,
        companion,
        `PII companion of ${base.value} — processes the redacted copy (preprocessing off).`,
        base.value,
      );

      // Initiating: base + a GENERIC preprocessing hook (single, flat: arn/args
      // live directly on the preprocessing section). The hook reads all its PII
      // settings from `args` (keeping the step reusable for any job). onError=fail
      // for stop mode (fail closed — never leak PII), else continue. The hook ARN
      // comes from the feature API's /config (GET).
      const args = [
        { key: 'mode', value: mode.value },
        { key: 'companion_config_version', value: companionName },
        { key: 'model_id', value: model.value },
        {
          key: 'model_provider',
          value: model.value.includes('nova') ? 'amazon' : 'anthropic',
        },
        { key: 'redaction_mode', value: redaction.value },
        { key: 'store_mapping', value: storeMapping ? 'true' : 'false' },
      ];
      const initiating = {
        ...baseConfig,
        preprocessing: {
          enabled: true,
          featureId: HOOK_FEATURE_ID,
          arn: hookFunctionArn,
          onError: mode.value === 'redactcopy_and_stop' ? 'fail' : 'continue',
          args,
        },
      };
      const initiatingWarnings = await saveConfigVersion(
        initiatingName,
        initiating,
        `PII ${mode.label} of ${base.value} — redacts before processing.`,
        base.value,
      );

      setResult({
        initiating: initiatingName,
        companion: companionName,
        // Both profiles are cloned from one base, so a warning about the base's
        // settings comes back from both saves; show it once.
        warnings: [...new Set([...(hookOnlyWarning ? [hookOnlyWarning] : []), ...companionWarnings, ...initiatingWarnings])],
      });
      refresh();
    } catch (e) {
      setError(graphqlErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function activate() {
    if (!result) return;
    setBusy(true);
    setError(null);
    try {
      await activateVersion(result.initiating);
      refresh();
    } catch (e) {
      setError(graphqlErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  if (!enabled) {
    return (
      <Alert type="info" header="Subscription not active">
        Activate the subscription to configure PII redaction.
      </Alert>
    );
  }

  const versionOptions: Opt[] = versions
    // Don't offer feature-derived versions as a base (avoid nesting).
    .filter((v) => !/__pii_(stop|go|target|tokens)$/.test(v.versionName))
    .map((v) => ({
      value: v.versionName,
      label: v.versionName + (v.isActive ? ' (active)' : ''),
      description: v.description,
    }));

  return (
    <Container
      header={
        <Header
          variant="h2"
          description="Create a matched pair of configuration profiles that redact PII before processing, cloned from one of your existing profiles."
          actions={
            <Button
              iconName="refresh"
              onClick={refresh}
              disabled={busy}
              ariaLabel="Refresh configuration profiles"
            />
          }
        >
          Config Pairing
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" header="Could not complete" dismissible onDismiss={() => setError(null)}>
            {error}
          </Alert>
        )}

        {loading ? (
          <Spinner />
        ) : (
          <SpaceBetween size="l">
            <FormField
              label="Base configuration profile"
              description="Your existing working config. The pair is cloned from this so your extraction settings are preserved."
            >
              <Select
                selectedOption={base}
                onChange={({ detail }) => setBase(detail.selectedOption as Opt)}
                options={versionOptions}
                placeholder="Choose a configuration profile to protect"
                empty="No eligible configuration profiles found"
              />
            </FormField>
            {hookOnlyWarning && (
              <Alert type="warning" header="Hook-only base profile">
                {hookOnlyWarning}{' '}
                <Link external href={HOOK_ONLY_DOCS_URL}>
                  What a hook-only profile does not cover
                </Link>
              </Alert>
            )}

            <FormField label="Mode">
              <Select
                selectedOption={mode}
                onChange={({ detail }) => setMode(detail.selectedOption as Opt)}
                options={MODE_OPTIONS}
              />
            </FormField>

            {tokenize && (
              <>
                <FormField
                  label="Detection methods"
                  description="Results of the selected methods are merged. Leave LLM off when no PII may reach a model."
                  errorText={methods.length === 0 ? 'Select at least one method.' : undefined}
                >
                  <Multiselect
                    selectedOptions={methods}
                    onChange={({ detail }) => setMethods(detail.selectedOptions as Opt[])}
                    options={METHOD_OPTIONS}
                  />
                </FormField>
                {llmSelected && (
                  <FormField
                    label="LLM detection model"
                    description="The model the LLM method sends each page's text to. Claude Haiku is the default."
                  >
                    <Select
                      selectedOption={model}
                      onChange={({ detail }) => setModel(detail.selectedOption as Opt)}
                      options={modelOptions}
                    />
                  </FormField>
                )}
                <FormField label="Page images models receive">
                  <Select
                    selectedOption={imageMode}
                    onChange={({ detail }) => setImageMode(detail.selectedOption as Opt)}
                    options={IMAGE_MODE_OPTIONS}
                  />
                </FormField>
                <FormField
                  label="Custom regex patterns (optional)"
                  description='JSON list, for example [{"name": "member_id", "pattern": "MB-\\d{6}", "entityType": "MEMBER_ID"}]. A group named value limits the token to that group. Checked again, with timing probes, when a document is processed. Used only when Regex patterns is selected.'
                  errorText={patternProblems.length > 0 ? patternProblems.join(' ') : undefined}
                  warningText={patternWarnings.length > 0 ? patternWarnings.join(' ') : undefined}
                >
                  <Textarea value={customPatterns} disabled={!regexSelected} onChange={({ detail }) => setCustomPatterns(detail.value)} rows={4} />
                </FormField>
              </>
            )}

            {!tokenize && (
            <FormField
              label="PII detection model"
              description="Runs a detection pass per page before processing. Claude Haiku is the default (large output budget for dense forms)."
            >
              <Select
                selectedOption={model}
                onChange={({ detail }) => setModel(detail.selectedOption as Opt)}
                options={modelOptions}
              />
            </FormField>

            )}

            {!tokenize && (
            <>
            <FormField label="Redaction style">
              <Select
                selectedOption={redaction}
                onChange={({ detail }) => setRedaction(detail.selectedOption as Opt)}
                options={REDACTION_OPTIONS}
              />
            </FormField>

            <FormField
              label="Store PII mapping (sensitive)"
              description="When synthetic redaction is used, save the original→fake value map so it can be viewed in the Redaction Report. The mapping IS real PII (a re-identification key); it is encrypted and shown only to users with access to the original's configuration profile. Off by default."
            >
              <Checkbox
                checked={storeMapping}
                onChange={({ detail }) => setStoreMapping(detail.checked)}
                disabled={redaction.value !== 'synthetic'}
              >
                Store original→synthetic mapping for this pair
              </Checkbox>
            </FormField>
            </>
            )}

            {base && tokenize && (
              <Box variant="p" color="text-body-secondary">
                Will create <b>{initiatingName}</b>, non-active. Documents uploaded under it
                are tokenized after OCR and processed as tokens.
              </Box>
            )}
            {base && !tokenize && (
              <Box variant="p" color="text-body-secondary">
                Will create <b>{initiatingName}</b> (initiating, with redaction) and{' '}
                <b>{companionName}</b> (companion, processes the redacted copy). Both
                start non-active.
              </Box>
            )}

            <SpaceBetween size="xs" direction="horizontal">
              <Button
                variant="primary"
                onClick={createPair}
                loading={busy}
                disabled={!base || (tokenize && (methods.length === 0 || patternProblems.length > 0))}
              >
                {/* "Save", not "Create": the story harness's commit guard refuses a Create
                    only inside a dialog, and this form is a page. */}
                {tokenize ? 'Save tokenize profile' : 'Save config pair'}
              </Button>
            </SpaceBetween>

            {result && (
              <Alert type="success" header={result.companion ? 'Config pair created (non-active)' : 'Tokenize profile created (non-active)'}>
                <SpaceBetween size="s">
                  <div>
                    <StatusIndicator type="success" /> {result.companion ? 'Initiating' : 'Profile'}:{' '}
                    <b>{result.initiating}</b>
                    {result.companion && (
                      <>
                        <br />
                        <StatusIndicator type="success" /> Companion: <b>{result.companion}</b>
                      </>
                    )}
                  </div>
                  {result.warnings.length > 0 && (
                    <Alert type="warning" header="Saved, with warnings">
                      <ul>
                        {result.warnings.map((w) => (
                          <li key={w}>{w}</li>
                        ))}
                      </ul>
                    </Alert>
                  )}
                  {!result.companion && (
                    <Box>
                      Activate the profile to start tokenizing. Restored extraction results are
                      written to the extension&apos;s restricted bucket; reviewers in the PiiRevealer
                      group can show real values in the section editor.
                    </Box>
                  )}
                  {result.companion && (
                  <Box>
                    Activate the initiating profile to start redacting. Documents
                    uploaded under it are redacted first; the redacted copy is
                    processed under the companion profile. A document that upload
                    metadata, a prefix mapping or an attribute mapping routes to
                    another profile is not redacted.
                  </Box>
                  )}
                  <Button onClick={activate} loading={busy}>
                    Activate {result.initiating}
                  </Button>
                </SpaceBetween>
              </Alert>
            )}
          </SpaceBetween>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default ConfigPairingView;
