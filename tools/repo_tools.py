"""
tools/repo_tools.py

Low-level tools for interacting with a cloned Git repository.
The agent calls these to explore and understand the codebase.
"""

import os
import subprocess
import fnmatch
from pathlib import Path
from typing import Optional
import git


def clone_repo(repo_url: str, workspace_dir: str) -> dict:
    """
    Clone a GitHub repository into the workspace directory.
    Returns the local path and status.
    """
    repo_name = repo_url.rstrip("/").split("/")[-1]
    local_path = os.path.join(workspace_dir, repo_name)

    if os.path.exists(local_path):
        # Already cloned — just pull latest
        try:
            repo = git.Repo(local_path)
            repo.remotes.origin.pull()
            return {"status": "updated", "path": local_path, "repo_name": repo_name}
        except Exception as e:
            return {"status": "error", "error": str(e), "path": local_path}

    os.makedirs(workspace_dir, exist_ok=True)
    try:
        git.Repo.clone_from(repo_url, local_path, depth=1)
        return {"status": "cloned", "path": local_path, "repo_name": repo_name}
    except Exception as e:
        return {"status": "error", "error": str(e), "path": local_path}


def list_files(repo_path: str, extension: str = ".go", ignore_patterns: list = None) -> dict:
    """
    List all files in the repo with a given extension.
    Respects ignore patterns from project_rules.yaml.
    """
    ignore_patterns = ignore_patterns or ["vendor/", "*.pb.go", "testdata/"]
    files = []

    for root, dirs, filenames in os.walk(repo_path):
        # Skip hidden directories
        dirs[:] = [d for d in dirs if not d.startswith(".")]

        rel_root = os.path.relpath(root, repo_path)

        # Check ignore patterns on directory
        skip = False
        for pat in ignore_patterns:
            if pat.endswith("/"):
                dir_pat = pat.rstrip("/")
                if dir_pat in rel_root.split(os.sep):
                    skip = True
                    break
        if skip:
            continue

        for fname in filenames:
            if fname.endswith(extension):
                rel_path = os.path.join(rel_root, fname)
                # Check file-level ignore patterns
                ignored = any(fnmatch.fnmatch(fname, pat) for pat in ignore_patterns if not pat.endswith("/"))
                if not ignored:
                    files.append(rel_path.lstrip("./"))

    return {"files": sorted(files), "count": len(files)}


def read_file(repo_path: str, file_path: str, max_lines: int = 300) -> dict:
    """
    Read a file from the repo. Truncates very large files to keep context manageable.
    Returns content and metadata.
    """
    full_path = os.path.join(repo_path, file_path)

    if not os.path.exists(full_path):
        return {"error": f"File not found: {file_path}"}

    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()

        total_lines = len(lines)
        truncated = total_lines > max_lines

        content = "".join(lines[:max_lines])
        if truncated:
            content += f"\n\n... [truncated: {total_lines - max_lines} more lines] ..."

        return {
            "file_path": file_path,
            "content": content,
            "total_lines": total_lines,
            "truncated": truncated,
        }
    except Exception as e:
        return {"error": str(e), "file_path": file_path}


def search_code(repo_path: str, query: str, extension: str = ".go",
                ignore_patterns: list = None, max_results: int = 20) -> dict:
    """
    Search for a string or identifier across all Go files.
    Returns file paths and matching line snippets.
    """
    ignore_patterns = ignore_patterns or ["vendor/", "*.pb.go"]
    results = []

    file_list = list_files(repo_path, extension, ignore_patterns)["files"]

    for file_path in file_list:
        full_path = os.path.join(repo_path, file_path)
        try:
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()

            matches = []
            for i, line in enumerate(lines, 1):
                if query.lower() in line.lower():
                    # Return a small context window around the match
                    start = max(0, i - 2)
                    end = min(len(lines), i + 2)
                    context = "".join(lines[start:end])
                    matches.append({"line": i, "context": context.strip()})

            if matches:
                results.append({"file": file_path, "matches": matches[:5]})  # cap per-file matches

        except Exception:
            continue

        if len(results) >= max_results:
            break

    return {"query": query, "results": results, "total_files_matched": len(results)}


def get_repo_structure(repo_path: str, max_depth: int = 3) -> dict:
    """
    Return a tree-like structure of the repo for high-level orientation.
    Skips vendor/, .git/, hidden dirs.
    """
    tree_lines = []

    def walk(path, prefix="", depth=0):
        if depth > max_depth:
            return
        try:
            entries = sorted(os.listdir(path))
        except PermissionError:
            return

        entries = [e for e in entries if not e.startswith(".") and e != "vendor"]

        for i, entry in enumerate(entries):
            is_last = (i == len(entries) - 1)
            connector = "└── " if is_last else "├── "
            full = os.path.join(path, entry)
            tree_lines.append(f"{prefix}{connector}{entry}")
            if os.path.isdir(full):
                extension = "    " if is_last else "│   "
                walk(full, prefix + extension, depth + 1)

    walk(repo_path)
    return {"structure": "\n".join(tree_lines)}


def create_branch(repo_path: str, branch_name: str) -> dict:
    """Create a new git branch for the fix."""
    try:
        repo = git.Repo(repo_path)
        new_branch = repo.create_head(branch_name)
        new_branch.checkout()
        return {"status": "created", "branch": branch_name}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def get_diff(repo_path: str) -> dict:
    """Get the current git diff of all changes made by the agent."""
    try:
        repo = git.Repo(repo_path)
        diff = repo.git.diff()
        staged = repo.git.diff("--staged")
        untracked = [item.a_path for item in repo.index.diff(None)]
        return {
            "diff": diff or staged,
            "has_changes": bool(diff or staged),
            "changed_files": [item.a_path for item in repo.index.diff(None)] +
                             [item.a_path for item in repo.head.commit.diff()]
        }
    except Exception as e:
        # Fallback: use subprocess
        try:
            result = subprocess.run(
                ["git", "diff"], cwd=repo_path, capture_output=True, text=True
            )
            return {"diff": result.stdout, "has_changes": bool(result.stdout)}
        except Exception as e2:
            return {"error": str(e2)}
