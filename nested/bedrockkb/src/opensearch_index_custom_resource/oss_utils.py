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
import re
from time import monotonic, sleep

from aws_lambda_powertools import Logger
from opensearchpy import AuthorizationException, NotFoundError
from opensearchpy import ConnectionError as OpenSearchConnectionError

logger = Logger(
    service="amazon_bedrock_knowledge_base_infra_setup_lambda",
    level=os.environ.get("LOG_LEVEL", "INFO"),
)

MODEL_ID_TO_INDEX_REQUEST_MAP = {
    "amazon.titan-embed-text-v2:0": {
        "settings": {"index": {"knn": True, "knn.algo_param.ef_search": 512}},
        "mappings": {
            "properties": {
                "bedrock-knowledge-base-default-vector": {
                    "type": "knn_vector",
                    "dimension": 1024,
                    "method": {
                        "name": "hnsw",
                        "engine": "faiss",
                        "parameters": {"ef_construction": 512, "m": 16},
                        "space_type": "l2",
                    },
                },
                "AMAZON_BEDROCK_METADATA": {"type": "text", "index": "false"},
                "AMAZON_BEDROCK_TEXT_CHUNK": {"type": "text", "index": "true"},
            }
        },
    },
    "amazon.titan-embed-text-v1": {
        "settings": {"index": {"knn": True, "knn.algo_param.ef_search": 512}},
        "mappings": {
            "properties": {
                "bedrock-knowledge-base-default-vector": {
                    "type": "knn_vector",
                    "dimension": 1536,
                    "method": {
                        "name": "hnsw",
                        "engine": "faiss",
                        "parameters": {"ef_construction": 512, "m": 16},
                        "space_type": "l2",
                    },
                },
                "AMAZON_BEDROCK_METADATA": {"type": "text", "index": "false"},
                "AMAZON_BEDROCK_TEXT_CHUNK": {"type": "text", "index": "true"},
            }
        },
    },
    "cohere.embed-english-v3": {
        "settings": {"index": {"knn": True, "knn.algo_param.ef_search": 512}},
        "mappings": {
            "properties": {
                "bedrock-knowledge-base-default-vector": {
                    "type": "knn_vector",
                    "dimension": 1024,
                    "method": {
                        "name": "hnsw",
                        "engine": "faiss",
                        "parameters": {"ef_construction": 512, "m": 16},
                        "space_type": "l2",
                    },
                },
                "AMAZON_BEDROCK_METADATA": {"type": "text", "index": "false"},
                "AMAZON_BEDROCK_TEXT_CHUNK": {"type": "text", "index": "true"},
            }
        },
    },
    "cohere.embed-multilingual-v3": {
        "settings": {"index": {"knn": True, "knn.algo_param.ef_search": 512}},
        "mappings": {
            "properties": {
                "bedrock-knowledge-base-default-vector": {
                    "type": "knn_vector",
                    "dimension": 1024,
                    "method": {
                        "name": "hnsw",
                        "engine": "faiss",
                        "parameters": {"ef_construction": 512, "m": 16},
                        "space_type": "l2",
                    },
                },
                "AMAZON_BEDROCK_METADATA": {"type": "text", "index": "false"},
                "AMAZON_BEDROCK_TEXT_CHUNK": {"type": "text", "index": "true"},
            }
        },
    },
}

def create_index(oss_http_client, index_name, request_body):
    return oss_http_client.indices.create(index_name, body=request_body)


def index_exists(oss_http_client, index_name):
    """Whether an index of this name is already in the collection."""
    return bool(oss_http_client.indices.exists(index=index_name))


#: How long a data access policy the stack has just made or changed may take to admit
#: this function's role. The handler used to wait 120 seconds after editing the policy
#: itself; this waits only as long as the service needs.
ACCESS_WAIT_SECONDS = 300
ACCESS_POLL_SECONDS = 10


def wait_for_index_access(oss_http_client, index_name):
    """Whether the index exists, once the collection lets this role ask.

    The template grants this function's role in the data access policy, and
    CloudFormation or Terraform makes or changes that policy just before this
    resource runs, so the first requests can be refused (403) until the change
    takes effect, and a collection endpoint made moments earlier may not answer
    yet. Both are retried; any other error, or either one lasting beyond
    ``ACCESS_WAIT_SECONDS``, is raised.
    """
    deadline = monotonic() + ACCESS_WAIT_SECONDS
    while True:
        try:
            return index_exists(oss_http_client, index_name)
        except (AuthorizationException, OpenSearchConnectionError) as e:
            if monotonic() >= deadline:
                raise
            logger.info(
                "Collection refused or did not answer the request ({}); waiting for "
                "the data access policy and the endpoint to take effect".format(e)
            )
            sleep(ACCESS_POLL_SECONDS)


def create_index_with_retries(oss_http_client, index_name, request_body):
    attempts = 0
    while attempts < 10:
        try:
            response = create_index(oss_http_client, index_name, request_body)
            logger.info(response)
            logger.info(
                "Created index {}, sleeping for 2 minutes for index to get ready".format(index_name)
            )
            sleep(120)
            return response
        except Exception as e:
            if "resource_already_exists_exception" in str(e):
                # Made by an earlier attempt of this request, or concurrently: done.
                logger.info("Index {} already exists".format(index_name))
                return None
            logger.info("Caught: " + str(e))
            logger.info("Sleeping for 10 seconds and retrying.")
            sleep(10)
            attempts += 1
            if attempts == 10:
                raise e


def delete_index_if_present(oss_http_client, index_name):
    try:
        response = oss_http_client.indices.delete(index=index_name)
        logger.info(response)
        logger.info("Deleted index {}, sleeping for 1 min".format(index_name))
        sleep(60)
        return response
    except NotFoundError:
        logger.info("Index {} not found, skipping deletion".format(index_name))
    except Exception as e:
        logger.info("Deletion of index {} failed, reason: {}".format(index_name, e))


def get_host_from_collection_endpoint(collection_endpoint):
    return re.sub(r"https?://", "", collection_endpoint)
