"""Unit tests for jobs_api Lambda function."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

# Add idp_common to path and import real Status
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../lib/idp_common_pkg"))
from idp_common.models import Status

# Mock idp_common before importing index
mock_document_service = MagicMock()
mock_job_service = MagicMock()
mock_docs_service_module = MagicMock()
mock_docs_service_module.create_document_service = MagicMock(return_value=mock_document_service)
mock_job_service_module = MagicMock()
mock_job_service_module.create_job_service = MagicMock(return_value=mock_job_service)
mock_models_module = MagicMock()
mock_models_module.Status = Status

sys.modules["idp_common"] = MagicMock()
sys.modules["idp_common.docs_service"] = mock_docs_service_module
sys.modules["idp_common.job_service"] = mock_job_service_module
sys.modules["idp_common.models"] = mock_models_module
sys.modules["idp_common.dynamodb"] = MagicMock()
sys.modules["idp_common.dynamodb.job_service"] = MagicMock()


@pytest.fixture(autouse=True)
def mock_env():
    """Set up environment variables for tests."""
    env_vars = {
        "STAGING_BUCKET_NAME": "test-staging-bucket",
        "OUTPUT_BUCKET_NAME": "test-output-bucket",
        "TRACKING_TABLE": "test-table",
        "DATA_RETENTION_IN_DAYS": "30",
        "MAX_FILE_SIZE_BYTES": "5368709120",
        "PRESIGNED_URL_EXPIRY_SECONDS": "900",
    }
    with patch.dict(os.environ, env_vars):
        yield


@pytest.fixture
def lambda_context():
    """Mock Lambda context."""
    context = MagicMock()
    context.request_id = "test-request-id"
    return context


@pytest.fixture
def mock_s3():
    """Mock S3 client."""
    with patch("index.s3_client") as mock:
        yield mock


@pytest.fixture
def job_svc():
    """Reset and return mock job service."""
    mock_job_service.reset_mock()
    with patch("index.job_service", mock_job_service):
        yield mock_job_service


class TestGetContentType:
    """Tests for get_content_type function."""

    def test_zip_content_type(self):
        """Test ZIP content type detection."""
        from index import get_content_type

        assert get_content_type("archive.zip") == "application/zip"
        assert get_content_type("ARCHIVE.ZIP") == "application/zip"

    def test_unsupported_file_type(self):
        """Test unsupported file type raises ValueError."""
        from index import get_content_type

        with pytest.raises(ValueError, match="Unsupported file type"):
            get_content_type("document.pdf")
        with pytest.raises(ValueError, match="Unsupported file type"):
            get_content_type("document.txt")


class TestComputeJobStatus:
    """Tests for compute_job_status function."""

    def test_empty_files(self):
        """Test empty files returns PENDING_UPLOAD."""
        from index import compute_job_status

        assert compute_job_status({}) == "PENDING_UPLOAD"

    def test_all_completed(self):
        """Test all COMPLETED returns SUCCEEDED."""
        from index import compute_job_status

        files = {"a.pdf": Status.COMPLETED, "b.pdf": Status.COMPLETED}
        assert compute_job_status(files) == "SUCCEEDED"

    def test_all_failed(self):
        """Test all FAILED returns FAILED."""
        from index import compute_job_status

        files = {"a.pdf": Status.FAILED, "b.pdf": Status.FAILED}
        assert compute_job_status(files) == "FAILED"

    def test_all_aborted(self):
        """Test all ABORTED returns ABORTED."""
        from index import compute_job_status

        files = {"a.pdf": Status.ABORTED, "b.pdf": Status.ABORTED}
        assert compute_job_status(files) == "ABORTED"

    def test_mixed_terminal(self):
        """Test mixed terminal states returns PARTIALLY_SUCCEEDED."""
        from index import compute_job_status

        files = {"a.pdf": Status.COMPLETED, "b.pdf": Status.FAILED}
        assert compute_job_status(files) == "PARTIALLY_SUCCEEDED"

    def test_in_progress(self):
        """Test non-terminal states returns IN_PROGRESS."""
        from index import compute_job_status

        files = {"a.pdf": Status.COMPLETED, "b.pdf": Status.IN_PROGRESS}
        assert compute_job_status(files) == "IN_PROGRESS"

        files = {"a.pdf": Status.IN_PROGRESS, "b.pdf": Status.IN_PROGRESS}
        assert compute_job_status(files) == "IN_PROGRESS"


class TestEnrichStatuses:
    """Tests for enrich_file_statuses function."""

    def test_no_pending_files(self):
        """Test returns unchanged when no IN_PROGRESS files."""
        import index

        files = {"a.pdf": Status.COMPLETED, "b.pdf": Status.FAILED}
        result = index.enrich_file_statuses("job-123", files)

        assert result == {"a.pdf": Status.COMPLETED, "b.pdf": Status.FAILED}

    def test_enriches_in_progress_files(self):
        """Test enriches IN_PROGRESS files with actual status."""
        import index

        index.document_service.batch_get_documents.return_value = [
            {"document_id": "jobs/job-123/a.pdf", "status": "EXTRACTING"},
            {"document_id": "jobs/job-123/b.pdf", "status": "CLASSIFYING"},
        ]

        files = {"a.pdf": Status.IN_PROGRESS, "b.pdf": Status.IN_PROGRESS, "c.pdf": Status.COMPLETED}
        result = index.enrich_file_statuses("job-123", files)

        assert result == {"a.pdf": Status.EXTRACTING, "b.pdf": Status.CLASSIFYING, "c.pdf": Status.COMPLETED}

    def test_keeps_in_progress_if_doc_not_found(self):
        """Test keeps IN_PROGRESS if document record not found."""
        import index

        index.document_service.batch_get_documents.return_value = [
            {"document_id": "jobs/job-123/a.pdf", "status": "EXTRACTING"},
        ]

        files = {"a.pdf": Status.IN_PROGRESS, "b.pdf": Status.IN_PROGRESS}
        result = index.enrich_file_statuses("job-123", files)

        assert result == {"a.pdf": Status.EXTRACTING, "b.pdf": Status.IN_PROGRESS}

    def test_preserves_terminal_states(self):
        """Test does not query for terminal state files."""
        import index

        index.document_service.batch_get_documents.reset_mock()
        files = {"a.pdf": Status.COMPLETED, "b.pdf": Status.FAILED, "c.pdf": Status.ABORTED}
        result = index.enrich_file_statuses("job-123", files)

        assert result == {"a.pdf": Status.COMPLETED, "b.pdf": Status.FAILED, "c.pdf": Status.ABORTED}
        index.document_service.batch_get_documents.assert_not_called()


class TestCreateJob:
    """Tests for POST /jobs endpoint."""

    def test_create_job_success(self, mock_s3, job_svc, lambda_context):
        """Test successful job creation with ZIP file."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "jobs/test-uuid/archive.zip", "Content-Type": "application/zip"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "archive.zip"}),
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["jobId"] == "test-uuid"
        assert body["upload"]["uploadUrl"] == "https://test-bucket.s3.amazonaws.com"

        job_svc.create_job_record.assert_called_once()

    def test_create_job_missing_filename(self, mock_s3, job_svc, lambda_context):
        """Test job creation with missing fileName field."""
        from index import handler

        event = {"httpMethod": "POST", "path": "/jobs", "body": json.dumps({})}

        response = handler(event, lambda_context)
        assert response["statusCode"] == 422

    def test_create_job_unsupported_file_type(self, mock_s3, job_svc, lambda_context):
        """Test job creation with unsupported file type."""
        from index import handler

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "document.pdf"}),
        }

        response = handler(event, lambda_context)
        assert response["statusCode"] == 400

    def test_create_job_with_metadata(self, mock_s3, job_svc, lambda_context):
        """Test job creation with metadata."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "test-key"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({
                "fileName": "archive.zip",
                "metadata": {"source": "test-system"},
            }),
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        call_kwargs = job_svc.create_job_record.call_args[1]
        assert call_kwargs["metadata"] == {"source": "test-system"}

    def test_create_job_records_created_by_from_authorizer_claims(
        self, mock_s3, job_svc, lambda_context
    ):
        """POST /jobs persists the Cognito principal (sub) as CreatedBy."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "jobs/test-uuid/archive.zip"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "archive.zip"}),
            "requestContext": {
                "authorizer": {
                    "claims": {
                        "sub": "client-abc-123",
                        "client_id": "client-abc-123",
                        "token_use": "access",  # nosec B105 - JWT claim type, not a secret
                        "scope": "idp-api/jobs.write idp-api/jobs.read",
                    }
                }
            },
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        call_kwargs = job_svc.create_job_record.call_args[1]
        assert call_kwargs["created_by"] == "client-abc-123"

    def test_create_job_without_authorizer_passes_none_created_by(
        self, mock_s3, job_svc, lambda_context
    ):
        """POST /jobs with no resolvable principal still succeeds but persists None for CreatedBy (logs a warning)."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "jobs/test-uuid/archive.zip"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "archive.zip"}),
            # No requestContext — e.g. a non-API-Gateway invocation path.
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        call_kwargs = job_svc.create_job_record.call_args[1]
        assert call_kwargs["created_by"] is None


class TestGetJob:
    """Tests for GET /jobs/{job_id} endpoint."""

    def test_get_job_in_progress(self, mock_s3, job_svc, lambda_context):
        """Test GET /jobs/{jobId} when job is processing."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.COMPLETED, "b.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
        }

        event = {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["jobId"] == "test-uuid"
        assert body["status"] == "IN_PROGRESS"
        assert body["result"] is None

    def test_get_job_succeeded(self, mock_s3, job_svc, lambda_context):
        """Test GET /jobs/{jobId} when job completed successfully."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.COMPLETED, "b.pdf": Status.COMPLETED},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:10:00Z",
            # JobTracker sets ResultsReady=True once results.zip is uploaded;
            # get_job only reports SUCCEEDED when this flag is true.
            "ResultsReady": True,
        }
        mock_s3.generate_presigned_url.return_value = "https://test-bucket.s3.amazonaws.com/results.zip"

        event = {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["status"] == "SUCCEEDED"
        assert body["result"]["downloadUrl"] == "https://test-bucket.s3.amazonaws.com/results.zip"

    def test_get_job_succeeded_but_results_not_ready_reports_in_progress(
        self, mock_s3, job_svc, lambda_context
    ):
        """All files complete but JobTracker hasn't uploaded results.zip yet → IN_PROGRESS."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.COMPLETED},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:10:00Z",
            # ResultsReady not set (or False) → keep the caller in IN_PROGRESS
            # so they do not race JobTracker into a 404 on the download URL.
        }

        event = {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

        response = handler(event, lambda_context)
        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["status"] == "IN_PROGRESS"
        assert body["result"] is None

    def test_get_job_not_found(self, mock_s3, job_svc, lambda_context):
        """Test GET /jobs/{jobId} when job doesn't exist."""
        from index import handler

        job_svc.get_job_record.return_value = None

        event = {
            "httpMethod": "GET",
            "path": "/jobs/nonexistent",
            "pathParameters": {"job_id": "nonexistent"},
        }

        response = handler(event, lambda_context)

        assert response["statusCode"] == 404
        body = json.loads(response["body"])
        assert "not found" in body["message"].lower()

    # -- Per-client job authorization (CreatedBy check) -----------------------

    @staticmethod
    def _get_event_with_principal(job_id: str, principal: str | None) -> dict:
        """Build a GET event carrying a Cognito authorizer principal."""
        event = {
            "httpMethod": "GET",
            "path": f"/jobs/{job_id}",
            "pathParameters": {"job_id": job_id},
        }
        if principal is not None:
            event["requestContext"] = {
                "authorizer": {"claims": {"sub": principal, "client_id": principal}}
            }
        return event

    def test_get_job_same_principal_visible(self, mock_s3, job_svc, lambda_context):
        """Creator of a job can read it back."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
            "CreatedBy": "client-abc-123",
        }

        event = self._get_event_with_principal("test-uuid", "client-abc-123")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["jobId"] == "test-uuid"
        assert body["status"] == "IN_PROGRESS"

    def test_get_job_different_principal_returns_404(
        self, mock_s3, job_svc, lambda_context
    ):
        """A different authenticated client cannot read another client's job — returns 404 (not 403) to avoid existence-leak."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
            "CreatedBy": "client-abc-123",
        }

        event = self._get_event_with_principal("test-uuid", "client-xyz-789")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404
        body = json.loads(response["body"])
        assert "not found" in body["message"].lower()

    def test_get_job_missing_principal_returns_404(
        self, mock_s3, job_svc, lambda_context
    ):
        """An owned job is not readable by a caller whose principal cannot be resolved."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
            "CreatedBy": "client-abc-123",
        }

        event = self._get_event_with_principal("test-uuid", principal=None)
        response = handler(event, lambda_context)

        assert response["statusCode"] == 404

    def test_get_job_legacy_record_without_created_by_is_readable(
        self, mock_s3, job_svc, lambda_context
    ):
        """Jobs created before the CreatedBy field existed remain readable by any caller."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
            # No CreatedBy field at all.
        }

        event = self._get_event_with_principal("legacy-job", "any-client")
        response = handler(event, lambda_context)

        assert response["statusCode"] == 200


