# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for Chat operations (mocked).
"""

from unittest.mock import MagicMock, patch

import pytest

from idp_sdk import IDPClient
from idp_sdk.models.chat import ChatResponse
from idp_sdk.operations.chat import ChatOperation


@pytest.mark.unit
class TestChatModels:
    """Test chat model dataclasses."""

    def test_chat_response_defaults(self):
        resp = ChatResponse(response="hello", session_id="s1")
        assert resp.response == "hello"
        assert resp.session_id == "s1"
        assert resp.agent_names == []

    def test_chat_response_with_agents(self):
        resp = ChatResponse(
            response="result",
            session_id="s2",
            agent_names=["Analytics Agent"],
        )
        assert resp.agent_names == ["Analytics Agent"]


@pytest.mark.unit
class TestChatOperationInit:
    """Test ChatOperation initialization."""

    def test_client_has_chat_operation(self):
        client = IDPClient(stack_name="test-stack")
        assert hasattr(client, "chat")
        assert isinstance(client.chat, ChatOperation)

    def test_chat_requires_stack(self):
        from idp_sdk.exceptions import IDPConfigurationError

        client = IDPClient()
        with pytest.raises(IDPConfigurationError):
            client.chat._get_processor()

    def test_chat_lazy_processor(self):
        client = IDPClient(stack_name="test-stack")
        assert client.chat._processor is None


@pytest.mark.unit
class TestChatProcessorSetupEnv:
    """Test ChatProcessor environment setup."""

    @patch("idp_sdk._core.chat_processor.StackInfo")
    def test_setup_env_sets_variables(self, mock_stack_info_cls):
        from idp_sdk._core.chat_processor import ChatProcessor

        # Mock StackInfo
        mock_info = MagicMock()
        mock_info.get_resources.return_value = {
            "LookupFunctionName": "IDP-LookupFn",
            "SettingsParameter": "IDP-Settings",
        }
        mock_info._get_stack_outputs.return_value = {
            "S3ReportingBucketName": "reporting-bucket",
            "ReportingDatabase": "idp_reporting_db",
        }
        mock_info.cfn.get_paginator.return_value.paginate.return_value = [
            {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "ConfigurationTable",
                        "PhysicalResourceId": "IDP-ConfigTable-ABC",
                    },
                    {
                        "LogicalResourceId": "TrackingTable",
                        "PhysicalResourceId": "IDP-TrackingTable-DEF",
                    },
                    {
                        "LogicalResourceId": "IdHelperChatMemoryTable",
                        "PhysicalResourceId": "IDP-MemoryTable-GHI",
                    },
                ]
            }
        ]
        # A host that publishes no revision 3 contract: read through CloudFormation.
        mock_info.contract_values.return_value = None
        mock_info.ssm.get_parameters.return_value = {"Parameters": []}
        mock_info.cfn.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Parameters": [
                        {"ParameterKey": "DataRetentionInDays", "ParameterValue": "30"}
                    ]
                }
            ]
        }
        mock_stack_info_cls.return_value = mock_info

        import os

        before = dict(os.environ)
        processor = ChatProcessor(stack_name="IDP", region="us-east-1")
        processor._setup_env()

        # Recorded for the agents' scope (deployment_env.agent_scope), and not
        # written to the process environment.
        env = processor._env
        assert env["AWS_STACK_NAME"] == "IDP"
        assert env["ATHENA_DATABASE"] == "idp_reporting_db"
        assert env["CONFIGURATION_TABLE_NAME"] == "IDP-ConfigTable-ABC"
        assert env["TRACKING_TABLE_NAME"] == "IDP-TrackingTable-DEF"
        assert env["ATHENA_OUTPUT_LOCATION"] == "s3://reporting-bucket/athena-results/"
        assert env["DATA_RETENTION_DAYS"] == "30"
        assert processor._env_ready is True
        assert dict(os.environ) == before

    @patch("idp_sdk._core.chat_processor.StackInfo")
    def test_a_host_publishing_the_contract_is_read_without_cloudformation(
        self, mock_stack_info_cls
    ):
        """Revision 3 publishes every value the agents need (#2963), so neither the
        stack's outputs nor its resources are read."""
        from idp_sdk._core.chat_processor import CHAT_CONTRACT, ChatProcessor

        mock_info = MagicMock()
        mock_info.get_resources.return_value = {
            "LookupFunctionName": "IDP-LookupFn",
            "SettingsParameter": "IDP-Settings",
        }
        published = {
            "ConfigurationTableName": "IDP-ConfigTable-SSM",
            "TrackingTableName": "IDP-TrackingTable-SSM",
            "IdHelperChatMemoryTableName": "IDP-MemoryTable-SSM",
            "ReportingBucketName": "reporting-bucket-ssm",
            "ReportingDatabaseName": "idp_reporting_db_ssm",
        }
        mock_info.contract_values.return_value = published
        # Revision 7 also publishes the retention period the chat keeps memory for.
        mock_info.ssm.get_parameters.return_value = {
            "Parameters": [
                {"Name": "/idp/IDP/ContractVersion", "Value": "1"},
                {"Name": "/idp/IDP/ContractRevision", "Value": "7"},
                {"Name": "/idp/IDP/DataRetentionInDays", "Value": "14"},
            ]
        }
        mock_stack_info_cls.return_value = mock_info

        import os

        before = dict(os.environ)
        processor = ChatProcessor(stack_name="IDP", region="us-east-1")
        processor._setup_env()
        env = processor._env

        assert sorted(mock_info.contract_values.call_args.args[0]) == sorted(
            CHAT_CONTRACT.values()
        )
        assert env["CONFIGURATION_TABLE_NAME"] == "IDP-ConfigTable-SSM"
        assert env["TRACKING_TABLE_NAME"] == "IDP-TrackingTable-SSM"
        assert env["ID_HELPER_CHAT_MEMORY_TABLE"] == "IDP-MemoryTable-SSM"
        assert env["ATHENA_DATABASE"] == "idp_reporting_db_ssm"
        assert (
            env["ATHENA_OUTPUT_LOCATION"] == "s3://reporting-bucket-ssm/athena-results/"
        )
        assert dict(os.environ) == before
        assert env["DATA_RETENTION_DAYS"] == "14"
        mock_info._get_stack_outputs.assert_not_called()
        mock_info.cfn.get_paginator.assert_not_called()
        mock_info.cfn.describe_stacks.assert_not_called()

    @patch("idp_sdk._core.chat_processor.StackInfo")
    def test_with_no_region_the_agents_get_the_region_boto3_resolves(
        self, mock_stack_info_cls, monkeypatch
    ):
        """The Region the stack lookup's client used, not a fresh session's.

        A fresh `boto3.Session()` ignores a Region given to
        `boto3.setup_default_session`, which the stack lookup honours, so the
        agents would call another Region's tables and models.
        """
        import os

        import boto3

        from idp_sdk._core.chat_processor import ChatProcessor

        mock_info = MagicMock()
        mock_info.get_resources.return_value = {}
        mock_info._get_stack_outputs.return_value = {}
        mock_info.cfn.get_paginator.return_value.paginate.return_value = []
        mock_info.contract_values.return_value = None
        mock_stack_info_cls.return_value = mock_info
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
        boto3.setup_default_session(region_name="eu-central-1")

        processor = ChatProcessor(stack_name="IDP")
        processor._setup_env()

        assert processor._env["AWS_REGION"] == "eu-central-1"
        assert processor._env["BEDROCK_REGION"] == "eu-central-1"
        assert os.environ["AWS_DEFAULT_REGION"] == "us-east-1"
        assert "BEDROCK_REGION" not in os.environ

    @patch("idp_sdk._core.chat_processor.StackInfo")
    def test_setup_env_cached(self, mock_stack_info_cls):
        from idp_sdk._core.chat_processor import ChatProcessor

        processor = ChatProcessor(stack_name="IDP")
        processor._env_ready = True

        processor._setup_env()

        # StackInfo should not be called if already set up
        mock_stack_info_cls.assert_not_called()


@pytest.mark.unit
class TestChatOperationSendMessage:
    """Test ChatOperation.send_message with mocked processor."""

    @patch("idp_sdk._core.chat_processor.ChatProcessor")
    def test_send_message(self, mock_processor_cls):
        mock_processor = MagicMock()
        mock_processor.send_message.return_value = ChatResponse(
            response="42 documents",
            session_id="sdk-abc123",
        )
        mock_processor_cls.return_value = mock_processor

        client = IDPClient(stack_name="test-stack")
        # Inject the mock
        client.chat._processor = mock_processor

        result = client.chat.send_message("how many documents?")

        assert isinstance(result, ChatResponse)
        assert result.response == "42 documents"
        assert result.session_id == "sdk-abc123"
        mock_processor.send_message.assert_called_once_with(
            prompt="how many documents?",
            session_id=None,
            enable_code_intelligence=False,
            enable_external_mcp_agents=False,
        )

    @patch("idp_sdk._core.chat_processor.ChatProcessor")
    def test_send_message_with_session(self, mock_processor_cls):
        mock_processor = MagicMock()
        mock_processor.send_message.return_value = ChatResponse(
            response="by type: W2=20, 1099=22",
            session_id="sdk-abc123",
        )
        mock_processor_cls.return_value = mock_processor

        client = IDPClient(stack_name="test-stack")
        client.chat._processor = mock_processor

        result = client.chat.send_message("break down by type", session_id="sdk-abc123")

        assert result.response == "by type: W2=20, 1099=22"
        mock_processor.send_message.assert_called_once_with(
            prompt="break down by type",
            session_id="sdk-abc123",
            enable_code_intelligence=False,
            enable_external_mcp_agents=False,
        )

    @patch("idp_sdk._core.chat_processor.ChatProcessor")
    def test_send_message_error_wraps_exception(self, mock_processor_cls):
        from idp_sdk.exceptions import IDPProcessingError

        mock_processor = MagicMock()
        mock_processor.send_message.side_effect = RuntimeError("bedrock down")
        mock_processor_cls.return_value = mock_processor

        client = IDPClient(stack_name="test-stack")
        client.chat._processor = mock_processor

        with pytest.raises(IDPProcessingError, match="Chat request failed"):
            client.chat.send_message("test")


@pytest.mark.unit
class TestChatOperationSessionErrors:
    """start_session and stream_message wrap a processor failure, and a refusal
    reaches the caller unwrapped, before anything is streamed."""

    @staticmethod
    def _client_with(processor):
        client = IDPClient(stack_name="test-stack")
        client.chat._processor = processor
        return client

    def test_start_session_wraps_a_processor_failure(self):
        from idp_sdk.exceptions import IDPProcessingError

        processor = MagicMock()
        processor.open_session.side_effect = RuntimeError("no orchestrator")
        client = self._client_with(processor)

        with pytest.raises(IDPProcessingError, match="Chat session could not start"):
            client.chat.start_session()

    def test_stream_message_wraps_a_processor_failure(self):
        from idp_sdk.exceptions import IDPProcessingError

        processor = MagicMock()
        processor.open_session.side_effect = RuntimeError("no orchestrator")
        client = self._client_with(processor)

        with pytest.raises(IDPProcessingError, match="Chat request failed"):
            client.chat.stream_message("test", session_id="sdk-abc123")
        processor.stream_events.assert_not_called()

    def test_stream_message_passes_a_refusal_through_unwrapped(self):
        from idp_sdk.exceptions import ChatSessionRefusedError

        processor = MagicMock()
        processor.open_session.side_effect = ChatSessionRefusedError("not ours")
        client = self._client_with(processor)

        with pytest.raises(ChatSessionRefusedError):
            client.chat.stream_message(
                "test", session_id="foreign-1", enable_external_mcp_agents=True
            )
        processor.stream_events.assert_not_called()
