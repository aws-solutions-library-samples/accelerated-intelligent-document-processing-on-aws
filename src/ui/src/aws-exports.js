// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Values come from runtime-config.json (see ../runtime-config.ts); in
// development they fall back to src/ui/.env.

import { getRuntimeConfig } from './runtime-config';

// Stack values come from ./runtime-config.json, loaded by index.tsx before this
// module is evaluated (it is reached only through ./main).
const rc = getRuntimeConfig();
const VITE_USER_POOL_ID = rc.userPoolId;
const VITE_USER_POOL_CLIENT_ID = rc.userPoolClientId;
const VITE_IDENTITY_POOL_ID = rc.identityPoolId;
// REST API base URL + Lambda streaming endpoint. The thin REST client
// (src/api/) posts queries/mutations to ${apiBaseUrl}/op/<field>;
// chat streams come from streamUrl.
const VITE_API_BASE_URL = rc.apiBaseUrl;
const VITE_STREAM_URL = rc.streamUrl;
const VITE_AWS_REGION = rc.region;
const VITE_COGNITO_DOMAIN = rc.cognitoDomain;
const VITE_EXTERNAL_IDP_NAME = rc.externalIdpName;
const VITE_CLOUDFRONT_DOMAIN = rc.cloudFrontDomain;

export const apiBaseUrl = VITE_API_BASE_URL || '';
export const streamUrl = VITE_STREAM_URL || '';
export const awsRegion = VITE_AWS_REGION;

// Build OAuth config only when an external IdP is configured.
// Cognito matches redirect_uri case-sensitively against its registered
// callback/logout URLs, but browsers normalize the host portion of a URL
// to lowercase. Lowercasing the full URL keeps Amplify's request aligned
// with what the browser actually presents (ALB DNS names embed the stack
// name and can otherwise be mixed-case).
const redirectUrl = (VITE_CLOUDFRONT_DOMAIN || window.location.origin + '/').toLowerCase();
const oauthConfig =
  VITE_EXTERNAL_IDP_NAME && VITE_COGNITO_DOMAIN
    ? {
        domain: VITE_COGNITO_DOMAIN,
        scope: ['openid', 'email', 'phone', 'profile'],
        redirectSignIn: redirectUrl,
        redirectSignOut: redirectUrl,
        responseType: 'code',
      }
    : {};

const awsmobile = {
  aws_project_region: VITE_AWS_REGION,
  aws_cognito_identity_pool_id: VITE_IDENTITY_POOL_ID,
  aws_cognito_region: VITE_AWS_REGION,
  aws_user_pools_id: VITE_USER_POOL_ID,
  aws_user_pools_web_client_id: VITE_USER_POOL_CLIENT_ID,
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
