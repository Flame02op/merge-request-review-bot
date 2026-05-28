"""
Data models for the MR Review Agent.

Defines the structures used throughout the review pipeline.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Severity(str, Enum):
    """Severity levels for review findings."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"

    @property
    def emoji(self) -> str:
        return {
            "info": "\u2139\ufe0f",
            "warning": "\u26a0\ufe0f",
            "error": "\u274c",
            "critical": "\U0001f6a8",
        }[self.value]

    @property
    def weight(self) -> int:
        return {"info": 1, "warning": 2, "error": 3, "critical": 4}[self.value]


class FileType(str, Enum):
    """Supported file types for review."""

    PYTHON = "python"
    YAML = "yaml"
    JSON = "json"
    ANSIBLE = "ansible"
    UNKNOWN = "unknown"


class ReviewStatus(str, Enum):
    """Status of a review."""

    PENDING = "pending"
    LINTING = "linting"
    LINT_FAILED = "lint_failed"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class FileChange:
    """Represents a single file changed in the MR."""

    path: str
    old_path: Optional[str] = None
    content: str = ""
    diff: str = ""
    file_type: FileType = FileType.UNKNOWN
    is_new: bool = False
    is_deleted: bool = False
    is_renamed: bool = False

    @property
    def extension(self) -> str:
        return self.path.rsplit(".", 1)[-1].lower() if "." in self.path else ""


@dataclass
class LintFinding:
    """A single finding from a linter."""

    file_path: str
    line: int
    column: int
    code: str
    message: str
    severity: Severity
    linter: str
    end_line: Optional[int] = None
    suggestion: Optional[str] = None

    def as_comment(self) -> str:
        """Format as a markdown comment."""
        prefix = f"{self.severity.emoji} **{self.linter}** [{self.code}]"
        return f"{prefix}: {self.message}"


@dataclass
class LintReport:
    """Aggregated lint results for all files."""

    findings: list[LintFinding] = field(default_factory=list)
    files_checked: int = 0
    passed: bool = True
    error: Optional[str] = None

    @property
    def finding_count(self) -> int:
        return len(self.findings)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity in (Severity.ERROR, Severity.CRITICAL))

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.WARNING)

    def findings_for_file(self, file_path: str) -> list[LintFinding]:
        return [f for f in self.findings if f.file_path == file_path]


@dataclass
class ReviewComment:
    """A review comment to be posted on the MR."""

    file_path: str
    line: int
    body: str
    severity: Severity
    category: str = "general"  # logic, security, performance, style, etc.
    source: str = "llm"  # llm or lint
    old_line: Optional[int] = None

    def format_body(self) -> str:
        """Format the comment body with metadata."""
        header = f"{self.severity.emoji} **[{self.category.upper()}]**"
        return f"{header}\n\n{self.body}"


@dataclass
class ReviewResult:
    """Complete review result for a MR."""

    project_id: int
    mr_iid: int
    status: ReviewStatus = ReviewStatus.PENDING
    lint_report: Optional[LintReport] = None
    comments: list[ReviewComment] = field(default_factory=list)
    summary: str = ""
    error: Optional[str] = None
    duration_ms: float = 0.0

    @property
    def total_findings(self) -> int:
        lint_count = self.lint_report.finding_count if self.lint_report else 0
        return lint_count + len(self.comments)

    @property
    def has_critical(self) -> bool:
        if self.lint_report:
            if any(f.severity == Severity.CRITICAL for f in self.lint_report.findings):
                return True
        return any(c.severity == Severity.CRITICAL for c in self.comments)


@dataclass
class MRContext:
    """Context information about a Merge Request."""

    project_id: int
    mr_iid: int
    source_branch: str
    target_branch: str
    title: str
    description: str
    author: str
    base_sha: str
    head_sha: str
    start_sha: str
    changes: list[FileChange] = field(default_factory=list)
    web_url: str = ""

    @property
    def session_name(self) -> str:
        return CopilotClient_build_session_name(self.project_id, self.mr_iid)


def CopilotClient_build_session_name(project_id: int, mr_iid: int) -> str:
    """Build session name matching CopilotClient.build_session_name."""
    from review_agent.config import settings
    return f"{settings.session_prefix}-{project_id}-{mr_iid}"
