"""
FastAPI Webhook Server.

Handles incoming GitLab webhook events for:
- Merge Request events (open/reopen triggers review)
- Note events (comment with /update triggers re-review)

Reviews are processed asynchronously in background tasks
to avoid blocking the webhook response.
"""

import hashlib
import hmac
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from review_agent.config import settings
from review_agent.core.reviewer import ReviewOrchestrator
from review_agent.logging_config import get_logger, setup_logging
from review_agent.webhook.models import MergeRequestEvent, NoteEvent

logger = get_logger("webhook.server")

# Track in-flight reviews to prevent duplicates
_active_reviews: dict[str, float] = {}
_REVIEW_COOLDOWN_SECONDS = 30  # Minimum seconds between reviews for same MR


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    setup_logging(level=settings.log_level, fmt=settings.log_format)
    logger.info(
        "server_starting",
        host=settings.host,
        port=settings.port,
    )
    yield
    logger.info("server_stopping")


app = FastAPI(
    title="MR Review Agent",
    description=(
        "GitLab Merge Request review agent powered by GitHub Copilot CLI. "
        "Performs static analysis and LLM-powered code review."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- Webhook Security ---


def verify_webhook_token(
    request_token: str | None,
) -> None:
    """
    Verify the webhook secret token.

    GitLab sends the secret as the X-Gitlab-Token header.
    """
    if not settings.gitlab_webhook_secret:
        # No secret configured, skip verification
        return

    if not request_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing webhook token",
        )

    if not hmac.compare_digest(request_token, settings.gitlab_webhook_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook token",
        )


def _review_key(project_id: int, mr_iid: int) -> str:
    """Generate a unique key for tracking active reviews."""
    return f"{project_id}:{mr_iid}"


def _is_review_in_cooldown(project_id: int, mr_iid: int) -> bool:
    """Check if a review is already in progress or was recently completed."""
    key = _review_key(project_id, mr_iid)
    last_review = _active_reviews.get(key, 0)
    return (time.time() - last_review) < _REVIEW_COOLDOWN_SECONDS


def _mark_review_started(project_id: int, mr_iid: int) -> None:
    """Mark a review as started."""
    key = _review_key(project_id, mr_iid)
    _active_reviews[key] = time.time()


def _mark_review_completed(project_id: int, mr_iid: int) -> None:
    """Mark a review as completed (remove from active)."""
    key = _review_key(project_id, mr_iid)
    _active_reviews.pop(key, None)


# --- Background Task ---


async def _execute_review(
    project_id: int,
    mr_iid: int,
    is_update: bool = False,
) -> None:
    """
    Execute the review pipeline as a background task.

    This runs asynchronously after the webhook response is sent.
    """
    _mark_review_started(project_id, mr_iid)

    try:
        orchestrator = ReviewOrchestrator()
        result = await orchestrator.review_mr(
            project_id=project_id,
            mr_iid=mr_iid,
            is_update=is_update,
        )

        logger.info(
            "review_task_completed",
            project_id=project_id,
            mr_iid=mr_iid,
            status=result.status.value,
            findings=result.total_findings,
            duration_ms=round(result.duration_ms, 1),
        )

    except Exception as e:
        logger.exception(
            "review_task_failed",
            project_id=project_id,
            mr_iid=mr_iid,
            error=str(e),
        )
    finally:
        _mark_review_completed(project_id, mr_iid)


# --- Webhook Endpoints ---


@app.post(
    "/webhook",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Webhooks"],
    summary="GitLab webhook receiver",
)
async def handle_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_gitlab_token: str | None = Header(default=None),
    x_gitlab_event: str | None = Header(default=None),
):
    """
    Main webhook endpoint that receives all GitLab events.

    Routes events to the appropriate handler based on the
    X-Gitlab-Event header.
    """
    verify_webhook_token(x_gitlab_token)

    body = await request.json()
    object_kind = body.get("object_kind", "")

    logger.info(
        "webhook_received",
        event_type=x_gitlab_event,
        object_kind=object_kind,
    )

    if object_kind == "merge_request":
        return await _handle_mr_event(body, background_tasks)
    elif object_kind == "note":
        return await _handle_note_event(body, background_tasks)
    else:
        logger.debug("webhook_ignored", object_kind=object_kind)
        return {"status": "ignored", "reason": f"Unsupported event: {object_kind}"}


