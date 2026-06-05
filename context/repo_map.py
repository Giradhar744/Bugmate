"""
context/repo_map.py

Builds a lightweight "repo map" — a condensed view of the codebase
that shows function signatures, type definitions, and interfaces
without full implementation bodies.

Inspired by Aider's repo map approach: give the LLM a skeleton of the
codebase so it knows what exists before reading full files.
"""

import os
import re
from typing import Optional


# Go declaration patterns
PATTERNS = {
    "func":      re.compile(r'^func\s+(\(.*?\)\s+)?(\w+)\s*\('),
    "type":      re.compile(r'^type\s+(\w+)\s+(struct|interface)'),
    "const":     re.compile(r'^const\s+(\w+)'),
    "var":       re.compile(r'^var\s+(\w+)'),
    "interface": re.compile(r'^\s+([\w]+)\('),  # interface methods
}


def build_repo_map(repo_path: str, ignore_patterns: list = None, max_files: int = 80) -> str:
    """
    Build a compact map of the repo showing:
    - Package names
    - Exported function signatures
    - Type definitions
    - Interface methods

    Returns a string suitable for inclusion in an LLM prompt.
    """
    ignore_patterns = ignore_patterns or ["vendor/", "*.pb.go", "_test.go"]
    map_lines = []
    file_count = 0

    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "vendor"]
        rel_root = os.path.relpath(root, repo_path)

        for fname in sorted(files):
            if not fname.endswith(".go"):
                continue

            # Skip test files and ignored patterns
            if any(fname.endswith(pat.lstrip("*")) for pat in ignore_patterns if pat.startswith("*")):
                continue

            rel_path = os.path.join(rel_root, fname).lstrip("./")
            full_path = os.path.join(root, fname)

            declarations = _extract_declarations(full_path)
            if declarations:
                map_lines.append(f"\n{rel_path}:")
                map_lines.extend(f"  {d}" for d in declarations)
                file_count += 1

            if file_count >= max_files:
                map_lines.append("\n... [repo map truncated for brevity] ...")
                break

        if file_count >= max_files:
            break

    header = f"# Repository Map ({file_count} files)\n"
    return header + "\n".join(map_lines)


def _extract_declarations(file_path: str) -> list:
    """
    Extract top-level declarations from a Go file.
    Returns a list of short descriptor strings.
    """
    declarations = []

    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return []

    in_interface = False
    interface_name = ""

    for line in lines:
        stripped = line.rstrip()

        # Package line
        if stripped.startswith("package "):
            declarations.append(stripped)
            continue

        # Type definitions (struct / interface)
        m = PATTERNS["type"].match(stripped)
        if m:
            type_name = m.group(1)
            type_kind = m.group(2)
            declarations.append(f"type {type_name} {type_kind}")
            if type_kind == "interface":
                in_interface = True
                interface_name = type_name
            else:
                in_interface = False
            continue

        # Interface methods
        if in_interface and stripped == "}":
            in_interface = False
            continue
        if in_interface:
            m = PATTERNS["interface"].match(stripped)
            if m:
                declarations.append(f"  {stripped.strip()}")
            continue

        # Functions (exported only — start with uppercase)
        m = PATTERNS["func"].match(stripped)
        if m:
            func_sig = stripped.split("{")[0].strip()
            # Only show exported functions (uppercase first letter)
            func_name = m.group(2) or ""
            if func_name and func_name[0].isupper():
                declarations.append(func_sig)
            continue

    return declarations


def get_relevant_files(repo_path: str, keywords: list, ignore_patterns: list = None, top_n: int = 10) -> list:
    """
    Score all Go files by relevance to a list of keywords.
    Returns the top N most relevant file paths.

    Used to focus the agent on the right files before reading them in full.
    """
    ignore_patterns = ignore_patterns or ["vendor/", "*.pb.go"]
    scores = {}

    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "vendor"]

        for fname in files:
            if not fname.endswith(".go"):
                continue

            rel_path = os.path.relpath(os.path.join(root, fname), repo_path)

            # Check ignore patterns
            if any(pat.rstrip("/") in rel_path for pat in ignore_patterns if pat.endswith("/")):
                continue

            full_path = os.path.join(root, fname)
            score = 0

            try:
                with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read().lower()

                for kw in keywords:
                    kw_lower = kw.lower()
                    # Weight: filename match > content match
                    if kw_lower in fname.lower():
                        score += 10
                    score += content.count(kw_lower)

            except Exception:
                continue

            if score > 0:
                scores[rel_path] = score

    # Sort by score descending
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return [path for path, _ in ranked[:top_n]]
