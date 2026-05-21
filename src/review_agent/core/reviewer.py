"""
Review Orchestrator.

Coordinates the full review pipeline:
1. Fetch MR changes from GitLab
2. Run static analysis (linters)
3. If linting passes, invoke Copilot CLI for deep LLM review
4. Parse LLM response into structured comments
5. Post inline comments and summary back to GitLab
"""

import json
import re
import time
from typing import Optional

from review_agent.config import settings
from review_agent.core.copilot import CopilotClient
from review_agent.core.models import (
    FileChange,
    FileType,
    LintReport,
    MRContext,
    ReviewComment,
    ReviewResult,
    ReviewStatus,
    Severity,
)
from review_agent.gitlab.client import GitLabClient, GitLabAPIError
from review_agent.linters.engine import LintEngine, classify_file
from review_agent.logging_config import get_logger

logger = get_logger("core.reviewer")

# System prompt for the LLM review
REVIEW_SYSTEM_PROMPT = """You are an expert code reviewer specializing in security, logic correctness, and best practices.
You are reviewing a GitLab Merge Request. Analyze the provided code changes and identify:

1. **Security Vulnerabilities**: SQL injection, XSS, command injection, hardcoded secrets, insecure crypto, SSRF, path traversal, etc.
2. **Logic Flaws**: Race conditions, off-by-one errors, null/None dereference, incorrect error handling, infinite loops, deadlocks.
3. **Best Practice Violations**: Missing input validation, improper exception handling, resource leaks, missing timeouts.
4. **Performance Issues**: N+1 queries, unnecessary allocations, blocking calls in async code.

For each finding, respond in the following JSON format (array of objects):
```json
[
  {
    "file": "path/to/file.py",
    "line": 42,
    "severity": "critical|error|warning|info",
    "category": "security|logic|performance|best-practice",
    "message": "Clear explanation of the issue",
    "suggestion": "How to fix it (optional code snippet)"
  }
]
```

Rules:
- Only report genuine issues, not style preferences (linting handles style).
- Be specific about the line number and file.
- Provide actionable suggestions.
- If no issues are found, return an empty array: []
- Focus on the CHANGED lines (lines with + prefix in the diff).
- For YAML/JSON, check for misconfigurations, exposed secrets, and structural issues.
- For Ansible, check for idempotency issues, missing error handling, and privilege escalation.
"""


