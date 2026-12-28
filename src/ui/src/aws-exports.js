// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Values come from ./runtime-config.json (see ./runtime-config.ts), loaded by
// index.tsx before this module is evaluated: it is reached only through ./main.
// In development they fall back to src/ui/.env.

import { getRuntimeConfig } from './runtime-config';

const {
  userPoolId,
  userPoolClientId,
  identityPoolId,
  apiBaseUrl: configuredApiBaseUrl,
  streamUrl: configuredStreamUrl,
  region,
  cognitoDomain,
  externalIdpName,
  cloudFrontDomain,
} = getRuntimeConfig();

// REST API base URL + Lambda streaming endpoint. The thin REST client
// (src/api/) posts queries/mutations to ${apiBaseUrl}/op/<field>; chat streams
// come from streamUrl (empty when chat uses REST polling).
export const apiBaseUrl = configuredApiBaseUrl || '';
export const streamUrl = configuredStreamUrl || '';
export const awsRegion = region;

// Build OAuth config only when an external IdP is configured.
// Cognito matches redirect_uri case-sensitively against its registered
// callback/logout URLs, but browsers normalize the host portion of a URL
// to lowercase. Lowercasing the full URL keeps Amplify's request aligned
// with what the browser actually presents (ALB DNS names embed the stack
// name and can otherwise be mixed-case).
const redirectUrl = (cloudFrontDomain || window.location.origin + '/').toLowerCase();
const oauthConfig =
  externalIdpName && cognitoDomain
    ? {
        domain: cognitoDomain,
        scope: ['openid', 'email', 'phone', 'profile'],
        redirectSignIn: redirectUrl,
        redirectSignOut: redirectUrl,
        responseType: 'code',
      }
    : {};

const awsmobile = {
  aws_project_region: region,
  aws_cognito_identity_pool_id: identityPoolId,
  aws_cognito_region: region,
  aws_user_pools_id: userPoolId,
  aws_user_pools_web_client_id: userPoolClientId,
  oauth: oauthConfig,
  aws_cognito_login_mechanisms: ['PREFERRED_USERNAME'],
  aws_cognito_signup_attributes: ['EMAIL'],
  aws_cognito_mfa_configuration: 'OFF',
  aws_cognito_mfa_types: ['SMS'],
  aws_cognito_password_protection_settings: {
    passwordPolicyMinLength: 8,
    passwordPolicyCharacters: [],
  },
  aws_cognito_verification_mechanisms: ['EMAIL'],
};

export default awsmobile;