class TestInvalidRequests:
    """Tests for invalid requests."""

    def test_invalid_http_method(self, lambda_context):
        """Test invalid HTTP method."""
        from index import handler

        event = {"httpMethod": "DELETE", "path": "/jobs"}

        response = handler(event, lambda_context)
        assert response["statusCode"] == 404

    def test_invalid_json_body(self, mock_s3, job_svc, lambda_context):
        """Test invalid JSON in request body."""
        from index import handler

        event = {"httpMethod": "POST", "path": "/jobs", "body": "invalid json"}

        response = handler(event, lambda_context)
        assert response["statusCode"] == 422


class TestS3ClientEndpointConfig:
    """Verify the module-level S3 client honors S3_ENDPOINT_URL.

    The fixture below snapshots and restores `index` in sys.modules so the
    importlib.reload calls these tests issue do not leak module state into
    sibling tests that import `index` at function scope.
    """

    @pytest.fixture(autouse=True)
    def isolate_index_module(self):
        import sys

        original = sys.modules.get("index")
        try:
            yield
        finally:
            if original is not None:
                sys.modules["index"] = original
            else:
                sys.modules.pop("index", None)

    def test_public_mode_no_endpoint(self, monkeypatch):
        monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        import importlib

        import index as idx

        importlib.reload(idx)
        assert idx.s3_client.meta.config.signature_version == "s3v4"
        assert idx.s3_client.meta.config.s3["addressing_style"] == "path"

    def test_private_mode_uses_vpce_endpoint(self, monkeypatch):
        monkeypatch.setenv(
            "S3_ENDPOINT_URL",
            "https://bucket.vpce-api.s3.us-east-1.vpce.amazonaws.com",
        )
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        import importlib

        import index as idx

        importlib.reload(idx)
        assert idx.s3_client.meta.config.s3["addressing_style"] == "virtual"
        assert (
            idx.s3_client.meta.endpoint_url
            == "https://bucket.vpce-api.s3.us-east-1.vpce.amazonaws.com"
        )


