"""
Webhook Event Models.

Pydantic models for parsing GitLab webhook payloads.
Supports Merge Request events and Note (comment) events.
"""

from typing import Any, Optional

from pydantic import BaseModel, Field


class GitLabUser(BaseModel):
    """GitLab user in webhook payload."""

    id: int = 0
    name: str = ""
    username: str = ""
    email: Optional[str] = None


class GitLabProject(BaseModel):
    """GitLab project in webhook payload."""

    id: int
    name: str = ""
    path_with_namespace: str = ""
    web_url: str = ""
    default_branch: str = "main"


class MergeRequestAttributes(BaseModel):
    """Merge request attributes from webhook."""

    model_config = {"extra": "allow"}

    id: int
    iid: int
    title: str = ""
    description: Optional[str] = None
    state: str = ""
    action: Optional[str] = None
    source_branch: str = ""
    target_branch: str = ""
    author_id: int = 0
    merge_status: str = ""
    url: str = ""
    last_commit: Optional[dict[str, Any]] = None


class NoteAttributes(BaseModel):
    """Note (comment) attributes from webhook."""

    model_config = {"extra": "allow"}

    id: int
    note: str = ""
    noteable_type: str = ""
    author_id: int = 0
    noteable_id: Optional[int] = None


class MergeRequestEvent(BaseModel):
    """GitLab Merge Request webhook event."""

    model_config = {"extra": "allow"}

    object_kind: str = "merge_request"
    event_type: Optional[str] = None
    user: Optional[GitLabUser] = None
    project: GitLabProject
    object_attributes: MergeRequestAttributes

    @property
    def is_open_action(self) -> bool:
        """Check if this is an MR open or reopen action."""
        action = self.object_attributes.action
        return action in ("open", "reopen")

    @property
    def is_update_action(self) -> bool:
        """Check if this is an MR update (new commits pushed)."""
        return self.object_attributes.action == "update"

    @property
    def is_reviewable(self) -> bool:
        """Check if this MR event should trigger a review."""
        return (
            self.is_open_action
            and self.object_attributes.state == "opened"
        )


class NoteEvent(BaseModel):
    """GitLab Note (comment) webhook event."""

    model_config = {"extra": "allow"}

    object_kind: str = "note"
    event_type: Optional[str] = None
    user: Optional[GitLabUser] = None
    project: GitLabProject
    object_attributes: NoteAttributes
    merge_request: Optional[MergeRequestAttributes] = None

    @property
    def is_mr_note(self) -> bool:
        """Check if this note is on a merge request."""
        return (
            self.object_attributes.noteable_type == "MergeRequest"
            and self.merge_request is not None
        )

    def has_command(self, command: str) -> bool:
        """Check if the note contains a specific command."""
        note_text = self.object_attributes.note.strip().lower()
        return command.lower() in note_text
