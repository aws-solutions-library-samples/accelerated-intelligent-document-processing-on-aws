// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * GraphQL operation strings for the feature platform.
 *
 * These are raw strings rather than generated operations. The feature
 * platform's types and fields are declared in the schema of record
 * (nested/api-resolvers/src/api/schema.graphql) whether or not
 * `EnableFeaturePlatform` is on, and codegen emits their types, but these
 * operations are kept as plain strings so the feature platform UI does not
 * depend on a codegen run. Their result types in `types/feature-platform.ts` are
 * built from the generated schema types and from field lists that must match
 * these selection sets; `__tests__/feature-platform-drift.test.ts` validates each
 * operation against the schema and compares the selections with those lists, so
 * a field added here needs adding there too.
 *
 * Use with: `import { generateClient } from '../api/client-shim';`
 *           `client.graphql({ query: LIST_INSTALLED_FEATURES });`
 */

export const LIST_CATALOG_FEATURES = /* GraphQL */ `
  query ListCatalogFeatures {
    listCatalogFeatures {
      featureId
      displayName
      latestVersion
      iconUrl
      description
      translations {
        locale
        displayName
        description
      }
      docsUrl
      showInNav
      source
      productCode
      marketplaceListingUrl
      availableInRegion
      availableRegions
      installTool
      terraformUnavailable
    }
  }
`;

export const LIST_INSTALLED_FEATURES = /* GraphQL */ `
  query ListInstalledFeatures {
    listInstalledFeatures {
      featureId
      displayName
      installedVersion
      latestVersion
      updateAvailable
      stackName
      stackRegion
      stackId
      uiBundlePath
      featureApiEndpoint
      iconUrl
      installedAt
      installedBy
      deployer
      hostValues
      hostValueSource
    }
  }
`;

export const CHECK_FEATURE_ENTITLEMENT = /* GraphQL */ `
  query CheckFeatureEntitlement($featureId: String!) {
    checkFeatureEntitlement(featureId: $featureId) {
      featureId
      state
      expiresAt
      customerIdentifier
      productCode
      source
      licenseMode
      declaredLicenseMode
      catalogLicenseMode
      licenseModeMismatch
    }
  }
`;

export const GET_FEATURE_LAUNCH_URL = /* GraphQL */ `
  query GetFeatureLaunchUrl($featureId: String!, $version: String) {
    getFeatureLaunchUrl(featureId: $featureId, version: $version) {
      featureId
      version
      launchUrl
      templateUrl
      stackName
      parameters
      deploymentTool
      terraformRunnerEnabled
      terraformUnavailable
      cliCommand
    }
  }
`;

export const GET_EXTENSION_TERRAFORM_CONFIGURATION = /* GraphQL */ `
  query GetExtensionTerraformConfiguration($featureId: String!, $action: String!) {
    getExtensionTerraformConfiguration(featureId: $featureId, action: $action) {
      featureId
      action
      deploymentTool
      runnerEnabled
      version
      stackName
      moduleUrl
      moduleSha256
      files {
        name
        content
      }
      commands
      backendNote
      cliCommand
      activeRun {
        featureId
        runId
        action
        status
        version
        startedAt
        finishedAt
        startedBy
        message
        logLines
        nextLogToken
      }
    }
  }
`;

export const START_EXTENSION_TERRAFORM_RUN = /* GraphQL */ `
  mutation StartExtensionTerraformRun($featureId: String!, $action: String!) {
    startExtensionTerraformRun(featureId: $featureId, action: $action) {
      featureId
      runId
      action
      status
      version
      startedAt
      finishedAt
      startedBy
      message
      logLines
      nextLogToken
    }
  }
`;

export const GET_EXTENSION_TERRAFORM_RUN = /* GraphQL */ `
  query GetExtensionTerraformRun($featureId: String!, $runId: String, $logToken: String) {
    getExtensionTerraformRun(featureId: $featureId, runId: $runId, logToken: $logToken) {
      featureId
      runId
      action
      status
      version
      startedAt
      finishedAt
      startedBy
      message
      logLines
      nextLogToken
    }
  }
`;

export const SUBSCRIBE_FEATURE = /* GraphQL */ `
  mutation SubscribeFeature($featureId: String!, $returnUrl: String) {
    subscribeFeature(featureId: $featureId, returnUrl: $returnUrl) {
      featureId
      state
      expiresAt
      customerIdentifier
      productCode
      source
      marketplaceUrl
    }
  }
`;

export const UNSUBSCRIBE_FEATURE = /* GraphQL */ `
  mutation UnsubscribeFeature($featureId: String!) {
    unsubscribeFeature(featureId: $featureId) {
      featureId
      state
      expiresAt
      customerIdentifier
      productCode
      source
    }
  }
`;