class ReviewOrchestrator:
    """
    Orchestrates the complete MR review pipeline.

    Manages the lifecycle of a review from webhook trigger
    to comment posting.
    """

    def __init__(self):
        self._gitlab = GitLabClient()
        self._lint_engine = LintEngine()

    async def review_mr(
        self,
        project_id: int,
        mr_iid: int,
        is_update: bool = False,
    ) -> ReviewResult:
        """
        Execute the full review pipeline for a Merge Request.

        Args:
            project_id: GitLab project ID.
            mr_iid: Merge Request IID.
            is_update: Whether this is a re-review triggered by /update.

        Returns:
            ReviewResult with all findings and status.
        """
        start_time = time.time()
        result = ReviewResult(project_id=project_id, mr_iid=mr_iid)

        try:
            # Step 1: Fetch MR context and changes
            logger.info(
                "review_started",
                project_id=project_id,
                mr_iid=mr_iid,
                is_update=is_update,
            )

            mr_context = await self._fetch_mr_context(project_id, mr_iid)
            if not mr_context.changes:
                result.status = ReviewStatus.COMPLETED
                result.summary = "No reviewable file changes detected in this MR."
                await self._post_summary(result, mr_context)
                return result

            # Step 2: Run static analysis
            result.status = ReviewStatus.LINTING
            lint_report = self._run_linting(mr_context.changes)
            result.lint_report = lint_report

            # Step 3: If linting finds critical errors, stop and report
            if not lint_report.passed and lint_report.error_count > 0:
                result.status = ReviewStatus.LINT_FAILED
                result.summary = self._build_lint_failure_summary(lint_report)
                await self._post_lint_comments(result, mr_context)
                await self._post_summary(result, mr_context)
                result.duration_ms = (time.time() - start_time) * 1000
                return result

            # Step 4: Invoke LLM for deep review
            result.status = ReviewStatus.REVIEWING
            llm_comments = await self._llm_review(mr_context)
            result.comments = llm_comments

            # Step 5: Post all comments to GitLab
            result.status = ReviewStatus.COMPLETED
            result.summary = self._build_review_summary(result)
            await self._post_all_comments(result, mr_context)
            await self._post_summary(result, mr_context)

            # Step 6: Add label
            try:
                await self._gitlab.add_mr_label(
                    project_id, mr_iid, settings.review_label
                )
            except GitLabAPIError:
                pass  # Non-critical

            logger.info(
                "review_completed",
                project_id=project_id,
                mr_iid=mr_iid,
                total_findings=result.total_findings,
                lint_findings=lint_report.finding_count,
                llm_comments=len(llm_comments),
                duration_ms=round((time.time() - start_time) * 1000, 1),
            )

        except GitLabAPIError as e:
            result.status = ReviewStatus.FAILED
            result.error = f"GitLab API error: {str(e)}"
            logger.error("review_gitlab_error", error=str(e))

        except Exception as e:
            result.status = ReviewStatus.FAILED
            result.error = f"Review failed: {str(e)}"
            logger.exception("review_unexpected_error", error=str(e))

        result.duration_ms = (time.time() - start_time) * 1000
        return result

    # --- Pipeline Steps ---

    async def _fetch_mr_context(
        self, project_id: int, mr_iid: int
    ) -> MRContext:
        """Fetch MR details and file changes from GitLab."""
        mr_data = await self._gitlab.get_mr_changes(project_id, mr_iid)

        mr_context = MRContext(
            project_id=project_id,
            mr_iid=mr_iid,
            source_branch=mr_data.get("source_branch", ""),
            target_branch=mr_data.get("target_branch", ""),
            title=mr_data.get("title", ""),
            description=mr_data.get("description", ""),
            author=mr_data.get("author", {}).get("username", ""),
            base_sha=mr_data.get("diff_refs", {}).get("base_sha", ""),
            head_sha=mr_data.get("diff_refs", {}).get("head_sha", ""),
            start_sha=mr_data.get("diff_refs", {}).get("start_sha", ""),
            web_url=mr_data.get("web_url", ""),
        )

        # Process changes
        changes = mr_data.get("changes", [])
        for change in changes[: settings.max_diff_files]:
            file_path = change.get("new_path", "")
            file_type = classify_file(file_path)

            if file_type == FileType.UNKNOWN:
                continue

            # Skip deleted files
            if change.get("deleted_file", False):
                continue

            # Skip files that are too large
            diff = change.get("diff", "")

            # Fetch full file content for linting
            content = ""
            if not change.get("deleted_file", False):
                try:
                    content = await self._gitlab.get_file_content(
                        project_id,
                        file_path,
                        mr_context.head_sha,
                    )
                except GitLabAPIError:
                    logger.warning(
                        "file_fetch_failed",
                        file=file_path,
                    )
                    continue

            # Check file size
            if len(content) > settings.max_file_size_kb * 1024:
                logger.info("file_too_large", file=file_path)
                continue

            file_change = FileChange(
                path=file_path,
                old_path=change.get("old_path"),
                content=content,
                diff=diff,
                file_type=file_type,
                is_new=change.get("new_file", False),
                is_deleted=change.get("deleted_file", False),
                is_renamed=change.get("renamed_file", False),
            )
            mr_context.changes.append(file_change)

        logger.info(
            "mr_context_fetched",
            project_id=project_id,
            mr_iid=mr_iid,
            total_changes=len(changes),
            reviewable_changes=len(mr_context.changes),
        )

        return mr_context

    def _run_linting(self, changes: list[FileChange]) -> LintReport:
        """Run static analysis on all changed files."""
        return self._lint_engine.analyze(changes)

    async def _llm_review(self, mr_context: MRContext) -> list[ReviewComment]:
        """
        Invoke Copilot CLI for deep code review.

        Builds a structured prompt with the diff content and
        parses the JSON response into ReviewComment objects.
        """
        session_name = CopilotClient.build_session_name(
            mr_context.project_id, mr_context.mr_iid
        )
        copilot = CopilotClient(session_name=session_name)
        copilot.start_session(session_name)

        # Build the review prompt
        prompt = self._build_review_prompt(mr_context)

        # Invoke Copilot
        response = copilot.invoke(prompt)

        if not response.success:
            logger.error(
                "llm_review_failed",
                session=session_name,
                error=response.error,
            )
            return []

        # Parse the response
        comments = self._parse_llm_response(response.content)

        logger.info(
            "llm_review_completed",
            session=session_name,
            comments_found=len(comments),
        )

        return comments

    def _build_review_prompt(self, mr_context: MRContext) -> str:
        """Build the prompt for the LLM review."""
        parts = [REVIEW_SYSTEM_PROMPT]
        parts.append(f"\n## Merge Request: {mr_context.title}")
        parts.append(f"**Author:** {mr_context.author}")
        parts.append(f"**Branch:** {mr_context.source_branch} → {mr_context.target_branch}")

        if mr_context.description:
            parts.append(f"\n**Description:**\n{mr_context.description[:500]}")

        parts.append("\n## Changed Files:\n")

        for change in mr_context.changes:
            parts.append(f"### File: `{change.path}` ({change.file_type.value})")
            if change.is_new:
                parts.append("*(new file)*")

            # Include the diff (truncated if too long)
            diff = change.diff
            if len(diff) > 5000:
                diff = diff[:5000] + "\n... [truncated]"

            parts.append(f"```diff\n{diff}\n```\n")

        parts.append(
            "\nProvide your review findings as a JSON array. "
            "If no issues found, return `[]`."
        )

        return "\n".join(parts)

    def _parse_llm_response(self, content: str) -> list[ReviewComment]:
        """Parse the LLM response into ReviewComment objects."""
        comments: list[ReviewComment] = []

        # Try to extract JSON from the response
        json_str = self._extract_json(content)
        if not json_str:
            logger.warning("llm_response_no_json", content_preview=content[:200])
            return comments

        try:
            findings = json.loads(json_str)
            if not isinstance(findings, list):
                findings = [findings]

            for finding in findings[: settings.max_comments_per_review]:
                try:
                    comment = ReviewComment(
                        file_path=finding.get("file", ""),
                        line=int(finding.get("line", 1)),
                        body=self._format_llm_comment(finding),
                        severity=Severity(finding.get("severity", "info")),
                        category=finding.get("category", "general"),
                        source="llm",
                    )
                    comments.append(comment)
                except (ValueError, KeyError) as e:
                    logger.warning("llm_finding_parse_error", error=str(e))
                    continue

        except json.JSONDecodeError as e:
            logger.warning("llm_response_json_error", error=str(e))

        return comments

    def _extract_json(self, content: str) -> Optional[str]:
        """Extract JSON array from LLM response (may be wrapped in markdown)."""
        # Try to find JSON in code blocks
        code_block_match = re.search(
            r"```(?:json)?\s*\n?([\s\S]*?)\n?```", content
        )
        if code_block_match:
            return code_block_match.group(1).strip()

        # Try to find raw JSON array
        array_match = re.search(r"\[[\s\S]*\]", content)
        if array_match:
            return array_match.group(0)

        return None

    def _format_llm_comment(self, finding: dict) -> str:
        """Format a single LLM finding as a markdown comment body."""
        parts = [finding.get("message", "")]

        suggestion = finding.get("suggestion")
        if suggestion:
            parts.append(f"\n**Suggestion:**\n{suggestion}")

        return "\n".join(parts)

    # --- Comment Posting ---

    async def _post_lint_comments(
        self, result: ReviewResult, mr_context: MRContext
    ) -> None:
        """Post lint findings as inline comments on the MR."""
        if not result.lint_report:
            return

        posted = 0
        for finding in result.lint_report.findings[: settings.max_comments_per_review]:
            try:
                position = self._gitlab.build_position(
                    base_sha=mr_context.base_sha,
                    head_sha=mr_context.head_sha,
                    start_sha=mr_context.start_sha,
                    new_path=finding.file_path,
                    new_line=finding.line,
                )

                body = finding.as_comment()
                if finding.suggestion:
                    body += f"\n\n**Fix:** {finding.suggestion}"

                await self._gitlab.post_mr_discussion(
                    mr_context.project_id,
                    mr_context.mr_iid,
                    body,
                    position,
                )
                posted += 1

            except GitLabAPIError as e:
                # Line might not be in the diff, skip
                logger.debug(
                    "lint_comment_post_failed",
                    file=finding.file_path,
                    line=finding.line,
                    error=str(e),
                )

        logger.info("lint_comments_posted", count=posted)

    async def _post_all_comments(
        self, result: ReviewResult, mr_context: MRContext
    ) -> None:
        """Post all review comments (lint + LLM) as inline discussions."""
        # Post lint findings
        await self._post_lint_comments(result, mr_context)

        # Post LLM comments
        posted = 0
        for comment in result.comments:
            try:
                position = self._gitlab.build_position(
                    base_sha=mr_context.base_sha,
                    head_sha=mr_context.head_sha,
                    start_sha=mr_context.start_sha,
                    new_path=comment.file_path,
                    new_line=comment.line,
                )

                body = comment.format_body()
                await self._gitlab.post_mr_discussion(
                    mr_context.project_id,
                    mr_context.mr_iid,
                    body,
                    position,
                )
                posted += 1

            except GitLabAPIError as e:
                logger.debug(
                    "llm_comment_post_failed",
                    file=comment.file_path,
                    line=comment.line,
                    error=str(e),
                )

        logger.info("llm_comments_posted", count=posted)

    async def _post_summary(
        self, result: ReviewResult, mr_context: MRContext
    ) -> None:
        """Post a summary note on the MR."""
        if not settings.post_summary:
            return

        try:
            await self._gitlab.post_mr_note(
                mr_context.project_id,
                mr_context.mr_iid,
                result.summary,
            )
        except GitLabAPIError as e:
            logger.error("summary_post_failed", error=str(e))

    # --- Summary Builders ---

    def _build_lint_failure_summary(self, lint_report: LintReport) -> str:
        """Build a summary for lint failures."""
        lines = [
            "## \U0001f6a8 AI Review: Static Analysis Failed\n",
            f"**Files checked:** {lint_report.files_checked}",
            f"**Errors:** {lint_report.error_count}",
            f"**Warnings:** {lint_report.warning_count}\n",
            "Static analysis found critical issues that must be resolved "
            "before a full code review can proceed. Please fix the lint "
            "errors and comment `/update` to re-trigger the review.\n",
            "---",
            "*Powered by MR Review Agent*",
        ]
        return "\n".join(lines)

    def _build_review_summary(self, result: ReviewResult) -> str:
        """Build a comprehensive review summary."""
        lint_count = result.lint_report.finding_count if result.lint_report else 0
        llm_count = len(result.comments)
        total = lint_count + llm_count

        if total == 0:
            return (
                "## \u2705 AI Review: No Issues Found\n\n"
                "The code changes look good! No security vulnerabilities, "
                "logic flaws, or significant issues were detected.\n\n"
                "---\n*Powered by MR Review Agent*"
            )

        # Categorize findings
        severity_counts = {"critical": 0, "error": 0, "warning": 0, "info": 0}
        for comment in result.comments:
            severity_counts[comment.severity.value] += 1
        if result.lint_report:
            for finding in result.lint_report.findings:
                severity_counts[finding.severity.value] += 1

        # Build summary
        icon = "\U0001f6a8" if result.has_critical else "\u26a0\ufe0f"
        lines = [
            f"## {icon} AI Review Summary\n",
            f"**Total findings:** {total}",
            f"| Severity | Count |",
            f"|----------|-------|",
        ]

        for sev, count in severity_counts.items():
            if count > 0:
                emoji = Severity(sev).emoji
                lines.append(f"| {emoji} {sev.capitalize()} | {count} |")

        lines.append("")
        lines.append(
            f"**Static Analysis:** {lint_count} finding(s) | "
            f"**Deep Review:** {llm_count} finding(s)"
        )
        lines.append(f"\n**Review duration:** {result.duration_ms:.0f}ms")
        lines.append(
            "\nPlease address the findings above. "
            "Comment `/update` to re-trigger the review after making changes."
        )
        lines.append("\n---\n*Powered by MR Review Agent*")

        return "\n".join(lines)

    async def close(self) -> None:
        """Clean up resources."""
        await self._gitlab.close()
