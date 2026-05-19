"""
Static Analysis Engine.

Orchestrates linting for supported file types:
- Python: ruff
- YAML: yamllint
- JSON: built-in json.loads validation + schema checks
- Ansible: ansible-lint

Linting is performed on temp files written from MR diff content.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from review_agent.config import settings
from review_agent.core.models import (
    FileChange,
    FileType,
    LintFinding,
    LintReport,
    Severity,
)
from review_agent.logging_config import get_logger

logger = get_logger("linters.engine")


def classify_file(file_path: str) -> FileType:
    """
    Classify a file into a supported type based on path and extension.

    Ansible playbooks are detected by path patterns (roles/, playbooks/,
    tasks/, handlers/) or by YAML files containing Ansible-specific keys.
    """
    ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""
    path_lower = file_path.lower()

    # Ansible detection by path
    ansible_indicators = (
        "/roles/",
        "/playbooks/",
        "/tasks/",
        "/handlers/",
        "/group_vars/",
        "/host_vars/",
        "/inventories/",
        "ansible",
        "playbook",
    )

    if ext in ("yml", "yaml"):
        if any(ind in path_lower for ind in ansible_indicators):
            return FileType.ANSIBLE
        return FileType.YAML

    if ext == "py":
        return FileType.PYTHON

    if ext == "json":
        return FileType.JSON

    return FileType.UNKNOWN


class LintEngine:
    """
    Orchestrates static analysis across multiple linters.

    Each file is written to a temp directory and analyzed with
    the appropriate linter. Results are aggregated into a LintReport.
    """

    def __init__(self):
        self._temp_dir: Optional[tempfile.TemporaryDirectory] = None

    def analyze(self, changes: list[FileChange]) -> LintReport:
        """
        Run static analysis on all changed files.

        Args:
            changes: List of file changes from the MR.

        Returns:
            Aggregated LintReport with all findings.
        """
        report = LintReport()
        supported_changes = []

        for change in changes:
            if change.is_deleted:
                continue

            change.file_type = classify_file(change.path)
            if change.file_type == FileType.UNKNOWN:
                continue

            if not change.content:
                continue

            supported_changes.append(change)

        report.files_checked = len(supported_changes)

        if not supported_changes:
            logger.info("lint_no_supported_files")
            return report

        # Write files to temp directory for linting
        with tempfile.TemporaryDirectory(prefix="mr-review-lint-") as tmp_dir:
            file_map = self._write_temp_files(supported_changes, tmp_dir)

            for change in supported_changes:
                tmp_path = file_map.get(change.path)
                if not tmp_path:
                    continue

                findings = self._lint_file(change, tmp_path, tmp_dir)
                report.findings.extend(findings)

        # Determine pass/fail based on severity threshold
        threshold = Severity(settings.severity_threshold)
        report.passed = not any(
            f.severity.weight >= threshold.weight for f in report.findings
        )

        logger.info(
            "lint_completed",
            files_checked=report.files_checked,
            findings=report.finding_count,
            errors=report.error_count,
            warnings=report.warning_count,
            passed=report.passed,
        )

        return report

    def _write_temp_files(
        self,
        changes: list[FileChange],
        tmp_dir: str,
    ) -> dict[str, str]:
        """Write file contents to temp directory, preserving relative paths."""
        file_map: dict[str, str] = {}

        for change in changes:
            # Preserve directory structure
            tmp_path = os.path.join(tmp_dir, change.path)
            os.makedirs(os.path.dirname(tmp_path), exist_ok=True)

            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(change.content)

            file_map[change.path] = tmp_path

        return file_map

    def _lint_file(
        self,
        change: FileChange,
        tmp_path: str,
        tmp_dir: str,
    ) -> list[LintFinding]:
        """Route a file to the appropriate linter."""
        try:
            if change.file_type == FileType.PYTHON:
                return self._lint_python(change.path, tmp_path)
            elif change.file_type == FileType.YAML:
                return self._lint_yaml(change.path, tmp_path)
            elif change.file_type == FileType.JSON:
                return self._lint_json(change.path, tmp_path)
            elif change.file_type == FileType.ANSIBLE:
                return self._lint_ansible(change.path, tmp_path, tmp_dir)
        except Exception as e:
            logger.error("lint_file_error", file=change.path, error=str(e))
            return [
                LintFinding(
                    file_path=change.path,
                    line=1,
                    column=1,
                    code="LINT-ERR",
                    message=f"Linter error: {str(e)}",
                    severity=Severity.WARNING,
                    linter="engine",
                )
            ]

        return []

    # --- Python Linting (ruff) ---

    def _lint_python(self, file_path: str, tmp_path: str) -> list[LintFinding]:
        """Lint a Python file using ruff."""
        cmd = ["ruff", "check", "--output-format=json", "--no-fix"]

        if settings.ruff_config:
            cmd.extend(["--config", settings.ruff_config])

        cmd.append(tmp_path)

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )

        findings: list[LintFinding] = []

        # ruff outputs JSON array even on lint errors
        try:
            issues = json.loads(result.stdout) if result.stdout else []
        except json.JSONDecodeError:
            return findings

        for issue in issues:
            severity = self._ruff_severity(issue.get("code", ""))
            findings.append(
                LintFinding(
                    file_path=file_path,
                    line=issue.get("location", {}).get("row", 1),
                    column=issue.get("location", {}).get("column", 1),
                    code=issue.get("code", "UNKNOWN"),
                    message=issue.get("message", ""),
                    severity=severity,
                    linter="ruff",
                    end_line=issue.get("end_location", {}).get("row"),
                    suggestion=issue.get("fix", {}).get("message") if issue.get("fix") else None,
                )
            )

        return findings

    def _ruff_severity(self, code: str) -> Severity:
        """Map ruff error codes to severity levels."""
        if code.startswith("S"):  # Security
            return Severity.CRITICAL
        elif code.startswith("E"):  # Errors
            return Severity.ERROR
        elif code.startswith("F"):  # Fatal/Pyflakes
            return Severity.ERROR
        elif code.startswith("W"):  # Warnings
            return Severity.WARNING
        elif code.startswith("B"):  # Bugbear
            return Severity.WARNING
        return Severity.INFO

    # --- YAML Linting (yamllint) ---

    def _lint_yaml(self, file_path: str, tmp_path: str) -> list[LintFinding]:
        """Lint a YAML file using yamllint."""
        cmd = ["yamllint", "-f", "parsable"]

        if settings.yamllint_config:
            cmd.extend(["-c", settings.yamllint_config])
        else:
            # Use relaxed defaults
            cmd.extend(["-d", "relaxed"])

        cmd.append(tmp_path)

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )

        findings: list[LintFinding] = []

        # Parse yamllint parsable output: file:line:col: [level] message (rule)
        for line in result.stdout.strip().split("\n"):
            if not line.strip():
                continue

            finding = self._parse_yamllint_line(line, file_path)
            if finding:
                findings.append(finding)

        return findings

    def _parse_yamllint_line(
        self, line: str, file_path: str
    ) -> Optional[LintFinding]:
        """Parse a single yamllint parsable output line."""
        try:
            # Format: path:line:col: [level] message (rule)
            parts = line.split(":", 3)
            if len(parts) < 4:
                return None

            line_num = int(parts[1]) if parts[1].strip().isdigit() else 1
            col = int(parts[2]) if parts[2].strip().isdigit() else 1
            rest = parts[3].strip()

            # Extract level
            severity = Severity.WARNING
            if "[error]" in rest:
                severity = Severity.ERROR
                rest = rest.replace("[error]", "").strip()
            elif "[warning]" in rest:
                severity = Severity.WARNING
                rest = rest.replace("[warning]", "").strip()

            # Extract rule code
            code = "yaml-lint"
            if "(" in rest and rest.endswith(")"):
                code = rest[rest.rfind("(") + 1 : -1]
                rest = rest[: rest.rfind("(")].strip()

            return LintFinding(
                file_path=file_path,
                line=line_num,
                column=col,
                code=code,
                message=rest,
                severity=severity,
                linter="yamllint",
            )
        except (ValueError, IndexError):
            return None

    # --- JSON Linting ---

    def _lint_json(self, file_path: str, tmp_path: str) -> list[LintFinding]:
        """Lint a JSON file using built-in json parser."""
        findings: list[LintFinding] = []

        with open(tmp_path, "r", encoding="utf-8") as f:
            content = f.read()

        try:
            json.loads(content)
        except json.JSONDecodeError as e:
            findings.append(
                LintFinding(
                    file_path=file_path,
                    line=e.lineno or 1,
                    column=e.colno or 1,
                    code="json-parse-error",
                    message=f"Invalid JSON: {e.msg}",
                    severity=Severity.ERROR,
                    linter="json",
                )
            )

        # Additional checks for common issues
        if content.strip():
            # Check for trailing commas (common error)
            lines = content.split("\n")
            for i, line in enumerate(lines, 1):
                stripped = line.rstrip()
                if stripped.endswith(",}") or stripped.endswith(",]"):
                    findings.append(
                        LintFinding(
                            file_path=file_path,
                            line=i,
                            column=len(stripped),
                            code="json-trailing-comma",
                            message="Trailing comma detected (invalid in JSON)",
                            severity=Severity.ERROR,
                            linter="json",
                        )
                    )

            # Check for duplicate keys (basic detection)
            self._check_json_duplicate_keys(content, file_path, findings)

        return findings

    def _check_json_duplicate_keys(
        self,
        content: str,
        file_path: str,
        findings: list[LintFinding],
    ) -> None:
        """Basic duplicate key detection in JSON."""
        import re

        # Simple regex-based detection (not perfect but catches common cases)
        key_pattern = re.compile(r'"([^"]+)"\s*:')
        seen_keys: dict[str, int] = {}

        for i, line in enumerate(content.split("\n"), 1):
            for match in key_pattern.finditer(line):
                key = match.group(1)
                if key in seen_keys:
                    findings.append(
                        LintFinding(
                            file_path=file_path,
                            line=i,
                            column=match.start() + 1,
                            code="json-duplicate-key",
                            message=f"Duplicate key '{key}' (first seen at line {seen_keys[key]})",
                            severity=Severity.WARNING,
                            linter="json",
                        )
                    )
                else:
                    seen_keys[key] = i

    # --- Ansible Linting ---

    def _lint_ansible(
        self, file_path: str, tmp_path: str, tmp_dir: str
    ) -> list[LintFinding]:
        """Lint an Ansible file using ansible-lint."""
        cmd = ["ansible-lint", "--parseable", "--nocolor", "-q"]

        if settings.ansible_lint_config:
            cmd.extend(["-c", settings.ansible_lint_config])

        cmd.append(tmp_path)

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_dir,
        )

        findings: list[LintFinding] = []

        # Parse ansible-lint parsable output
        for line in result.stdout.strip().split("\n"):
            if not line.strip():
                continue

            finding = self._parse_ansible_lint_line(line, file_path)
            if finding:
                findings.append(finding)

        # Also check stderr for fatal errors
        if result.returncode != 0 and not findings and result.stderr:
            findings.append(
                LintFinding(
                    file_path=file_path,
                    line=1,
                    column=1,
                    code="ansible-lint-error",
                    message=result.stderr[:200],
                    severity=Severity.ERROR,
                    linter="ansible-lint",
                )
            )

        return findings

    def _parse_ansible_lint_line(
        self, line: str, file_path: str
    ) -> Optional[LintFinding]:
        """Parse a single ansible-lint parsable output line."""
        try:
            # Format: path:line: [rule-id] message
            # or: path:line:col: [rule-id] message
            parts = line.split(":", 3)
            if len(parts) < 3:
                return None

            line_num = int(parts[1]) if parts[1].strip().isdigit() else 1
            rest = parts[-1].strip()

            # Extract rule code
            code = "ansible-unknown"
            if "[" in rest and "]" in rest:
                bracket_start = rest.index("[")
                bracket_end = rest.index("]")
                code = rest[bracket_start + 1 : bracket_end]
                rest = rest[bracket_end + 1 :].strip()

            severity = self._ansible_severity(code)

            return LintFinding(
                file_path=file_path,
                line=line_num,
                column=1,
                code=code,
                message=rest or f"Ansible lint rule: {code}",
                severity=severity,
                linter="ansible-lint",
            )
        except (ValueError, IndexError):
            return None

    def _ansible_severity(self, code: str) -> Severity:
        """Map ansible-lint rule codes to severity."""
        critical_rules = {"no-changed-when", "command-instead-of-shell", "risky-shell-pipe"}
        error_rules = {"syntax-check", "yaml", "name"}

        if code in critical_rules:
            return Severity.CRITICAL
        elif code in error_rules:
            return Severity.ERROR
        return Severity.WARNING
