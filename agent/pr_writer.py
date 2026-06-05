"""
agent/pr_writer.py

Generates a pull request title and body based on:
- The original GitHub issue
- The plan the agent formed
- The actual changes made (diff)
- Validation results
"""

import os
from google import genai
from google.genai import types


def generate_pr_summary(
    issue_title: str,
    issue_body: str,
    issue_number: int,
    repo_name: str,
    plan: str,
    diff: str,
    validation_summary: str,
    client: genai.Client,
    router=None,   # LLMRouter instance (preferred); falls back to client directly
) -> dict:
    """
    Use Gemini to write a well-structured PR title and body.
    Returns dict with 'title', 'body', 'branch_name'.
    """
    prompt = f"""You are writing a pull request for an open-source Go project.

Repository: {repo_name}
Issue #{issue_number}: {issue_title}

Issue description:
{issue_body[:1000]}

Agent's fix plan:
{plan}

Changes made (git diff):
```diff
{diff[:3000]}
```

Validation result: {validation_summary}

Write a pull request title and body following open-source conventions.

Rules:
- Title: concise, imperative mood, under 72 chars, no period at end
- Body: explain WHY the change was needed, WHAT was changed, HOW it was tested
- Reference the issue with "Fixes #{issue_number}" or "Closes #{issue_number}"
- Be honest — if validation passed say so, if skipped say so
- Don't use buzzwords like "leverage", "utilize", "robust"
- Keep it professional but human

Respond in this exact format:
TITLE: <title here>
BRANCH: <branch-name-kebab-case>
BODY:
<full PR body here>
"""

    config = types.GenerateContentConfig(temperature=0.3)

    if router is not None:
        # Use the router for automatic model fallback
        response = router.generate(contents=prompt, config=config)
    else:
        # Bare client fallback (no rate-limit protection)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=config,
        )

    text = response.text.strip()

    title = ""
    branch = ""
    body_lines = []
    body_started = False

    for line in text.splitlines():
        if line.startswith("TITLE:"):
            title = line.replace("TITLE:", "").strip()
        elif line.startswith("BRANCH:"):
            branch = line.replace("BRANCH:", "").strip()
        elif line.startswith("BODY:"):
            body_started = True
        elif body_started:
            body_lines.append(line)

    body = "\n".join(body_lines).strip()

    if not title:
        title = f"Fix #{issue_number}: {issue_title[:50]}"
    if not branch:
        branch = f"fix/issue-{issue_number}"
    if not body:
        body = text

    return {
        "title": title,
        "branch_name": branch,
        "body": body,
        "full_text": f"# {title}\n\n{body}",
    }


def save_pr_summary(output_dir: str, issue_number: int, pr_data: dict, diff: str) -> str:
    """Save PR summary and diff to the output directory."""
    os.makedirs(output_dir, exist_ok=True)

    summary_path = os.path.join(output_dir, "pr_summary.md")
    with open(summary_path, "w") as f:
        f.write(f"# Pull Request Summary\n\n")
        f.write(f"**Title:** {pr_data['title']}\n\n")
        f.write(f"**Branch:** `{pr_data['branch_name']}`\n\n")
        f.write("---\n\n")
        f.write(pr_data["body"])

    if diff:
        diff_path = os.path.join(output_dir, "patch.diff")
        with open(diff_path, "w") as f:
            f.write(diff)

    return summary_path
