"""
GitHub Copilot CLI Client.

Wraps the Copilot CLI binary via subprocess for LLM-powered
code review. Manages sessions using --name and --resume flags.
"""

import subprocess
import time
from dataclasses import dataclass, field
from typing import Optional

from review_agent.config import settings
from review_agent.logging_config import get_logger

logger = get_logger("core.copilot")


@dataclass
class CopilotResponse:
    """Response from a Copilot CLI invocation."""

    content: str = ""
    error: str = ""
    exit_code: int = 0
    duration_ms: float = 0.0

    @property
    def success(self) -> bool:
        return self.exit_code == 0 and bool(self.content)


@dataclass
class SessionState:
    """Tracks the state of a Copilot CLI session."""

    name: str
    created_at: float = field(default_factory=time.time)
    turn_count: int = 0
    last_used_at: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.turn_count += 1
        self.last_used_at = time.time()

    @property
    def is_first_turn(self) -> bool:
        return self.turn_count == 0


class CopilotClient:
    """
    Subprocess wrapper for GitHub Copilot CLI.

    Manages session lifecycle using --name (create) and --resume (continue).
    Each MR gets a unique session: session-<project_id>-<mr_iid>.
    """

    def __init__(self, session_name: Optional[str] = None):
        self._binary = settings.copilot_binary
        self._model = settings.copilot_model
        self._timeout = settings.copilot_timeout
        self._session: Optional[SessionState] = None

        if session_name:
            self._session = SessionState(name=session_name)

    @property
    def session_name(self) -> Optional[str]:
        return self._session.name if self._session else None

    @staticmethod
    def build_session_name(project_id: int, mr_iid: int) -> str:
        """Generate a deterministic session name for a MR."""
        return f"{settings.session_prefix}-{project_id}-{mr_iid}"

    def start_session(self, name: str) -> str:
        """Start or switch to a named session."""
        self._session = SessionState(name=name)
        logger.info("copilot_session_started", session=name)
        return name

    def invoke(self, prompt: str) -> CopilotResponse:
        """
        Invoke Copilot CLI with a prompt.

        Uses --name on first turn and --resume on subsequent turns
        within the same session.

        Args:
            prompt: The prompt to send to Copilot.

        Returns:
            CopilotResponse with the LLM output.
        """
        if not self._session:
            raise RuntimeError("No active session. Call start_session() first.")

        cmd = self._build_command(prompt)
        start_time = time.time()

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=None,  # Inherit environment (for auth tokens)
            )

            duration_ms = (time.time() - start_time) * 1000
            self._session.touch()

            response = CopilotResponse(
                content=result.stdout.strip(),
                error=result.stderr.strip() if result.returncode != 0 else "",
                exit_code=result.returncode,
                duration_ms=duration_ms,
            )

            logger.info(
                "copilot_invoked",
                session=self._session.name,
                turn=self._session.turn_count,
                exit_code=result.returncode,
                duration_ms=round(duration_ms, 1),
                prompt_length=len(prompt),
                response_length=len(response.content),
            )

            return response

        except subprocess.TimeoutExpired:
            duration_ms = (time.time() - start_time) * 1000
            logger.error(
                "copilot_timeout",
                session=self._session.name,
                timeout=self._timeout,
            )
            return CopilotResponse(
                error=f"Copilot CLI timed out after {self._timeout}s",
                exit_code=-1,
                duration_ms=duration_ms,
            )

        except FileNotFoundError:
            logger.error("copilot_binary_not_found", binary=self._binary)
            return CopilotResponse(
                error=f"Copilot CLI binary not found: {self._binary}",
                exit_code=-2,
            )

        except Exception as e:
            logger.exception("copilot_unexpected_error", error=str(e))
            return CopilotResponse(
                error=f"Unexpected error: {str(e)}",
                exit_code=-3,
            )

    def _build_command(self, prompt: str) -> list[str]:
        """Build the Copilot CLI command with appropriate flags."""
        cmd = [self._binary]

        # Session management
        if self._session.is_first_turn:
            cmd.extend(["--name", self._session.name])
        else:
            cmd.extend(["--resume", self._session.name])

        # Model selection
        if self._model and self._model != "auto":
            cmd.extend(["--model", self._model])

        # Prompt (non-interactive mode)
        cmd.extend(["-p", prompt])

        return cmd

    def reset_session(self) -> None:
        """Reset the current session (next invoke will create a new one)."""
        if self._session:
            logger.info("copilot_session_reset", session=self._session.name)
        self._session = None
