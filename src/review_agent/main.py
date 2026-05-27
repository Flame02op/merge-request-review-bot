"""
Application entry point.

Provides the CLI interface for starting the MR Review Agent server.
"""

import argparse
import sys

import uvicorn

from review_agent.config import settings


def main() -> None:
    """Main entry point for the MR Review Agent."""
    parser = argparse.ArgumentParser(
        prog="mr-review-agent",
        description="GitLab MR Review Agent powered by GitHub Copilot CLI",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # serve command
    serve_parser = subparsers.add_parser("serve", help="Start the webhook server")
    serve_parser.add_argument(
        "--host", "-H", default=settings.host, help="Server host"
    )
    serve_parser.add_argument(
        "--port", "-p", type=int, default=settings.port, help="Server port"
    )
    serve_parser.add_argument(
        "--workers", "-w", type=int, default=settings.workers, help="Worker count"
    )
    serve_parser.add_argument(
        "--reload", action="store_true", help="Enable auto-reload (dev only)"
    )
    serve_parser.add_argument(
        "--log-level", "-l", default=settings.log_level, help="Log level"
    )

    # validate command
    validate_parser = subparsers.add_parser(
        "validate", help="Validate configuration and dependencies"
    )

    args = parser.parse_args()

    if args.command == "serve":
        _run_server(args)
    elif args.command == "validate":
        _validate_config()
    else:
        parser.print_help()
        sys.exit(1)


def _run_server(args: argparse.Namespace) -> None:
    """Start the uvicorn server."""
    print(f"Starting MR Review Agent on {args.host}:{args.port}")
    print(f"  Workers: {args.workers}")
    print(f"  GitLab URL: {settings.gitlab_url}")
    print(f"  Copilot binary: {settings.copilot_binary}")
    print(f"  Update command: {settings.update_command}")
    print(f"  Docs: http://{args.host}:{args.port}/docs")
    print()

    uvicorn.run(
        "review_agent.webhook.server:app",
        host=args.host,
        port=args.port,
        workers=args.workers,
        reload=args.reload,
        log_level=args.log_level.lower(),
        access_log=True,
    )


def _validate_config() -> None:
    """Validate configuration and check dependencies."""
    import subprocess

    print("Validating MR Review Agent configuration...\n")
    errors: list[str] = []

    # Check GitLab token
    if not settings.gitlab_token:
        errors.append("REVIEW_AGENT_GITLAB_TOKEN is not set")
    else:
        print("  [OK] GitLab token configured")

    # Check Copilot binary
    try:
        result = subprocess.run(
            [settings.copilot_binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            print(f"  [OK] Copilot CLI: {result.stdout.strip()}")
        else:
            errors.append(f"Copilot CLI returned error: {result.stderr.strip()}")
    except FileNotFoundError:
        errors.append(f"Copilot CLI not found: {settings.copilot_binary}")
    except subprocess.TimeoutExpired:
        errors.append("Copilot CLI timed out")

    # Check ruff
    try:
        result = subprocess.run(
            ["ruff", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            print(f"  [OK] Ruff: {result.stdout.strip()}")
    except FileNotFoundError:
        errors.append("ruff not found (pip install ruff)")

    # Check yamllint
    try:
        result = subprocess.run(
            ["yamllint", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            print(f"  [OK] yamllint: {result.stdout.strip()}")
    except FileNotFoundError:
        errors.append("yamllint not found (pip install yamllint)")

    # Check ansible-lint
    try:
        result = subprocess.run(
            ["ansible-lint", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            version_line = result.stdout.strip().split("\n")[0]
            print(f"  [OK] ansible-lint: {version_line}")
    except FileNotFoundError:
        errors.append("ansible-lint not found (pip install ansible-lint)")

    print()
    if errors:
        print("ERRORS:")
        for err in errors:
            print(f"  [FAIL] {err}")
        sys.exit(1)
    else:
        print("All checks passed! Ready to start.")


if __name__ == "__main__":
    main()
