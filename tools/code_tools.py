"""
tools/code_tools.py

Tools for applying code changes to files in the repository.
The agent calls these to implement fixes.
"""

import os
import difflib
from pathlib import Path


def patch_file(repo_path: str, file_path: str, original_snippet: str, new_snippet: str) -> dict:
    """
    Replace a specific snippet in a file with new code.
    Uses exact string matching — the agent must provide the exact original text.

    This is safer than line-number based patching because line numbers shift
    as other edits are made.
    """
    full_path = os.path.join(repo_path, file_path)

    if not os.path.exists(full_path):
        return {"status": "error", "error": f"File not found: {file_path}"}

    try:
        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        if original_snippet not in content:
            # Try with normalized whitespace as a hint
            hint = _find_closest_match(content, original_snippet)
            return {
                "status": "error",
                "error": "Original snippet not found exactly in file. Check whitespace and indentation.",
                "hint": hint,
            }

        if content.count(original_snippet) > 1:
            return {
                "status": "error",
                "error": f"Original snippet found {content.count(original_snippet)} times — be more specific.",
            }

        new_content = content.replace(original_snippet, new_snippet, 1)

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(new_content)

        # Generate a small diff for logging
        diff = list(difflib.unified_diff(
            content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            n=3
        ))

        return {
            "status": "success",
            "file_path": file_path,
            "diff_preview": "".join(diff[:40]),  # first 40 lines of diff
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


def create_new_file(repo_path: str, file_path: str, content: str) -> dict:
    """
    Create a new file in the repository (e.g. a new test file or helper).
    Will not overwrite existing files — use patch_file for that.
    """
    full_path = os.path.join(repo_path, file_path)

    if os.path.exists(full_path):
        return {"status": "error", "error": f"File already exists: {file_path}. Use patch_file to modify it."}

    try:
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
        return {"status": "success", "file_path": file_path, "lines_written": len(content.splitlines())}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def append_to_file(repo_path: str, file_path: str, content: str) -> dict:
    """
    Append content to the end of an existing file.
    Useful for adding new test cases or functions without disturbing existing code.
    """
    full_path = os.path.join(repo_path, file_path)

    if not os.path.exists(full_path):
        return {"status": "error", "error": f"File not found: {file_path}"}

    try:
        with open(full_path, "a", encoding="utf-8") as f:
            f.write("\n" + content)
        return {"status": "success", "file_path": file_path}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def read_file_section(repo_path: str, file_path: str, start_line: int, end_line: int) -> dict:
    """
    Read a specific line range from a file.
    Useful for re-reading context around a planned change.
    """
    full_path = os.path.join(repo_path, file_path)

    if not os.path.exists(full_path):
        return {"error": f"File not found: {file_path}"}

    try:
        with open(full_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        selected = lines[start_line - 1: end_line]
        numbered = "".join(f"{start_line + i}: {line}" for i, line in enumerate(selected))
        return {
            "file_path": file_path,
            "start_line": start_line,
            "end_line": end_line,
            "content": numbered,
        }
    except Exception as e:
        return {"error": str(e)}


def _find_closest_match(content: str, snippet: str) -> str:
    """Helper: find the closest matching block in the file for debugging."""
    snippet_lines = snippet.strip().splitlines()
    if not snippet_lines:
        return ""

    first_line = snippet_lines[0].strip()
    for i, line in enumerate(content.splitlines()):
        if first_line in line:
            return f"Possible match near line {i+1}: {line.strip()}"
    return "No close match found."
