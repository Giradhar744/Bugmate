"""
main.py

Entry point for the AI Contributor Agent.

Usage examples:
  # Run on a specific issue
  python main.py --repo spf13/cobra --issue 1234

  # List open issues for a repo
  python main.py --repo spf13/cobra --list-issues

  # Run with explicit API keys (or set in .env)
  python main.py --repo gin-gonic/gin --issue 567 --gemini-key YOUR_KEY
"""

import argparse
import json
import os
import sys
import tempfile

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

from github_fetcher import fetch_issue, list_open_issues, APPROVED_REPOS
from agent.orchestrator import run_agent

load_dotenv()
console = Console()


def cmd_list_issues(args):
    """List open issues for the given repo."""
    console.print(f"\n[bold cyan]Open issues for {args.repo}[/bold cyan]\n")
    issues = list_open_issues(args.repo, max_issues=30, token=os.getenv("GITHUB_TOKEN"))

    if issues and "error" in issues[0]:
        console.print(f"[red]Error:[/red] {issues[0]['error']}")
        sys.exit(1)

    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("#", style="dim", width=6)
    table.add_column("Title", min_width=40)
    table.add_column("Labels", style="cyan")
    table.add_column("URL", style="dim")

    for issue in issues:
        table.add_row(
            str(issue["number"]),
            issue["title"][:70],
            ", ".join(issue["labels"]) or "-",
            issue["url"],
        )

    console.print(table)
    console.print(f"\n[dim]Run: python main.py --repo {args.repo} --issue <number>[/dim]\n")


def cmd_run_agent(args):
    """Fetch the issue and run the agent."""

    # ── Validate API keys ──
    gemini_key = args.gemini_key or os.getenv("GEMINI_API_KEY")
    if not gemini_key:
        console.print("[red]Error:[/red] GEMINI_API_KEY not set. Add it to .env or pass --gemini-key")
        sys.exit(1)

    github_token = args.github_token or os.getenv("GITHUB_TOKEN")
    if not github_token:
        console.print("[yellow]Warning:[/yellow] GITHUB_TOKEN not set — using unauthenticated GitHub API (60 req/hr limit)")

    # ── Fetch issue ──
    console.print(f"\n[bold]Fetching issue #{args.issue} from {args.repo}...[/bold]")
    issue_data = fetch_issue(args.repo, args.issue, token=github_token)

    if "error" in issue_data:
        console.print(f"[red]Error fetching issue:[/red] {issue_data['error']}")
        sys.exit(1)

    console.print(Panel(
        f"[bold]{issue_data['title']}[/bold]\n\n"
        f"[dim]{(issue_data['body'] or '')[:300]}{'...' if len(issue_data.get('body','')) > 300 else ''}[/dim]",
        title=f"Issue #{issue_data['number']} — {args.repo}",
        border_style="cyan",
    ))

    # ── Set up workspace ──
    workspace_dir = args.workspace or os.path.join(tempfile.gettempdir(), "ai_contributor_workspace")
    output_dir = args.output or os.path.join(os.path.dirname(__file__), "sample_output")
    os.makedirs(workspace_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)

    console.print(f"[dim]Workspace: {workspace_dir}[/dim]")
    console.print(f"[dim]Output:    {output_dir}[/dim]\n")

    # ── Run agent ──
    result = run_agent(
        issue_number=issue_data["number"],
        issue_title=issue_data["title"],
        issue_body=issue_data["body"],
        repo_name=args.repo,
        repo_url=issue_data["repo_url"],
        workspace_dir=workspace_dir,
        output_dir=output_dir,
        gemini_api_key=gemini_key,
        max_turns=args.max_turns,
    )

    # ── Print result ──
    if result.get("status") == "success":
        console.print("\n[bold green]✅ Agent completed successfully![/bold green]")
        console.print(f"  PR Title  : {result['pr_title']}")
        console.print(f"  Branch    : {result['pr_branch']}")
        console.print(f"  Validation: {result['validation']['overall']}")
        console.print(f"  Output dir: {result['output_dir']}\n")

        # Save JSON result summary
        result_path = os.path.join(result["output_dir"], "result.json")
        with open(result_path, "w") as f:
            json.dump({k: v for k, v in result.items() if k != "diff"}, f, indent=2)
        console.print(f"  Full result saved to: {result_path}\n")
    else:
        console.print(f"\n[red]Agent failed:[/red] {result.get('error', 'Unknown error')}")
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="AI Contributor Agent — solves GitHub issues in Go repos",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --repo spf13/cobra --list-issues
  python main.py --repo spf13/cobra --issue 1234
  python main.py --repo gin-gonic/gin --issue 567 --max-turns 15

Approved repos:
  """ + "\n  ".join(APPROVED_REPOS),
    )

    parser.add_argument(
        "--repo", required=True,
        choices=APPROVED_REPOS,
        help="Target repository (owner/name)",
    )
    parser.add_argument(
        "--issue", type=int,
        help="GitHub issue number to solve",
    )
    parser.add_argument(
        "--list-issues", action="store_true",
        help="List open issues for the repo and exit",
    )
    parser.add_argument(
        "--gemini-key",
        help="Gemini API key (or set GEMINI_API_KEY in .env)",
    )
    parser.add_argument(
        "--github-token",
        help="GitHub personal access token (or set GITHUB_TOKEN in .env)",
    )
    parser.add_argument(
        "--workspace",
        help="Directory to clone repos into (default: system temp dir)",
    )
    parser.add_argument(
        "--output",
        help="Directory to save outputs (default: ./sample_output)",
    )
    parser.add_argument(
        "--max-turns", type=int, default=20,
        help="Max agent tool-calling turns (default: 20)",
    )

    args = parser.parse_args()

    if args.list_issues:
        cmd_list_issues(args)
    elif args.issue:
        cmd_run_agent(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
