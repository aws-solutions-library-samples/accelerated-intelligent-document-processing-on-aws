// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useEffect } from 'react';

import { SSMClient, GetParameterCommand, type SSMClientConfig } from '@aws-sdk/client-ssm';
// import { useState, useEffect } from 'react';
import awsExports from '../aws-exports';
import { getRuntimeConfig } from '../runtime-config';

const PARAMETER_NAME = getRuntimeConfig().settingsParameter;

const useParameterStore = (creds: unknown): Record<string, unknown> => {
  const [settings, setSettings] = useState({});

  const refreshSettings = async (credentials: SSMClientConfig['credentials']) => {
    let idpSettings = {};

    if (credentials) {
      const ssmClient = new SSMClient({ credentials, region: awsExports.aws_project_region as string });
      const getParameterCmd = new GetParameterCommand({ Name: PARAMETER_NAME });
      const response = await ssmClient.send(getParameterCmd);
      if (response.Parameter?.Value) {
        idpSettings = JSON.parse(response.Parameter.Value);
        console.log(response.Parameter.Value);
      }
    }
    setSettings(idpSettings);
  };

  useEffect(() => {
    refreshSettings(creds as SSMClientConfig['credentials']);
  }, [creds]);

  return settings;
};

export default useParameterStore;
