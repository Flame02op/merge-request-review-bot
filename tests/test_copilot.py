"""
Tests for the Copilot CLI client.
"""

import time
from unittest.mock import patch, MagicMock

import pytest

from review_agent.core.copilot import CopilotClient, SessionState


class TestSessionState:
    """Tests for SessionState."""

    def test_creation(self):
        session = SessionState(name="test-session")
        assert session.name == "test-session"
        assert session.turn_count == 0
        assert session.is_first_turn

    def test_touch(self):
        session = SessionState(name="test-session")
        session.touch()
        assert session.turn_count == 1
        assert not session.is_first_turn

    def test_multiple_touches(self):
        session = SessionState(name="test-session")
        session.touch()
        session.touch()
        session.touch()
        assert session.turn_count == 3


class TestCopilotClient:
    """Tests for CopilotClient."""

    def test_build_session_name(self):
        name = CopilotClient.build_session_name(123, 42)
        assert "123" in name
        assert "42" in name
        assert name.startswith("session-")

    def test_start_session(self):
        client = CopilotClient()
        name = client.start_session("my-session")
        assert name == "my-session"
        assert client.session_name == "my-session"

    def test_invoke_without_session_raises(self):
        client = CopilotClient()
        with pytest.raises(RuntimeError, match="No active session"):
            client.invoke("test prompt")

    @patch("subprocess.run")
    def test_invoke_success(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout='[{"file": "test.py", "line": 1, "severity": "info", "category": "logic", "message": "test"}]',
            stderr="",
            returncode=0,
        )

        client = CopilotClient(session_name="test")
        response = client.invoke("Review this code")

        assert response.success
        assert "test.py" in response.content
        assert response.exit_code == 0

    @patch("subprocess.run")
    def test_invoke_uses_name_on_first_turn(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="response",
            stderr="",
            returncode=0,
        )

        client = CopilotClient(session_name="my-session")
        client.invoke("first prompt")

        cmd = mock_run.call_args[0][0]
        assert "--name" in cmd
        assert "my-session" in cmd

    @patch("subprocess.run")
    def test_invoke_uses_resume_on_subsequent_turns(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="response",
            stderr="",
            returncode=0,
        )

        client = CopilotClient(session_name="my-session")
        client.invoke("first")
        client.invoke("second")

        cmd = mock_run.call_args[0][0]
        assert "--resume" in cmd
        assert "my-session" in cmd

    @patch("subprocess.run")
    def test_invoke_timeout(self, mock_run):
        import subprocess
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="copilot", timeout=180)

        client = CopilotClient(session_name="test")
        response = client.invoke("prompt")

        assert not response.success
        assert "timed out" in response.error

    @patch("subprocess.run")
    def test_invoke_binary_not_found(self, mock_run):
        mock_run.side_effect = FileNotFoundError()

        client = CopilotClient(session_name="test")
        response = client.invoke("prompt")

        assert not response.success
        assert "not found" in response.error

    def test_reset_session(self):
        client = CopilotClient(session_name="test")
        assert client.session_name == "test"
        client.reset_session()
        assert client.session_name is None
