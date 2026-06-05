"""
agent/orchestrator.py

The main agentic loop. Uses Gemini's function calling to orchestrate
a sequence of tool calls that:
  1. Explores the repository
  2. Understands the issue
  3. Plans a fix
  4. Applies the fix
  5. Validates the result
  6. Generates PR content

Architecture: structured pipeline with tool-calling at each stage.
Not a free-form ReAct loop — each phase has a clear purpose and exit condition.

Resumability:
  - After every turn the full conversation history is checkpointed to disk.
  - On restart, the checkpoint is loaded and the loop picks up from the last
    completed turn — even if the previous run used a different model.
  - Model switching is seamless because the entire history is always replayed
    to whichever model is available next.
"""

import json
import os
import re
import time
import yaml
from google import genai
from google.genai import types
from google.genai import errors as genai_errors

from tools.repo_tools import (
    clone_repo, list_files, read_file, search_code,
    get_repo_structure, create_branch, get_diff
)
from tools.code_tools import patch_file, create_new_file, append_to_file, read_file_section
from tools.validation_tools import run_full_validation, check_go_available
from context.repo_map import build_repo_map, get_relevant_files
from context.convention_extractor import get_project_conventions, get_test_examples
from agent.pr_writer import generate_pr_summary, save_pr_summary
from agent.llm_router import LLMRouter
from rich.console import Console
from rich.panel import Panel

console = Console()

# ─────────────────────────────────────────────
# Tool schemas for Gemini function calling
# ─────────────────────────────────────────────

TOOL_DEFINITIONS = [
    types.FunctionDeclaration(
        name="read_file",
        description="Read the content of a file from the repository. Use this to understand existing code before making changes.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_path": types.Schema(type=types.Type.STRING, description="Relative path to file from repo root"),
                "max_lines": types.Schema(type=types.Type.INTEGER, description="Max lines to read (default 300)"),
            },
            required=["file_path"],
        ),
    ),
    types.FunctionDeclaration(
        name="search_code",
        description="Search for a string, function name, or identifier across all Go files.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(type=types.Type.STRING, description="Search term or identifier to find"),
            },
            required=["query"],
        ),
    ),
    types.FunctionDeclaration(
        name="list_files",
        description="List all Go files in the repository. Useful for orientation.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "extension": types.Schema(type=types.Type.STRING, description="File extension (default .go)"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="read_file_section",
        description="Read a specific line range from a file. end_line is optional and defaults to start_line + 100.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_path": types.Schema(type=types.Type.STRING),
                "start_line": types.Schema(type=types.Type.INTEGER),
                "end_line": types.Schema(type=types.Type.INTEGER, description="Optional. Defaults to start_line + 100."),
            },
            required=["file_path", "start_line"],
        ),
    ),
    types.FunctionDeclaration(
        name="patch_file",
        description="Replace an exact code snippet in a file with new code. You MUST provide the exact original text as it appears in the file.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_path": types.Schema(type=types.Type.STRING, description="Relative path to the file"),
                "original_snippet": types.Schema(type=types.Type.STRING, description="The EXACT text to replace"),
                "new_snippet": types.Schema(type=types.Type.STRING, description="The new code to insert"),
            },
            required=["file_path", "original_snippet", "new_snippet"],
        ),
    ),
    types.FunctionDeclaration(
        name="create_new_file",
        description="Create a brand new file in the repository.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_path": types.Schema(type=types.Type.STRING),
                "content": types.Schema(type=types.Type.STRING, description="Full file content"),
            },
            required=["file_path", "content"],
        ),
    ),
    types.FunctionDeclaration(
        name="append_to_file",
        description="Append new code to the end of an existing file.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_path": types.Schema(type=types.Type.STRING),
                "content": types.Schema(type=types.Type.STRING),
            },
            required=["file_path", "content"],
        ),
    ),
    types.FunctionDeclaration(
        name="finish",
        description="Call this when you are done making changes. Triggers validation and PR generation.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "summary": types.Schema(type=types.Type.STRING, description="Brief summary of what you changed and why"),
                "changed_files": types.Schema(
                    type=types.Type.ARRAY,
                    items=types.Schema(type=types.Type.STRING),
                    description="List of files you modified",
                ),
            },
            required=["summary", "changed_files"],
        ),
    ),
]


# ─────────────────────────────────────────────
# Tool dispatcher
# ─────────────────────────────────────────────

