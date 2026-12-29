// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  Container,
  ExpandableSection,
  Header,
  KeyValuePairs,
  SpaceBetween,
  Spinner,
  StatusIndicator,
  Table,
} from '@cloudscape-design/components';

import type { ApiClient } from './api';
import type { ClaimDetailResponse, RuleResult } from './types';
import { STATUS_META, recommendationIndicator, recommendationMessage } from './statusMeta';
import HostMarkdown from './HostMarkdown';
import { errorText, defineMessages, type NoMessageValues, type Text } from './i18n.generated';
import { messages as common } from './commonMessages';

const messages = defineMessages<{
  backToClaims: NoMessageValues;
  claimStatus: NoMessageValues;
  policySection: { readonly policyType: string | number; readonly passCount: string | number; readonly totalRules: string | number };
  columnRule: NoMessageValues;
  columnRecommendation: NoMessageValues;
  columnPages: NoMessageValues;
  columnReasoning: NoMessageValues;
  noRuleResults: NoMessageValues;
  fullSummary: NoMessageValues;
}>({
  backToClaims: {
    id: 'extensions.sampleHealthInsuranceReview.detail.back',
    defaultMessage: 'Back to claims',
    description: 'Button at the top of the page of one claim that goes back to the table of claims.',
  },
  claimStatus: {
    id: 'extensions.sampleHealthInsuranceReview.detail.claimStatus',
    defaultMessage: 'Claim status',
    description: 'Label, on the page of one claim, of the status of the claim (such as Clean claim).',
  },
  policySection: {
    id: 'extensions.sampleHealthInsuranceReview.detail.policySection',
    defaultMessage: '{policyType} ({passCount}/{totalRules} pass)',
    description: 'Heading of a section of the page of one claim, for one type of policy. {policyType} is the name of the policy type as the document set defines it: keep it as it is. {passCount} is the number of its rules that passed and {totalRules} the number of its rules, such as 3/4.',
  },
  columnRule: {
    id: 'extensions.sampleHealthInsuranceReview.detail.rule',
    defaultMessage: 'Rule',
    description: 'Column header of the table of rules on the page of one claim: the name of the validation rule.',
  },
  columnRecommendation: {
    id: 'extensions.sampleHealthInsuranceReview.detail.recommendation',
    defaultMessage: 'Recommendation',
    description: 'Column header of the table of rules on the page of one claim: the result of the rule (Pass, Fail or Information Not Found).',
  },
  columnPages: {
    id: 'extensions.sampleHealthInsuranceReview.detail.pages',
    defaultMessage: 'Supporting pages',
    description: 'Column header of the table of rules on the page of one claim: the pages of the document that support the result.',
  },
  columnReasoning: {
    id: 'extensions.sampleHealthInsuranceReview.detail.reasoning',
    defaultMessage: 'Reasoning',
    description: 'Column header of the table of rules on the page of one claim: the explanation of the result.',
  },
  noRuleResults: {
    id: 'extensions.sampleHealthInsuranceReview.detail.noRuleResults',
    defaultMessage: 'No rule results',
    description: 'Text of the empty table of rules, on the page of one claim, when a policy type has no rule result.',
  },
  fullSummary: {
    id: 'extensions.sampleHealthInsuranceReview.detail.fullSummary',
    defaultMessage: 'Full markdown summary',
    description: 'Title of an expandable section, on the page of one claim, that shows the whole rule-validation summary written in markdown.',
  },
});

interface ClaimDetailProps {
  api: ApiClient;
  docId: string;
  text: Text;
  onBack: () => void;
}

