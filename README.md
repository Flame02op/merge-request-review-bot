# GitLab MR Review Agent

A production-grade GitLab Merge Request review agent powered by **GitHub Copilot CLI**. It listens to GitLab webhooks, performs static analysis using multiple linters, and conducts deep AI-powered code reviews.

![GitLab MR Review Agent](merge-request-review.jpg)

## Features

- **Webhook Integration**: Automatically triggers on MR open/reopen events.
- **On-Demand Re-review**: Listens for `/update` comments on the MR to re-trigger the review pipeline.
- **Static Analysis Engine**: Pre-filters code using specialized linters before invoking the LLM:
  - Python: `ruff`
  - YAML: `yamllint`
  - JSON: built-in parser + schema checks
  - Ansible: `ansible-lint`
- **LLM-Powered Review**: Uses GitHub Copilot CLI for deep logical and security reviews.
- **Inline Comments**: Posts both linting errors and AI review findings as inline discussions directly on the changed lines in the MR.
- **Session Management**: Maintains conversation context via deterministic Copilot CLI sessions (`session-<project_id>-<mr_iid>`).
- **Production Ready**: Built with FastAPI, structlog, comprehensive error handling, and a full test suite.

## Architecture

1. **Webhook Server**: FastAPI receives MR and Note events from GitLab.
2. **Review Orchestrator**: Fetches MR diffs and coordinates the pipeline.
3. **Lint Engine**: Writes changed files to a temporary directory and runs linters.
4. **Copilot Client**: If linting passes (or has no critical errors), invokes the Copilot CLI via subprocess.
5. **GitLab Client**: Parses the LLM's JSON response and posts inline comments and a final summary back to the MR.

## Prerequisites

- Python 3.11+
- GitHub Copilot CLI installed (`copilot` binary in PATH)
- GitLab API Token with `api` scope
- Webhook configured in your GitLab project

## Installation

```bash
# Clone the repository
git clone <repository-url>
cd mr-review-agent

# Install dependencies
pip install -e .

# (Optional) Install dev dependencies for testing
pip install -e ".[dev]"
```

## Configuration

Configuration is managed via environment variables or a `.env` file.

| Variable | Default | Description |
|----------|---------|-------------|
| `REVIEW_AGENT_GITLAB_URL` | `https://gitlab.com` | Your GitLab instance URL |
| `REVIEW_AGENT_GITLAB_TOKEN` | (empty) | GitLab Personal Access Token |
| `REVIEW_AGENT_GITLAB_WEBHOOK_SECRET` | (empty) | Secret token for webhook verification |
| `REVIEW_AGENT_COPILOT_BINARY` | `copilot` | Path to the Copilot CLI binary |
| `REVIEW_AGENT_COPILOT_MODEL` | `auto` | Model to use (e.g., `gpt-4`) |
| `REVIEW_AGENT_UPDATE_COMMAND` | `/update` | Comment command to trigger re-review |
| `REVIEW_AGENT_SEVERITY_THRESHOLD` | `info` | Minimum severity to fail the linting stage |
| `REVIEW_AGENT_PORT` | `8000` | Webhook server port |

## Usage

### 1. Validate Configuration

Before starting the server, you can validate that all dependencies (linters, Copilot CLI) and configurations are correct:

```bash
mr-review-agent validate
```

### 2. Start the Server

```bash
mr-review-agent serve --port 8000 --workers 4
```

### 3. Configure GitLab Webhook

In your GitLab project:
1. Go to **Settings > Webhooks**
2. URL: `http://<your-server-ip>:8000/webhook`
3. Secret token: (Optional, matches `REVIEW_AGENT_GITLAB_WEBHOOK_SECRET`)
4. Triggers: Select **Merge request events** and **Comments**
5. Add webhook

## Manual Trigger API

You can manually trigger a review for a specific MR via the REST API:

```bash
curl -X POST http://localhost:8000/api/review \
  -H "Content-Type: application/json" \
  -d '{"project_id": 123, "mr_iid": 42}'
```

## Development

Run the test suite:

```bash
pytest tests/ -v
```

The project uses `ruff` for linting and formatting.

## License

MIT