def dispatch_tool(tool_name: str, tool_args: dict, repo_path: str, repo_config: dict) -> str:
    """Route a tool call to the correct implementation. Returns result as JSON string."""
    ignore = repo_config.get("ignore_patterns", ["vendor/"])

    if tool_name == "read_file":
        result = read_file(repo_path, tool_args["file_path"], tool_args.get("max_lines", 300))
    elif tool_name == "search_code":
        result = search_code(repo_path, tool_args["query"], ignore_patterns=ignore)
    elif tool_name == "list_files":
        result = list_files(repo_path, tool_args.get("extension", ".go"), ignore_patterns=ignore)
    elif tool_name == "read_file_section":
        result = read_file_section(repo_path, tool_args["file_path"],
                                   tool_args["start_line"], tool_args.get("end_line", tool_args["start_line"] + 100))
    elif tool_name == "patch_file":
        result = patch_file(repo_path, tool_args["file_path"],
                            tool_args["original_snippet"], tool_args["new_snippet"])
    elif tool_name == "create_new_file":
        result = create_new_file(repo_path, tool_args["file_path"], tool_args["content"])
    elif tool_name == "append_to_file":
        result = append_to_file(repo_path, tool_args["file_path"], tool_args["content"])
    elif tool_name == "finish":
        result = {"status": "finish_called", **tool_args}
    else:
        result = {"error": f"Unknown tool: {tool_name}"}

    return json.dumps(result, indent=2)


# ─────────────────────────────────────────────
# Main agent run
# ─────────────────────────────────────────────

