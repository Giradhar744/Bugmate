"""
github_fetcher.py

Fetches GitHub issue details using the PyGithub library.
Supports fetching by issue number or by listing open issues for a repo.
"""

import os
from github import Github
from github.GithubException import UnknownObjectException


# Approved repositories for this assignment
APPROVED_REPOS = [
    "gin-gonic/gin",
    "spf13/cobra",
    "go-playground/validator",
    "golangci/golangci-lint",
]


def get_github_client(token: str = None) -> Github:
    """Create a GitHub client. Uses token from arg or GITHUB_TOKEN env var."""
    token = token or os.getenv("GITHUB_TOKEN")
    if token:
        return Github(token)
    # Unauthenticated — 60 req/hr limit, fine for dev
    return Github()


def fetch_issue(repo_name: str, issue_number: int, token: str = None) -> dict:
    """
    Fetch a single GitHub issue by number.

    Returns a dict with:
      - number, title, body, url
      - repo_name, repo_url (clone URL)
      - labels, state
    """
    if repo_name not in APPROVED_REPOS:
        return {
            "error": f"Repo '{repo_name}' is not in the approved list: {APPROVED_REPOS}"
        }

    g = get_github_client(token)

    try:
        repo = g.get_repo(repo_name)
        issue = repo.get_issue(number=issue_number)

        if issue.pull_request:
            return {"error": f"Issue #{issue_number} is a pull request, not an issue."}

        return {
            "number": issue.number,
            "title": issue.title,
            "body": issue.body or "",
            "url": issue.html_url,
            "state": issue.state,
            "labels": [label.name for label in issue.labels],
            "repo_name": repo_name,
            "repo_url": repo.clone_url,
            "repo_ssh_url": repo.ssh_url,
        }

    except UnknownObjectException:
        return {"error": f"Issue #{issue_number} not found in {repo_name}"}
    except Exception as e:
        return {"error": str(e)}


def list_open_issues(repo_name: str, max_issues: int = 20, token: str = None) -> list:
    """
    List open issues for a repo (excluding PRs).
    Useful for browsing what's available to solve.
    """
    if repo_name not in APPROVED_REPOS:
        return [{"error": f"Repo '{repo_name}' not in approved list"}]

    g = get_github_client(token)

    try:
        repo = g.get_repo(repo_name)
        issues = []

        for issue in repo.get_issues(state="open"):
            if issue.pull_request:
                continue  # Skip PRs
            issues.append({
                "number": issue.number,
                "title": issue.title,
                "labels": [l.name for l in issue.labels],
                "url": issue.html_url,
                "created_at": issue.created_at.isoformat(),
            })
            if len(issues) >= max_issues:
                break

        return issues

    except Exception as e:
        return [{"error": str(e)}]
