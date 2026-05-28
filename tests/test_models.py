"""
Tests for data models.
"""

import pytest

from review_agent.core.models import (
    FileChange,
    FileType,
    LintFinding,
    LintReport,
    MRContext,
    ReviewComment,
    ReviewResult,
    ReviewStatus,
    Severity,
)
from review_agent.webhook.models import MergeRequestEvent, NoteEvent


class TestSeverity:
    """Tests for Severity enum."""

    def test_weight_ordering(self):
        assert Severity.INFO.weight < Severity.WARNING.weight
        assert Severity.WARNING.weight < Severity.ERROR.weight
        assert Severity.ERROR.weight < Severity.CRITICAL.weight

    def test_emoji(self):
        assert Severity.CRITICAL.emoji == "\U0001f6a8"
        assert Severity.ERROR.emoji == "\u274c"


class TestLintReport:
    """Tests for LintReport."""

    def test_empty_report(self):
        report = LintReport()
        assert report.finding_count == 0
        assert report.error_count == 0
        assert report.warning_count == 0
        assert report.passed

    def test_report_with_findings(self):
        report = LintReport(
            findings=[
                LintFinding(
                    file_path="test.py",
                    line=1,
                    column=1,
                    code="E001",
                    message="Error",
                    severity=Severity.ERROR,
                    linter="ruff",
                ),
                LintFinding(
                    file_path="test.py",
                    line=2,
                    column=1,
                    code="W001",
                    message="Warning",
                    severity=Severity.WARNING,
                    linter="ruff",
                ),
            ],
            files_checked=1,
        )
        assert report.finding_count == 2
        assert report.error_count == 1
        assert report.warning_count == 1

    def test_findings_for_file(self):
        report = LintReport(
            findings=[
                LintFinding(
                    file_path="a.py", line=1, column=1,
                    code="E1", message="", severity=Severity.ERROR, linter="ruff",
                ),
                LintFinding(
                    file_path="b.py", line=1, column=1,
                    code="E2", message="", severity=Severity.ERROR, linter="ruff",
                ),
                LintFinding(
                    file_path="a.py", line=5, column=1,
                    code="E3", message="", severity=Severity.WARNING, linter="ruff",
                ),
            ]
        )
        assert len(report.findings_for_file("a.py")) == 2
        assert len(report.findings_for_file("b.py")) == 1
        assert len(report.findings_for_file("c.py")) == 0


class TestReviewResult:
    """Tests for ReviewResult."""

    def test_total_findings(self):
        result = ReviewResult(
            project_id=1,
            mr_iid=1,
            lint_report=LintReport(
                findings=[
                    LintFinding(
                        file_path="test.py", line=1, column=1,
                        code="E1", message="", severity=Severity.ERROR, linter="ruff",
                    ),
                ]
            ),
            comments=[
                ReviewComment(
                    file_path="test.py", line=5, body="Issue",
                    severity=Severity.WARNING, category="logic",
                ),
            ],
        )
        assert result.total_findings == 2

    def test_has_critical(self):
        result = ReviewResult(
            project_id=1,
            mr_iid=1,
            comments=[
                ReviewComment(
                    file_path="test.py", line=1, body="Critical issue",
                    severity=Severity.CRITICAL, category="security",
                ),
            ],
        )
        assert result.has_critical


class TestMREventModel:
    """Tests for webhook event models."""

    def test_mr_event_is_reviewable(self):
        event = MergeRequestEvent(
            object_kind="merge_request",
            project={"id": 1, "name": "test", "path_with_namespace": "g/t", "web_url": ""},
            object_attributes={
                "id": 1, "iid": 1, "title": "Test",
                "state": "opened", "action": "open",
                "source_branch": "f", "target_branch": "m",
                "author_id": 1, "merge_status": "can_be_merged", "url": "",
            },
        )
        assert event.is_reviewable
        assert event.is_open_action

    def test_mr_event_not_reviewable_on_close(self):
        event = MergeRequestEvent(
            object_kind="merge_request",
            project={"id": 1, "name": "test", "path_with_namespace": "g/t", "web_url": ""},
            object_attributes={
                "id": 1, "iid": 1, "title": "Test",
                "state": "closed", "action": "close",
                "source_branch": "f", "target_branch": "m",
                "author_id": 1, "merge_status": "can_be_merged", "url": "",
            },
        )
        assert not event.is_reviewable

    def test_note_event_has_update_command(self):
        event = NoteEvent(
            object_kind="note",
            project={"id": 1, "name": "test", "path_with_namespace": "g/t", "web_url": ""},
            object_attributes={
                "id": 1, "note": "/update", "noteable_type": "MergeRequest",
                "author_id": 1, "noteable_id": 1,
            },
            merge_request={
                "id": 1, "iid": 42, "title": "Test",
                "state": "opened", "source_branch": "f", "target_branch": "m",
                "author_id": 1, "merge_status": "can_be_merged", "url": "",
            },
        )
        assert event.is_mr_note
        assert event.has_command("/update")
        assert not event.has_command("/approve")
