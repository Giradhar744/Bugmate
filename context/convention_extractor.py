"""
context/convention_extractor.py

Extracts project conventions and patterns from:
1. CONTRIBUTING.md / DEVELOPMENT.md
2. Existing code patterns (error handling style, naming, etc.)
3. project_rules.yaml config

Gives the agent context on how to write code that fits the project.
"""

import os
import re
from tools.repo_tools import read_file


def get_project_conventions(repo_path: str, repo_config: dict) -> str:
    """
    Assemble a conventions summary for the agent.
    Combines YAML rules + any CONTRIBUTING.md found in the repo.
    """
    sections = []

    # 1. Conventions from project_rules.yaml
    if repo_config.get("conventions"):
        sections.append("## Project Conventions (from config)")
        for rule in repo_config["conventions"]:
            sections.append(f"- {rule}")

    # 2. Read CONTRIBUTING.md if present
    contributing = _read_contributing(repo_path)
    if contributing:
        sections.append("\n## CONTRIBUTING.md (excerpt)")
        sections.append(contributing)

    # 3. Detect error handling style from key files
    error_style = _detect_error_style(repo_path, repo_config.get("key_files", []))
    if error_style:
        sections.append("\n## Detected Error Handling Style")
        sections.append(error_style)

    return "\n".join(sections)


def _read_contributing(repo_path: str) -> str:
    """Read CONTRIBUTING.md or DEVELOPMENT.md, return first 100 lines."""
    candidates = [
        "CONTRIBUTING.md", "CONTRIBUTING.rst",
        "docs/contributing.md", "DEVELOPMENT.md",
    ]

    for candidate in candidates:
        full_path = os.path.join(repo_path, candidate)
        if os.path.exists(full_path):
            result = read_file(repo_path, candidate, max_lines=80)
            if "content" in result:
                return result["content"]

    return ""


def _detect_error_style(repo_path: str, key_files: list) -> str:
    """
    Sample a few key files to detect error handling and naming patterns.
    """
    patterns_found = []

    for rel_path in key_files[:3]:  # only check a few files
        full_path = os.path.join(repo_path, rel_path)
        if not os.path.exists(full_path) or os.path.isdir(full_path):
            continue

        try:
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()

            # Detect fmt.Errorf with %w (wrapping)
            if "fmt.Errorf(" in content and "%w" in content:
                patterns_found.append("- Uses `fmt.Errorf(\"...: %w\", err)` for error wrapping")

            # Detect errors.New
            if "errors.New(" in content:
                patterns_found.append("- Uses `errors.New()` for static errors")

            # Detect error variable naming (ErrXxx)
            err_vars = re.findall(r'var (Err\w+)', content)
            if err_vars:
                patterns_found.append(f"- Sentinel errors named: {', '.join(set(err_vars[:5]))}")

            # Detect t.Errorf vs t.Fatalf usage in tests
            if "t.Errorf(" in content:
                patterns_found.append("- Tests use t.Errorf for non-fatal assertions")
            if "t.Fatalf(" in content:
                patterns_found.append("- Tests use t.Fatalf for fatal assertions")

        except Exception:
            continue

    return "\n".join(patterns_found) if patterns_found else ""


def get_test_examples(repo_path: str, test_file_hint: str = None) -> str:
    """
    Find and return an example test function from the repo.
    Helps the agent understand the test style/structure.
    """
    test_files = []

    if test_file_hint:
        # Try the hinted test file first
        hint_test = test_file_hint.replace(".go", "_test.go")
        if os.path.exists(os.path.join(repo_path, hint_test)):
            test_files.append(hint_test)

    # Also find any _test.go file in root
    for fname in sorted(os.listdir(repo_path)):
        if fname.endswith("_test.go") and fname not in test_files:
            test_files.append(fname)

    if not test_files:
        return ""

    # Read first 60 lines of first test file
    result = read_file(repo_path, test_files[0], max_lines=60)
    if "content" in result:
        return f"## Example test file ({test_files[0]}):\n{result['content']}"

    return ""