def run_agent(
    issue_number: int,
    issue_title: str,
    issue_body: str,
    repo_name: str,
    repo_url: str,
    workspace_dir: str,
    output_dir: str,
    gemini_api_key: str,
    max_turns: int = 20,
) -> dict:
    console.print(Panel(
        f"[bold cyan]AI Contributor Agent[/bold cyan]\n"
        f"Repo: {repo_name} | Issue #{issue_number}: {issue_title}"
    ))

    # ── Setup Gemini client + LLM router ──
    client = genai.Client(api_key=gemini_api_key)
    router = LLMRouter(client)
    gemini_tools = [types.Tool(function_declarations=TOOL_DEFINITIONS)]

    # Checkpoint path — one file per issue
    issue_output_dir = os.path.join(output_dir, f"issue_{issue_number}")
    checkpoint_path = os.path.join(issue_output_dir, "checkpoint.json")

    # Load project config
    config_path = os.path.join(os.path.dirname(__file__), "..", "config", "project_rules.yaml")
    with open(config_path) as f:
        all_configs = yaml.safe_load(f)
    repo_config = all_configs["repositories"].get(repo_name, {})

    # ── Step 1: Clone repo ──
    console.print("\n[yellow]Step 1:[/yellow] Cloning repository...")
    clone_result = clone_repo(repo_url, workspace_dir)
    if clone_result["status"] == "error":
        return {"error": f"Clone failed: {clone_result['error']}"}
    repo_path = clone_result["path"]
    console.print(f"  ✓ Repo at: {repo_path}")

    # ── Step 2: Build context ──
    console.print("\n[yellow]Step 2:[/yellow] Building repository context...")
    repo_map = build_repo_map(repo_path, ignore_patterns=repo_config.get("ignore_patterns"))
    conventions = get_project_conventions(repo_path, repo_config)
    test_examples = get_test_examples(repo_path)

    keywords = _extract_keywords(issue_title + " " + issue_body)
    relevant_files = get_relevant_files(
        repo_path, keywords,
        ignore_patterns=repo_config.get("ignore_patterns"), top_n=8
    )
    console.print(f"  ✓ Relevant files identified: {relevant_files}")

    # ── Step 3: Build system prompt ──
    system_prompt = _build_system_prompt(
        repo_name=repo_name,
        repo_config=repo_config,
        repo_map=repo_map,
        conventions=conventions,
        test_examples=test_examples,
        relevant_files=relevant_files,
    )

    # ── Step 4: Try to resume from checkpoint ──
    checkpoint = router.load_checkpoint(checkpoint_path)
    if checkpoint:
        console.print(
            f"\n[green]Resuming from checkpoint[/green] — "
            f"turn {checkpoint['turn']}, {len(checkpoint['history'])} history entries\n"
            f"  [dim]Any available model will continue from where the previous one left off.[/dim]"
        )
        history     = checkpoint["history"]
        turn        = checkpoint["turn"]
        finish_args = checkpoint["meta"].get("finish_args")
        if finish_args:
            console.print("  [green]finish() already called in checkpoint — skipping agentic loop.[/green]")
    else:
        history = []
        turn = 0
        finish_args = None
        user_message = f"""Please fix this GitHub issue from {repo_name}:

Issue #{issue_number}: {issue_title}

{issue_body}

Steps to follow:
1. Read the relevant files identified in the context
2. Understand the root cause of the issue
3. Plan and apply a minimal, focused fix
4. Make sure your changes follow the project's conventions
5. Call `finish` when done with a summary of your changes
"""
        history.append(types.Content(
            role="user",
            parts=[types.Part(text=user_message)]
        ))

    # ── Step 5: Agentic loop ──
    if not finish_args:
        console.print("\n[yellow]Step 3:[/yellow] Running agent loop...")
        current_message = None
        patch_failures: dict = {}  # file_path -> consecutive patch failure count

        while turn < max_turns:
            turn += 1
            console.print(f"\n  [dim]Turn {turn}/{max_turns}[/dim]")

            if current_message and current_message != "__tool_results_already_added__":
                history.append(types.Content(
                    role="user",
                    parts=[types.Part(text=current_message)]
                ))

            # ── Call LLM (full history replayed — any model can resume) ──
            response = router.generate(
                contents=history,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    tools=gemini_tools,
                    temperature=0.2,
                ),
            )

            # ── Guard: content can be None on safety/recitation/max-token stops ──
            candidate = response.candidates[0] if response.candidates else None
            if (
                candidate is None
                or candidate.content is None
                or not getattr(candidate.content, "parts", None)
            ):
                finish_reason = getattr(candidate, "finish_reason", "NO_CANDIDATE") if candidate else "NO_CANDIDATE"
                console.print(
                    f"  [yellow]⚠ Empty response (finish_reason={finish_reason}) "
                    f"— nudging agent to continue...[/yellow]"
                )
                current_message = (
                    "Your last response was empty or could not be processed. "
                    "Please continue where you left off. "
                    "If you have finished making changes, call the `finish` tool."
                )
                router.save_checkpoint(
                    path=checkpoint_path,
                    history=history,
                    turn=turn,
                    meta={"finish_args": finish_args},
                )
                continue

            # ── Process response parts ──
            assistant_parts = []
            tool_results = []
            has_tool_call = False

            for part in candidate.content.parts:
                assistant_parts.append(part)

                if part.text:
                    console.print(f"  [dim italic]{part.text[:200]}[/dim italic]")

                if part.function_call:
                    has_tool_call = True
                    fc = part.function_call
                    tool_name = fc.name
                    tool_args = dict(fc.args) if fc.args else {}

                    console.print(f"  [green]→ Tool:[/green] [bold]{tool_name}[/bold]({_format_args(tool_args)})")

                    if tool_name == "finish":
                        finish_args = tool_args
                        tool_result_str = json.dumps({"status": "acknowledged"})
                    else:
                        tool_result_str = dispatch_tool(tool_name, tool_args, repo_path, repo_config)

                    # ── patch_file failure tracking: force re-read after 2 consecutive failures ──
                    if tool_name == "patch_file":
                        fp = tool_args.get("file_path", "")
                        result_dict = json.loads(tool_result_str)
                        if result_dict.get("status") == "error":
                            patch_failures[fp] = patch_failures.get(fp, 0) + 1
                            if patch_failures[fp] >= 2:
                                result_dict["directive"] = (
                                    f"You have failed to patch '{fp}' {patch_failures[fp]} times. "
                                    f"You MUST call read_file(file_path='{fp}') NOW to get the current "
                                    f"exact text, then copy-paste the snippet verbatim into patch_file."
                                )
                                tool_result_str = json.dumps(result_dict, indent=2)
                        else:
                            patch_failures[fp] = 0  # reset on success

                    console.print(f"    [dim]Result: {tool_result_str[:300]}[/dim]")

                    tool_results.append(types.Part(
                        function_response=types.FunctionResponse(
                            name=tool_name,
                            response={"result": tool_result_str},
                        )
                    ))

            # Add assistant turn to history
            history.append(types.Content(
                role="model",
                parts=assistant_parts,
            ))

            if has_tool_call and tool_results:
                history.append(types.Content(
                    role="user",
                    parts=tool_results,
                ))
                current_message = "__tool_results_already_added__"
            else:
                current_message = "Please continue. If you have finished making changes, call the `finish` tool."

            # ── Save checkpoint after every turn ──
            router.save_checkpoint(
                path=checkpoint_path,
                history=history,
                turn=turn,
                meta={"finish_args": finish_args},
            )

            if finish_args:
                console.print("\n  [green]✓ Agent called finish()[/green]")
                break

    # Clean up sentinel messages
    history = [
        c for c in history
        if not (c.role == "user" and
                len(c.parts) == 1 and
                getattr(c.parts[0], "text", None) == "__tool_results_already_added__")
    ]

    console.print(f"\n[dim]Model usage summary:\n{router.status()}[/dim]")

    # ── Step 6: Validate ──
    console.print("\n[yellow]Step 4:[/yellow] Running validation...")
    go_check = check_go_available(repo_path)

    if go_check["available"]:
        changed_files = finish_args.get("changed_files", []) if finish_args else []
        validation = run_full_validation(repo_path, changed_files)
        console.print(f"  {'✓' if validation['overall'] == 'PASSED' else '✗'} Validation: {validation['overall']}")
        console.print(f"  {validation['summary']}")
    else:
        validation = {
            "overall": "SKIPPED",
            "summary": "Go not installed in this environment — validation skipped. Run `go test ./...` manually.",
        }
        console.print("  [yellow]⚠ Go not available — validation skipped[/yellow]")

    # ── Step 7: Get diff ──
    diff_result = get_diff(repo_path)
    diff = diff_result.get("diff", "")

    # ── Step 8: Generate PR ──
    console.print("\n[yellow]Step 5:[/yellow] Generating PR summary...")
    plan_summary = finish_args.get("summary", "Fix applied by AI agent") if finish_args else "Fix applied"

    pr_data = generate_pr_summary(
        issue_title=issue_title,
        issue_body=issue_body,
        issue_number=issue_number,
        repo_name=repo_name,
        plan=plan_summary,
        diff=diff,
        validation_summary=validation["summary"],
        client=client,
        router=router,
    )

    # ── Step 9: Save outputs ──
    save_pr_summary(issue_output_dir, issue_number, pr_data, diff)

    if os.path.exists(checkpoint_path):
        os.remove(checkpoint_path)
        console.print(f"  [dim]Checkpoint removed (run complete).[/dim]")

    console.print(f"\n[bold green]✓ Done![/bold green]")
    console.print(f"  PR Title: {pr_data['title']}")
    console.print(f"  Branch:   {pr_data['branch_name']}")
    console.print(f"  Outputs:  {issue_output_dir}/")

    return {
        "status": "success",
        "issue_number": issue_number,
        "pr_title": pr_data["title"],
        "pr_branch": pr_data["branch_name"],
        "pr_body": pr_data["body"],
        "validation": validation,
        "diff": diff,
        "output_dir": issue_output_dir,
    }


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def _build_system_prompt(repo_name, repo_config, repo_map, conventions, test_examples, relevant_files):
    return f"""You are an expert Go developer contributing to the open-source project `{repo_name}`.

Your job is to fix a GitHub issue by:
1. Reading and understanding the relevant source files
2. Identifying the root cause
3. Writing a minimal, correct fix that follows the project's conventions
4. Optionally adding or updating tests

## Project conventions
{conventions}

## Potentially relevant files (pre-identified by keyword search)
{chr(10).join(f'- {f}' for f in relevant_files)}

## Repository map (exported symbols)
{repo_map[:4000]}

{test_examples[:1000] if test_examples else ''}

## Rules
- Read files BEFORE modifying them
- Use `patch_file` with EXACT original text — copy it verbatim from `read_file` or `read_file_section` output, do NOT paraphrase or retype
- If `patch_file` fails, call `read_file` on that file again to refresh the exact current text, then retry
- To add a NEW test function, use `append_to_file` on the _test.go file — never use `patch_file` with a bare newline to add tests
- Make minimal changes — don't refactor unrelated code
- Follow the project's error handling and naming conventions
- After fixing the source, add at least one test that reproduces the issue and passes with your fix
- When done, call `finish` with a summary of what you changed
- Do NOT hallucinate function signatures — always read the file first
"""


def _extract_keywords(text: str) -> list:
    import re
    words = re.findall(r'[A-Z][a-z]+(?:[A-Z][a-z]+)*|[a-z]{4,}', text)
    stopwords = {"this", "that", "with", "from", "have", "when", "then", "should", "would",
                 "could", "issue", "please", "make", "also", "some", "more", "into"}
    return list(set(w.lower() for w in words if w.lower() not in stopwords))[:15]


def _format_args(args: dict) -> str:
    parts = []
    for k, v in args.items():
        v_str = str(v)
        if len(v_str) > 60:
            v_str = v_str[:57] + "..."
        parts.append(f"{k}={repr(v_str)}")
    return ", ".join(parts)
