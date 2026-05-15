"""
GitLab API Client.

Handles all interactions with the GitLab API including:
- Fetching MR details and diffs
- Posting inline discussion comments
- Posting summary notes
- Adding labels
"""

from typing import Any, Optional

import httpx

from review_agent.config import settings
from review_agent.logging_config import get_logger

logger = get_logger("gitlab.client")


class GitLabAPIError(Exception):
    """Raised when a GitLab API call fails."""

    def __init__(self, status_code: int, message: str, url: str = ""):
        self.status_code = status_code
        self.url = url
        super().__init__(f"GitLab API error ({status_code}): {message} [{url}]")


class GitLabClient:
    """
    Async HTTP client for the GitLab REST API v4.

    Provides methods for MR-related operations needed by the review agent.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
    ):
        self._base_url = (base_url or settings.gitlab_api_url).rstrip("/")
        self._token = token or settings.gitlab_token
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={
                    "PRIVATE-TOKEN": self._token,
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(30.0, connect=10.0),
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        """Make an API request with error handling."""
        client = await self._get_client()
        url = path if path.startswith("http") else path

        try:
            response = await client.request(method, url, **kwargs)

            if response.status_code >= 400:
                raise GitLabAPIError(
                    status_code=response.status_code,
                    message=response.text[:500],
                    url=url,
                )

            if response.status_code == 204:
                return None

            return response.json()

        except httpx.TimeoutException as e:
            logger.error("gitlab_api_timeout", url=url, error=str(e))
            raise GitLabAPIError(408, f"Request timed out: {url}", url)

        except httpx.HTTPError as e:
            logger.error("gitlab_api_http_error", url=url, error=str(e))
            raise GitLabAPIError(0, str(e), url)

    # --- MR Operations ---

    async def get_mr(self, project_id: int, mr_iid: int) -> dict[str, Any]:
        """Get merge request details."""
        path = f"/projects/{project_id}/merge_requests/{mr_iid}"
        return await self._request("GET", path)

    async def get_mr_changes(self, project_id: int, mr_iid: int) -> dict[str, Any]:
        """Get merge request changes (diffs)."""
        path = f"/projects/{project_id}/merge_requests/{mr_iid}/changes"
        return await self._request("GET", path)

    async def get_mr_diffs(
        self,
        project_id: int,
        mr_iid: int,
        page: int = 1,
        per_page: int = 100,
    ) -> list[dict[str, Any]]:
        """Get merge request diff versions."""
        path = f"/projects/{project_id}/merge_requests/{mr_iid}/diffs"
        return await self._request(
            "GET", path, params={"page": page, "per_page": per_page}
        )

    async def get_mr_diff_version(
        self,
        project_id: int,
        mr_iid: int,
        version_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Get a specific diff version or the latest."""
        if version_id:
            path = f"/projects/{project_id}/merge_requests/{mr_iid}/versions/{version_id}"
        else:
            # Get latest version
            versions = await self._request(
                "GET",
                f"/projects/{project_id}/merge_requests/{mr_iid}/versions",
            )
            if not versions:
                return {}
            return versions[0]
        return await self._request("GET", path)

    async def get_file_content(
        self,
        project_id: int,
        file_path: str,
        ref: str,
    ) -> str:
        """Get raw file content from a specific ref."""
        import urllib.parse

        encoded_path = urllib.parse.quote(file_path, safe="")
        path = f"/projects/{project_id}/repository/files/{encoded_path}/raw"
        client = await self._get_client()
        response = await client.get(path, params={"ref": ref})

        if response.status_code >= 400:
            raise GitLabAPIError(
                status_code=response.status_code,
                message=f"Failed to fetch file: {file_path}",
                url=path,
            )

        return response.text

    # --- Comment Operations ---

    async def post_mr_note(
        self,
        project_id: int,
        mr_iid: int,
        body: str,
    ) -> dict[str, Any]:
        """Post a general note/comment on the MR."""
        path = f"/projects/{project_id}/merge_requests/{mr_iid}/notes"
        result = await self._request("POST", path, json={"body": body})
        logger.info(
            "gitlab_note_posted",
            project_id=project_id,
            mr_iid=mr_iid,
            note_length=len(body),
        )
        return result

    async def post_mr_discussion(
        self,
        project_id: int,
        mr_iid: int,
        body: str,
        position: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Post an inline discussion comment on a specific line in the MR diff.

        Args:
            project_id: GitLab project ID.
            mr_iid: Merge request IID.
            body: Comment body (markdown).
            position: Position object with file, line, and SHA details.
        """
        path = f"/projects/{project_id}/merge_requests/{mr_iid}/discussions"
        payload = {
            "body": body,
            "position": position,
        }

        result = await self._request("POST", path, json=payload)
        logger.info(
            "gitlab_discussion_posted",
            project_id=project_id,
            mr_iid=mr_iid,
            file=position.get("new_path", ""),
            line=position.get("new_line"),
        )
        return result

    def build_position(
        self,
        base_sha: str,
        head_sha: str,
        start_sha: str,
        new_path: str,
        new_line: int,
        old_path: Optional[str] = None,
        old_line: Optional[int] = None,
        position_type: str = "text",
    ) -> dict[str, Any]:
        """
        Build a position object for inline comments.

        Args:
            base_sha: SHA of the base commit (target branch head).
            head_sha: SHA of the head commit (source branch head).
            start_sha: SHA of the start commit for the diff.
            new_path: File path in the new version.
            new_line: Line number in the new version.
            old_path: File path in the old version (if renamed).
            old_line: Line number in the old version.
            position_type: Type of position ('text' or 'image').

        Returns:
            Position dict for the GitLab API.
        """
        position = {
            "position_type": position_type,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "start_sha": start_sha,
            "new_path": new_path,
            "new_line": new_line,
        }

        if old_path:
            position["old_path"] = old_path
        else:
            position["old_path"] = new_path

        if old_line:
            position["old_line"] = old_line

        return position

    # --- Label Operations ---

    async def add_mr_label(
        self,
        project_id: int,
        mr_iid: int,
        label: str,
    ) -> dict[str, Any]:
        """Add a label to the MR."""
        mr = await self.get_mr(project_id, mr_iid)
        current_labels = mr.get("labels", [])
        if label not in current_labels:
            current_labels.append(label)
            path = f"/projects/{project_id}/merge_requests/{mr_iid}"
            return await self._request(
                "PUT", path, json={"labels": ",".join(current_labels)}
            )
        return mr

    # --- Utility ---

    async def get_project(self, project_id: int) -> dict[str, Any]:
        """Get project details."""
        path = f"/projects/{project_id}"
        return await self._request("GET", path)
