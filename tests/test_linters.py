"""
Tests for the linting engine.
"""

import pytest

from review_agent.core.models import FileChange, FileType, Severity
from review_agent.linters.engine import LintEngine, classify_file


class TestFileClassification:
    """Tests for file type classification."""

    def test_python_files(self):
        assert classify_file("app.py") == FileType.PYTHON
        assert classify_file("src/utils/helper.py") == FileType.PYTHON
        assert classify_file("tests/test_main.py") == FileType.PYTHON

    def test_yaml_files(self):
        assert classify_file("config.yml") == FileType.YAML
        assert classify_file("docker-compose.yaml") == FileType.YAML
        assert classify_file("values.yml") == FileType.YAML

    def test_json_files(self):
        assert classify_file("package.json") == FileType.JSON
        assert classify_file("config/settings.json") == FileType.JSON

    def test_ansible_files(self):
        assert classify_file("roles/nginx/tasks/main.yml") == FileType.ANSIBLE
        assert classify_file("playbooks/deploy.yml") == FileType.ANSIBLE
        assert classify_file("ansible/site.yml") == FileType.ANSIBLE
        assert classify_file("project/tasks/install.yaml") == FileType.ANSIBLE

    def test_unknown_files(self):
        assert classify_file("README.md") == FileType.UNKNOWN
        assert classify_file("Dockerfile") == FileType.UNKNOWN
        assert classify_file("main.go") == FileType.UNKNOWN
        assert classify_file("style.css") == FileType.UNKNOWN


class TestLintEngine:
    """Tests for the lint engine."""

    def test_lint_valid_python(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="test.py",
                content='def hello():\n    print("Hello, World!")\n',
                file_type=FileType.PYTHON,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 1
        # Valid code should have minimal or no findings
        assert report.passed

    def test_lint_invalid_python(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="test.py",
                content="import os\nimport sys\n\ndef foo():\n    x = 1\n",
                file_type=FileType.PYTHON,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 1
        # Unused imports should be flagged
        assert report.finding_count > 0

    def test_lint_valid_json(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="config.json",
                content='{"key": "value", "number": 42}\n',
                file_type=FileType.JSON,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 1
        assert report.passed

    def test_lint_invalid_json(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="config.json",
                content='{"key": "value",}\n',  # trailing comma
                file_type=FileType.JSON,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 1
        assert report.finding_count > 0

    def test_lint_valid_yaml(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="config.yml",
                content="name: test\nversion: 1.0\n",
                file_type=FileType.YAML,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 1

    def test_lint_skips_deleted_files(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="deleted.py",
                content="import os\n",
                file_type=FileType.PYTHON,
                is_deleted=True,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 0

    def test_lint_skips_unknown_files(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="README.md",
                content="# Hello\n",
                file_type=FileType.UNKNOWN,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 0

    def test_lint_skips_empty_content(self):
        engine = LintEngine()
        changes = [
            FileChange(
                path="empty.py",
                content="",
                file_type=FileType.PYTHON,
            )
        ]
        report = engine.analyze(changes)
        assert report.files_checked == 0


class TestLintFinding:
    """Tests for LintFinding model."""

    def test_as_comment(self):
        from review_agent.core.models import LintFinding

        finding = LintFinding(
            file_path="test.py",
            line=10,
            column=1,
            code="F401",
            message="'os' imported but unused",
            severity=Severity.ERROR,
            linter="ruff",
        )
        comment = finding.as_comment()
        assert "ruff" in comment
        assert "F401" in comment
        assert "unused" in comment