const ClaimDetail: React.FC<ClaimDetailProps> = ({ api, docId, text, onBack }) => {
  const [detail, setDetail] = useState<ClaimDetailResponse | null>(null);
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [d, md] = await Promise.all([
        api.getClaim(docId),
        api.getClaimMarkdown(docId).catch(() => null),
      ]);
      setDetail(d);
      setMarkdown(md);
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  }, [api, docId]);

  useEffect(() => {
    load();
  }, [load]);

  const meta = detail ? STATUS_META[detail.status] : null;

  return (
    <Container
      header={
        <Header
          variant="h2"
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={onBack}>{text.t(messages.backToClaims)}</Button>
              <Button iconName="refresh" onClick={load} loading={loading} />
            </SpaceBetween>
          }
        >
          {docId}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {loading && !detail && <Spinner />}
        {error !== null && <Alert type="error">{errorText(text, error)}</Alert>}
        {detail && meta && (
          <>
            <ColumnLayout columns={2} variant="text-grid">
              <Box>
                <Box variant="awsui-key-label">{text.t(messages.claimStatus)}</Box>
                <StatusIndicator type={meta.indicator}>{text.t(meta.label)}</StatusIndicator>
              </Box>
              <KeyValuePairs
                columns={1}
                items={[
                  {
                    label: text.t(common.columnTotalRules),
                    value: text.number(detail.totalRules),
                  },
                  {
                    label: text.t(common.columnCounts),
                    value: text.t(common.countsValue, {
                      pass: text.number(detail.passCount),
                      fail: text.number(detail.failCount),
                      notFound: text.number(detail.notFoundCount),
                    }),
                  },
                  {
                    label: text.t(common.columnPolicyTypes),
                    value: detail.policyTypes.join(', ') || '—',
                  },
                  {
                    label: text.t(common.columnUpdated),
                    value: detail.updatedAt
                      ? text.date(detail.updatedAt)
                      : '—',
                  },
                ]}
              />
            </ColumnLayout>

            {detail.ruleDetails &&
              Object.entries(detail.ruleDetails).map(([policyType, rd]) => (
                <ExpandableSection
                  key={policyType}
                  defaultExpanded
                  headerText={text.t(messages.policySection, {
                    policyType,
                    passCount: text.number(rd.pass_count),
                    totalRules: text.number(rd.total_rules),
                  })}
                >
                  <Table<RuleResult>
                    variant="embedded"
                    items={rd.rules || []}
                    columnDefinitions={[
                      {
                        id: 'rule',
                        header: text.t(messages.columnRule),
                        cell: (r) => r.rule,
                        width: 320,
                      },
                      {
                        id: 'recommendation',
                        header: text.t(messages.columnRecommendation),
                        cell: (r) => {
                          const ind = recommendationIndicator(r.recommendation);
                          const known = recommendationMessage(r.recommendation);
                          return (
                            <StatusIndicator type={ind}>
                              {known ? text.t(known) : r.recommendation}
                            </StatusIndicator>
                          );
                        },
                      },
                      {
                        id: 'pages',
                        header: text.t(messages.columnPages),
                        cell: (r) => (r.supporting_pages || []).join(', ') || '—',
                      },
                      {
                        id: 'reasoning',
                        header: text.t(messages.columnReasoning),
                        cell: (r) => r.reasoning,
                      },
                    ]}
                    empty={<Box>{text.t(messages.noRuleResults)}</Box>}
                  />
                </ExpandableSection>
              ))}

            {markdown && (
              <ExpandableSection headerText={text.t(messages.fullSummary)}>
                {/* Rendered via the host's SafeMarkdown (window.IdpFeatureHost)
                    so the rule-validation summary's embedded HTML (<style>,
                    <colgroup>, color <span>s, GFM tables) and any
                    document-derived content are rendered through the host's
                    XSS-sanitized pipeline. Falls back to preformatted text on
                    older hosts. */}
                {/* Constrain height; the summary can be long. */}
                <div style={{ maxHeight: 600, overflow: 'auto' }}>
                  <HostMarkdown>{markdown}</HostMarkdown>
                </div>
              </ExpandableSection>
            )}
          </>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default ClaimDetail;
