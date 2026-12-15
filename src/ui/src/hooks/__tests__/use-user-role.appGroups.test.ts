// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * `APP_GROUPS` must be every role group the stack creates.
 *
 * It is no longer only a filter for the federated-refresh heuristic. `hasNoRole` is
 * computed from it and gates the **entire application**, so a group omitted here is
 * a lockout rather than a missing convenience flag — and the lockout is invisible
 * from the server's side, because the dispatcher's required-groups manifest is
 * generated from `template.yaml` and would have granted that group all eleven
 * `ANY_GROUP` operations. Its members would be told "your account has not been
 * granted access yet" while holding a role that works, which is strictly worse than
 * the fall-through to the Viewer navigation that preceded the flag.
 *
 * Adding a Cognito group is a supported extension (see "Adding New Roles" in
 * docs/rbac.md), so this reads the template rather than restating the five names: a
 * sixth group fails here, which is the whole point. The backend equivalent is
 * `generate_api_rbac_manifest.cognito_group_names`, and `roleGroupNames` below repeats
 * its extraction step for step — one fact, read from one place, checked in both
 * languages, with a case below for each placement of a capability marker.
 */

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { APP_GROUPS } from '../use-user-role';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../..');

const RESOURCE_LINE = /^ {2}[A-Za-z0-9]+:\s*$/gm;

/**
 * The literal `GroupName` of every role `AWS::Cognito::UserPoolGroup` in `text`:
 * the same extraction as generate_api_rbac_manifest.cognito_group_names, step for
 * step. A capability group (`idp:group-kind: capability`) grants a permission, not
 * a role, so it is left out, and its marker is looked for in the whole resource
 * block, from the logical-id line to the next resource, because Metadata may sit
 * above or below Type.
 */
export const roleGroupNames = (text: string): string[] => {
  const names: string[] = [];
  const marker = /Type:\s*AWS::Cognito::UserPoolGroup\b/g;
  let match = marker.exec(text);
  while (match !== null) {
    const typeEnd = match.index + match[0].length;
    const rest = text.slice(typeEnd);
    // A `!Ref` value belongs to a group ATTACHMENT, not a group, and does not match.
    const group = /GroupName:\s*([A-Za-z]\w*)\s*$/m.exec(rest);
    if (group) {
      const starts = [...text.slice(0, match.index).matchAll(RESOURCE_LINE)];
      const blockStart = starts.length > 0 ? (starts[starts.length - 1].index ?? 0) : 0;
      const after = new RegExp(RESOURCE_LINE.source, 'm').exec(rest);
      const blockEnd = typeEnd + (after ? after.index : rest.length);
      const capability = /^\s+idp:group-kind:\s*capability\s*$/m.test(text.slice(blockStart, blockEnd));
      if (!capability) names.push(group[1]);
    }
    match = marker.exec(text);
  }
  return names.sort();
};

const templateGroupNames = (): string[] => roleGroupNames(readFileSync(resolve(repoRoot, 'template.yaml'), 'utf8'));

describe('APP_GROUPS', () => {
  it('lists exactly the Cognito groups template.yaml creates', () => {
    const fromTemplate = templateGroupNames();
    // Floor check: a broken regex returning nothing would make the comparison pass
    // vacuously the moment APP_GROUPS were also emptied.
    expect(fromTemplate.length).toBeGreaterThanOrEqual(5);
    expect([...APP_GROUPS].sort()).toEqual(fromTemplate);
  });
});

describe('roleGroupNames', () => {
  it('leaves out a capability group whether its Metadata sits above or below Type', () => {
    const text = [
      'Resources:',
      '  ReviewerGroup:',
      '    Type: AWS::Cognito::UserPoolGroup',
      '    Properties:',
      '      GroupName: Reviewer',
      '  RevealerAbove:',
      '    Metadata:',
      '      idp:group-kind: capability',
      '    Type: AWS::Cognito::UserPoolGroup',
      '    Properties:',
      '      GroupName: RevealerA',
      '  RevealerBelow:',
      '    Type: AWS::Cognito::UserPoolGroup',
      '    Properties:',
      '      GroupName: RevealerB',
      '    Metadata:',
      '      idp:group-kind: capability',
      '  AuthorGroup:',
      '    Type: AWS::Cognito::UserPoolGroup',
      '    Properties:',
      '      GroupName: Author',
      '',
    ].join('\n');
    expect(roleGroupNames(text)).toEqual(['Author', 'Reviewer']);
  });
});