async def _handle_mr_event(
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    """Handle Merge Request webhook events."""
    try:
        event = MergeRequestEvent(**body)
    except Exception as e:
        logger.error("mr_event_parse_error", error=str(e))
        return {"status": "error", "reason": "Failed to parse MR event"}

    project_id = event.project.id
    mr_iid = event.object_attributes.iid
    action = event.object_attributes.action

    logger.info(
        "mr_event_received",
        project_id=project_id,
        mr_iid=mr_iid,
        action=action,
        state=event.object_attributes.state,
    )

    # Only review on open/reopen
    if not event.is_reviewable:
        return {
            "status": "skipped",
            "reason": f"MR action '{action}' does not trigger review",
        }

    # Check cooldown
    if _is_review_in_cooldown(project_id, mr_iid):
        return {
            "status": "skipped",
            "reason": "Review already in progress or recently completed",
        }

    # Schedule review
    background_tasks.add_task(_execute_review, project_id, mr_iid, False)

    return {
        "status": "accepted",
        "message": f"Review scheduled for MR !{mr_iid}",
        "project_id": str(project_id),
        "mr_iid": str(mr_iid),
    }


async def _handle_note_event(
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    """Handle Note (comment) webhook events."""
    try:
        event = NoteEvent(**body)
    except Exception as e:
        logger.error("note_event_parse_error", error=str(e))
        return {"status": "error", "reason": "Failed to parse note event"}

    # Only process MR notes
    if not event.is_mr_note:
        return {"status": "ignored", "reason": "Not a MR note"}

    # Check for /update command
    if not event.has_command(settings.update_command):
        return {"status": "ignored", "reason": "No update command found"}

    project_id = event.project.id
    mr_iid = event.merge_request.iid

    logger.info(
        "update_command_received",
        project_id=project_id,
        mr_iid=mr_iid,
        user=event.user.username if event.user else "unknown",
    )

    # Check cooldown
    if _is_review_in_cooldown(project_id, mr_iid):
        return {
            "status": "skipped",
            "reason": "Review already in progress or recently completed",
        }

    # Schedule re-review
    background_tasks.add_task(_execute_review, project_id, mr_iid, True)

    return {
        "status": "accepted",
        "message": f"Re-review scheduled for MR !{mr_iid}",
        "project_id": str(project_id),
        "mr_iid": str(mr_iid),
    }


# --- API Endpoints (for manual interaction) ---


class ManualReviewRequest(BaseModel):
    """Request body for manually triggering a review."""

    project_id: int
    mr_iid: int


@app.post(
    "/api/review",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["API"],
    summary="Manually trigger a review",
)
async def trigger_review(
    request: ManualReviewRequest,
    background_tasks: BackgroundTasks,
):
    """
    Manually trigger a review for a specific MR.

    Useful for testing or re-triggering reviews without
    using the /update comment.
    """
    if _is_review_in_cooldown(request.project_id, request.mr_iid):
        return {
            "status": "skipped",
            "reason": "Review already in progress or recently completed",
        }

    background_tasks.add_task(
        _execute_review, request.project_id, request.mr_iid, True
    )

    return {
        "status": "accepted",
        "message": f"Review scheduled for project {request.project_id} MR !{request.mr_iid}",
    }


# --- Health & Status ---


@app.get(
    "/health",
    tags=["System"],
    summary="Health check",
)
async def health_check():
    """Check service health and dependencies."""
    import subprocess

    # Check copilot binary
    copilot_ok = False
    try:
        result = subprocess.run(
            [settings.copilot_binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        copilot_ok = result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Check GitLab connectivity
    gitlab_ok = bool(settings.gitlab_token)

    return {
        "status": "healthy" if copilot_ok and gitlab_ok else "degraded",
        "copilot_available": copilot_ok,
        "gitlab_configured": gitlab_ok,
        "active_reviews": len(_active_reviews),
        "version": "1.0.0",
    }


@app.get(
    "/status",
    tags=["System"],
    summary="Active reviews status",
)
async def review_status():
    """Get the status of active/recent reviews."""
    now = time.time()
    active = {
        key: {
            "started_seconds_ago": round(now - ts, 1),
            "in_cooldown": (now - ts) < _REVIEW_COOLDOWN_SECONDS,
        }
        for key, ts in _active_reviews.items()
    }
    return {
        "active_reviews": active,
        "total_tracked": len(_active_reviews),
    }
