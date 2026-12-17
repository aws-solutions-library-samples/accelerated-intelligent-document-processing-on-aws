# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this
# software and associated documentation files (the "Software"), to deal in the Software
# without restriction, including without limitation the rights to use, copy, modify,
# merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
# PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
# HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
# SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

import os

import boto3
from aws_lambda_powertools import Logger
from opensearchpy import OpenSearch, RequestsHttpConnection
from requests_aws4auth import AWS4Auth

logger = Logger(
    service="amazon_bedrock_knowledge_base_infra_setup_lambda",
    level=os.environ.get("LOG_LEVEL", "INFO"),
)


def get_session():
    return boto3.Session()


def get_credentials(session):
    return session.get_credentials()


def get_caller_id(sts_client):
    return sts_client.get_caller_identity()


def get_caller_arn(sts_client):
    logger.info("Getting caller arn")
    caller_id = get_caller_id(sts_client)
    caller_arn = caller_id["Arn"]
    logger.info("Caller arn: {}".format(caller_arn))
    return caller_arn


def get_sts_client(session, region):
    return session.client("sts", region_name=region)


def get_oss_client(session, region):
    return session.client("opensearchserverless", region_name=region)


def get_oss_http_client(session, region, host):
    credentials = get_credentials(session)
    access_key = credentials.access_key
    secret_key = credentials.secret_key
    session_token = credentials.token
    awsauth = AWS4Auth(access_key, secret_key, region, "aoss", session_token=session_token)

    return OpenSearch(
        hosts=[{"host": host, "port": 443}],
        http_auth=awsauth,
        use_ssl=True,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
        timeout=300,
    )


def get_rds_data_api_client(session, region):
    return session.client("rds-data", region_name=region)


def get_secret_manager_client(session, region):
    return session.client("secretsmanager", region_name=region)