class TestConfigurationVersion:
    """Tests for per-job configurationVersion feature."""

    def test_create_job_with_configuration_version(self, mock_s3, job_svc, lambda_context):
        """POST /jobs with configurationVersion stores it on the job record.

        The version is persisted on the DynamoDB job record (the single source
        of truth) and re-applied to the extracted files by the batch
        pre-processor — it is intentionally NOT carried on the staging zip's
        presigned-POST metadata.
        """
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "jobs/test-uuid/archive.zip"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({
                "fileName": "archive.zip",
                "configurationVersion": "v2",
            }),
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200

        # Verify job record includes configuration_version
        call_kwargs = job_svc.create_job_record.call_args[1]
        assert call_kwargs["configuration_version"] == "v2"

        # The presigned POST must NOT carry config-version metadata; the job
        # record drives propagation, not the staging zip's S3 metadata.
        presigned_call = mock_s3.generate_presigned_post.call_args
        fields = presigned_call[1]["Fields"]
        conditions = presigned_call[1]["Conditions"]
        assert "x-amz-meta-config-version" not in fields
        assert not any(
            isinstance(c, dict) and "x-amz-meta-config-version" in c
            for c in conditions
        )

    def test_create_job_without_configuration_version(self, mock_s3, job_svc, lambda_context):
        """POST /jobs without configurationVersion does not set metadata (regression guard)."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"key": "jobs/test-uuid/archive.zip"},
        }

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "archive.zip"}),
        }

        with patch("index.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value = MagicMock(__str__=lambda s: "test-uuid")
            response = handler(event, lambda_context)

        assert response["statusCode"] == 200

        call_kwargs = job_svc.create_job_record.call_args[1]
        assert call_kwargs["configuration_version"] is None

        presigned_call = mock_s3.generate_presigned_post.call_args
        fields = presigned_call[1]["Fields"]
        assert "x-amz-meta-config-version" not in fields

    def test_create_job_invalid_configuration_version(self, mock_s3, job_svc, lambda_context):
        """POST /jobs with invalid configurationVersion returns 422."""
        from index import handler

        event = {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({
                "fileName": "archive.zip",
                "configurationVersion": "invalid version with spaces!",
            }),
        }

        response = handler(event, lambda_context)
        assert response["statusCode"] == 422

    def test_get_job_returns_configuration_version(self, mock_s3, job_svc, lambda_context):
        """GET /jobs/{id} surfaces configurationVersion from the job record."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
            "ConfigurationVersion": "lending-v3",
        }

        event = {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

        response = handler(event, lambda_context)
        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["configurationVersion"] == "lending-v3"

    def test_get_job_without_configuration_version(self, mock_s3, job_svc, lambda_context):
        """GET /jobs/{id} returns null configurationVersion when not set."""
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.IN_PROGRESS},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:05:00Z",
        }

        event = {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

        response = handler(event, lambda_context)
        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["configurationVersion"] is None


class TestErrorResponsesCarryNoServiceDetail:
    """A server-side failure is answered with a fixed message and the request id.

    The underlying error text (which for a botocore ClientError can name ARNs,
    resource names and the account id) is logged, never returned to the client.
    """

    ACCOUNT_ID = "123456789012"
    ROLE_ARN = f"arn:aws:sts::{ACCOUNT_ID}:assumed-role/EXAMPLE-ApiHandlerRole/EXAMPLE"
    TABLE_ARN = f"arn:aws:dynamodb:us-east-1:{ACCOUNT_ID}:table/EXAMPLE-TrackingTable"
    REQUEST_ID = "c0ffee00-0000-4000-8000-000000000000"

    @pytest.fixture
    def request_context(self):
        context = MagicMock()
        context.aws_request_id = self.REQUEST_ID
        return context

    def _client_error(self, operation: str):
        from botocore.exceptions import ClientError

        return ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException",
                    "Message": (
                        f"User: {self.ROLE_ARN} is not authorized to perform: "
                        f"dynamodb:{operation} on resource: {self.TABLE_ARN}"
                    ),
                }
            },
            operation,
        )

    def _assert_generic(self, response, status: int):
        assert response["statusCode"] == status
        raw = response["body"]
        assert self.ACCOUNT_ID not in raw
        assert "arn:" not in raw
        assert "EXAMPLE" not in raw
        assert "AccessDenied" not in raw
        body = json.loads(raw)
        assert self.REQUEST_ID in body["message"]
        return body

    @staticmethod
    def _post_event():
        return {
            "httpMethod": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "archive.zip"}),
        }

    @staticmethod
    def _get_event():
        return {
            "httpMethod": "GET",
            "path": "/jobs/test-uuid",
            "pathParameters": {"job_id": "test-uuid"},
        }

    def test_create_job_presign_client_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        mock_s3.generate_presigned_post.side_effect = self._client_error("PutObject")
        body = self._assert_generic(handler(self._post_event(), request_context), 500)
        assert body["message"].startswith("Internal server error")

    def test_create_job_record_client_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        job_svc.create_job_record.side_effect = self._client_error("PutItem")
        try:
            self._assert_generic(handler(self._post_event(), request_context), 500)
        finally:
            job_svc.create_job_record.side_effect = None

    def test_create_job_unexpected_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        mock_s3.generate_presigned_post.side_effect = RuntimeError(
            f"endpoint for {self.TABLE_ARN} unavailable"
        )
        self._assert_generic(handler(self._post_event(), request_context), 500)

    def test_create_job_library_value_error_is_not_echoed(
        self, mock_s3, job_svc, request_context
    ):
        """A Pydantic ValidationError (a ValueError) keeps 400 but not its text."""
        from index import handler

        mock_s3.generate_presigned_post.return_value = {
            "url": "https://test-bucket.s3.amazonaws.com",
            "fields": {"x-amz-credential": {"arn": self.ROLE_ARN}},
        }
        body = self._assert_generic(
            handler(self._post_event(), request_context), 400
        )
        assert "validation error" not in body["message"].lower()

    def test_create_job_own_validation_message_is_kept(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        event = self._post_event()
        event["body"] = json.dumps({"fileName": "document.pdf"})
        response = handler(event, request_context)
        assert response["statusCode"] == 400
        assert "Only .zip files are supported" in json.loads(response["body"])["message"]

    def test_create_job_http_error_is_reraised_unchanged(
        self, mock_s3, job_svc, request_context
    ):
        from aws_lambda_powertools.event_handler.exceptions import NotFoundError
        from index import handler

        job_svc.create_job_record.side_effect = NotFoundError("Configuration v9 not found")
        try:
            response = handler(self._post_event(), request_context)
        finally:
            job_svc.create_job_record.side_effect = None
        assert response["statusCode"] == 404
        assert json.loads(response["body"])["message"] == "Configuration v9 not found"

    def test_get_job_record_client_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        job_svc.get_job_record.side_effect = self._client_error("GetItem")
        try:
            body = self._assert_generic(handler(self._get_event(), request_context), 500)
        finally:
            job_svc.get_job_record.side_effect = None
        assert body["message"].startswith("Internal server error")

    def test_get_job_download_presign_client_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        job_svc.get_job_record.return_value = {
            "Files": {"a.pdf": Status.COMPLETED},
            "CreatedAt": "2026-01-23T10:00:00Z",
            "UpdatedAt": "2026-01-23T10:10:00Z",
            "ResultsReady": True,
        }
        mock_s3.generate_presigned_url.side_effect = self._client_error("GetObject")
        self._assert_generic(handler(self._get_event(), request_context), 500)

    def test_get_job_library_value_error_is_not_echoed(
        self, mock_s3, job_svc, request_context
    ):
        """A stored value an enum rejects keeps 400 but is not echoed to the client."""
        from index import handler

        job_svc.get_job_record.side_effect = ValueError(
            f"'{self.TABLE_ARN}' is not a valid Status"
        )
        try:
            self._assert_generic(handler(self._get_event(), request_context), 400)
        finally:
            job_svc.get_job_record.side_effect = None

    def test_get_job_not_found_still_404(self, mock_s3, job_svc, request_context):
        from index import handler

        job_svc.get_job_record.return_value = None
        response = handler(self._get_event(), request_context)
        assert response["statusCode"] == 404
        assert json.loads(response["body"])["message"] == "Job test-uuid not found"

    def test_get_job_record_dynamodb_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        """idp_common wraps a failed GetItem in DynamoDBError, not a ClientError.

        It must be answered like any other server error, not re-raised to become
        API Gateway's 502. This module replaces idp_common with mocks, so the
        exception is a stand-in of the same shape; the premise that the real
        class is a plain Exception rather than a ClientError is read from its
        source.
        """
        import ast
        from pathlib import Path

        from index import handler

        source = (
            Path(__file__).resolve().parents[3]
            / "lib/idp_common_pkg/idp_common/dynamodb/client.py"
        ).read_text()
        real = next(
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef) and node.name == "DynamoDBError"
        )
        assert [ast.unparse(b) for b in real.bases] == ["Exception"]

        class DynamoDBError(Exception):
            def __init__(self, message, error_code=None):
                super().__init__(message)
                self.error_code = error_code

        job_svc.get_job_record.side_effect = DynamoDBError(
            f"Get item failed: User: {self.ROLE_ARN} is not authorized to perform: "
            f"dynamodb:GetItem on resource: {self.TABLE_ARN}",
            "AccessDeniedException",
        )
        try:
            body = self._assert_generic(handler(self._get_event(), request_context), 500)
        finally:
            job_svc.get_job_record.side_effect = None
        assert body == {
            "statusCode": 500,
            "message": f"Internal server error (request id: {self.REQUEST_ID})",
        }

    def test_get_job_unexpected_error_is_generic_500(
        self, mock_s3, job_svc, request_context
    ):
        from index import handler

        job_svc.get_job_record.side_effect = RuntimeError(
            f"endpoint for {self.TABLE_ARN} unavailable"
        )
        try:
            self._assert_generic(handler(self._get_event(), request_context), 500)
        finally:
            job_svc.get_job_record.side_effect = None

    def test_get_job_http_error_is_reraised_unchanged(
        self, mock_s3, job_svc, request_context
    ):
        from aws_lambda_powertools.event_handler.exceptions import NotFoundError
        from index import handler

        job_svc.get_job_record.side_effect = NotFoundError("Job test-uuid not found")
        try:
            response = handler(self._get_event(), request_context)
        finally:
            job_svc.get_job_record.side_effect = None
        assert response["statusCode"] == 404
        assert json.loads(response["body"])["message"] == "Job test-uuid not found"
