"""
Tests for the webhook server.
"""

import pytest
from fastapi.testclient import TestClient

from review_agent.webhook.server import app


@pytest.fixture
def client():
    """Create a test client."""
    return TestClient(app)


class TestHealthEndpoint:
    """Tests for the /health endpoint."""

    def test_health_returns_200(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert "status" in data
        assert "copilot_available" in data
        assert "gitlab_configured" in data
        assert "version" in data

    def test_status_endpoint(self, client):
        response = client.get("/status")
        assert response.status_code == 200
        data = response.json()
        assert "active_reviews" in data
        assert "total_tracked" in data


class TestWebhookSecurity:
    """Tests for webhook token verification."""

    def test_webhook_without_token_when_secret_not_configured(self, client):
        """When no secret is configured, requests should pass."""
        response = client.post(
            "/webhook",
            json={"object_kind": "unknown"},
        )
        # Should not be 401
        assert response.status_code in (200, 202)

    def test_webhook_with_invalid_event(self, client):
        response = client.post(
            "/webhook",
            json={"object_kind": "push"},
        )
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "ignored"


class TestMRWebhook:
    """Tests for Merge Request webhook events."""

    def test_mr_open_event_triggers_review(self, client):
        payload = {
            "object_kind": "merge_request",
            "event_type": "merge_request",
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 1,
                "iid": 42,
                "title": "Test MR",
                "state": "opened",
                "action": "open",
                "source_branch": "feature",
                "target_branch": "main",
                "author_id": 1,
                "merge_status": "can_be_merged",
                "url": "https://gitlab.com/group/test-project/-/merge_requests/42",
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"
        assert "42" in data["mr_iid"]

    def test_mr_close_event_skipped(self, client):
        payload = {
            "object_kind": "merge_request",
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 1,
                "iid": 42,
                "title": "Test MR",
                "state": "closed",
                "action": "close",
                "source_branch": "feature",
                "target_branch": "main",
                "author_id": 1,
                "merge_status": "can_be_merged",
                "url": "https://gitlab.com/group/test-project/-/merge_requests/42",
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "skipped"

    def test_mr_merge_event_skipped(self, client):
        payload = {
            "object_kind": "merge_request",
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 1,
                "iid": 42,
                "title": "Test MR",
                "state": "merged",
                "action": "merge",
                "source_branch": "feature",
                "target_branch": "main",
                "author_id": 1,
                "merge_status": "can_be_merged",
                "url": "https://gitlab.com/group/test-project/-/merge_requests/42",
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "skipped"


class TestNoteWebhook:
    """Tests for Note (comment) webhook events."""

    def test_update_command_triggers_review(self, client):
        payload = {
            "object_kind": "note",
            "event_type": "note",
            "user": {"id": 1, "name": "Test User", "username": "testuser"},
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 100,
                "note": "/update",
                "noteable_type": "MergeRequest",
                "author_id": 1,
                "noteable_id": 1,
            },
            "merge_request": {
                "id": 1,
                "iid": 42,
                "title": "Test MR",
                "state": "opened",
                "source_branch": "feature",
                "target_branch": "main",
                "author_id": 1,
                "merge_status": "can_be_merged",
                "url": "https://gitlab.com/group/test-project/-/merge_requests/42",
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"

    def test_regular_comment_ignored(self, client):
        payload = {
            "object_kind": "note",
            "event_type": "note",
            "user": {"id": 1, "name": "Test User", "username": "testuser"},
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 100,
                "note": "Looks good to me!",
                "noteable_type": "MergeRequest",
                "author_id": 1,
                "noteable_id": 1,
            },
            "merge_request": {
                "id": 1,
                "iid": 42,
                "title": "Test MR",
                "state": "opened",
                "source_branch": "feature",
                "target_branch": "main",
                "author_id": 1,
                "merge_status": "can_be_merged",
                "url": "https://gitlab.com/group/test-project/-/merge_requests/42",
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "ignored"

    def test_non_mr_note_ignored(self, client):
        payload = {
            "object_kind": "note",
            "event_type": "note",
            "user": {"id": 1, "name": "Test User", "username": "testuser"},
            "project": {
                "id": 123,
                "name": "test-project",
                "path_with_namespace": "group/test-project",
                "web_url": "https://gitlab.com/group/test-project",
            },
            "object_attributes": {
                "id": 100,
                "note": "/update",
                "noteable_type": "Issue",
                "author_id": 1,
                "noteable_id": 1,
            },
        }

        response = client.post("/webhook", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "ignored"


class TestManualReviewAPI:
    """Tests for the manual review API endpoint."""

    def test_trigger_review(self, client):
        response = client.post(
            "/api/review",
            json={"project_id": 123, "mr_iid": 42},
        )
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"

    def test_trigger_review_missing_fields(self, client):
        response = client.post("/api/review", json={"project_id": 123})
        assert response.status_code == 422
