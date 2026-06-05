"""
tools/validation_tools.py

Validates code changes after the agent applies them.
Runs: go build → go vet → go test (targeted or full)
Gracefully handles missing Go installation with clear guidance.
"""

import subprocess
import os
import shutil
from typing import Optional
from rich.console import Console

console = Console()

# Module-level Go command — patched at runtime if Go is found outside PATH
_GO_CMD = "go"


def _patch_go_path(cmd: str):
    """Update the module-level Go command once a working binary is found."""
    global _GO_CMD
    _GO_CMD = cmd


def _run_command(cmd: list, cwd: str, timeout: int = 180) -> dict:
    """Run a shell command and capture output."""
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "returncode": result.returncode,
            "stdout": result.stdout[-4000:] if result.stdout else "",
            "stderr": result.stderr[-4000:] if result.stderr else "",
            "success": result.returncode == 0,
            "command": " ".join(cmd),
        }
    except subprocess.TimeoutExpired:
        return {
            "returncode": -1, "stdout": "",
            "stderr": f"Command timed out after {timeout}s",
            "success": False, "command": " ".join(cmd),
        }
    except FileNotFoundError:
        return {
            "returncode": -1, "stdout": "",
            "stderr": f"Command not found: {cmd[0]}",
            "success": False, "command": " ".join(cmd),
        }


def check_go_available(repo_path: str) -> dict:
    """Check if Go toolchain is installed and return version info.
    Falls back to common Windows install paths if 'go' is not in PATH.
    """
    go_candidates = ["go"]
    if os.name == "nt":
        go_candidates += [
            r"C:\Program Files\Go\bin\go.exe",
            r"C:\Go\bin\go.exe",
            os.path.expanduser(r"~\go\bin\go.exe"),
        ]

    for go_cmd in go_candidates:
        result = _run_command([go_cmd, "version"], cwd=repo_path, timeout=10)
        if result["success"]:
            version = result["stdout"].strip()
            console.print(f"  [dim]Go toolchain: {version}[/dim]")
            _patch_go_path(go_cmd)  # ensure all subsequent calls use this path
            return {"available": True, "version": version}

    # Go not found anywhere — give clear install guidance
    console.print("  [yellow]⚠ Go not found in PATH or common install locations[/yellow]")
    console.print("  [dim]Install Go from https://go.dev/dl/ then re-run for full validation[/dim]")
    return {
        "available": False,
        "error": "Go not installed or not in PATH",
        "install_url": "https://go.dev/dl/",
    }


def run_go_build(repo_path: str) -> dict:
    """Run `go build ./...` — checks for compilation errors."""
    console.print("  [dim]Running: go build ./...[/dim]")
    result = _run_command([_GO_CMD, "build", "./..."], cwd=repo_path)
    if result["success"]:
        console.print("  [green]  ✓ go build passed[/green]")
    else:
        console.print(f"  [red]  ✗ go build failed[/red]")
        console.print(f"  [dim]{result['stderr'][:500]}[/dim]")
    return result


def run_go_vet(repo_path: str, target: str = "./...") -> dict:
    """Run `go vet` — catches common correctness issues."""
    console.print("  [dim]Running: go vet ./...[/dim]")
    result = _run_command([_GO_CMD, "vet", target], cwd=repo_path)
    if result["success"]:
        console.print("  [green]  ✓ go vet passed[/green]")
    else:
        console.print(f"  [red]  ✗ go vet failed[/red]")
        console.print(f"  [dim]{result['stderr'][:500]}[/dim]")
    return result


def run_go_tests(repo_path: str, target: str = "./...", run_pattern: Optional[str] = None) -> dict:
    """
    Run `go test`. Uses -run pattern for targeted tests if provided.
    -count=1 disables caching so we always get fresh results.
    """
    cmd = [_GO_CMD, "test", "-v", "-count=1", target]
    if run_pattern:
        cmd.extend(["-run", run_pattern])
        console.print(f"  [dim]Running: {' '.join(cmd)}[/dim]")
    else:
        console.print(f"  [dim]Running: go test -v -count=1 {target}[/dim]")

    result = _run_command(cmd, cwd=repo_path, timeout=240)

    # Parse test results for a clean summary
    passed = result["stdout"].count("--- PASS")
    failed = result["stdout"].count("--- FAIL")

    if result["success"]:
        console.print(f"  [green]  ✓ go test passed ({passed} tests)[/green]")
    else:
        console.print(f"  [red]  ✗ go test failed ({failed} failed, {passed} passed)[/red]")
        # Show only failing test names
        for line in result["stdout"].splitlines():
            if "--- FAIL" in line or "FAIL\t" in line:
                console.print(f"  [dim red]    {line}[/dim red]")

    result["passed_count"] = passed
    result["failed_count"] = failed
    return result


def run_go_tests_for_files(repo_path: str, changed_files: list) -> dict:
    """
    Run tests targeted at the packages containing changed files.
    Falls back to ./... if can't determine packages.
    """
    if not changed_files:
        return run_go_tests(repo_path)

    # Get unique package dirs from changed files
    pkg_dirs = set()
    for f in changed_files:
        pkg_dir = os.path.dirname(f)
        pkg_dirs.add(f"./{pkg_dir}" if pkg_dir else ".")

    # If all in root package, just run root
    targets = list(pkg_dirs) if len(pkg_dirs) <= 3 else ["./..."]
    target = " ".join(targets) if len(targets) == 1 else "./..."
    return run_go_tests(repo_path, target=target)


def run_golangci_lint(repo_path: str) -> dict:
    """Run golangci-lint if available — optional extra check."""
    if not shutil.which("golangci-lint"):
        return {
            "success": True, "skipped": True,
            "message": "golangci-lint not installed (optional). See https://golangci-lint.run/usage/install/",
        }
    console.print("  [dim]Running: golangci-lint run[/dim]")
    return _run_command(["golangci-lint", "run", "--timeout=60s"], cwd=repo_path, timeout=90)


def run_full_validation(repo_path: str, changed_files: list = None) -> dict:
    """
    Full validation pipeline: go build → go vet → go test.
    Returns structured results with overall PASSED/FAILED status.
    """
    results = {}

    # ── Step 1: Build ──
    build = run_go_build(repo_path)
    results["build"] = {
        "success": build["success"],
        "command": build["command"],
        "output": build["stderr"] if not build["success"] else "OK",
    }
    if not build["success"]:
        return {
            "overall": "FAILED",
            "failed_at": "build",
            "results": results,
            "summary": f"go build failed — compilation errors:\n{build['stderr'][:1000]}",
        }

    # ── Step 2: Vet ──
    vet = run_go_vet(repo_path)
    results["vet"] = {
        "success": vet["success"],
        "command": vet["command"],
        "output": vet["stderr"] if not vet["success"] else "OK",
    }
    if not vet["success"]:
        return {
            "overall": "FAILED",
            "failed_at": "vet",
            "results": results,
            "summary": f"go vet failed:\n{vet['stderr'][:1000]}",
        }

    # ── Step 3: Tests ──
    test = run_go_tests_for_files(repo_path, changed_files or [])
    results["tests"] = {
        "success": test["success"],
        "command": test["command"],
        "passed": test.get("passed_count", 0),
        "failed": test.get("failed_count", 0),
        "output": (test["stdout"] + test["stderr"])[-2000:] if not test["success"] else f"{test.get('passed_count', 0)} tests passed",
    }

    if not test["success"]:
        failing = [l for l in test["stdout"].splitlines() if "--- FAIL" in l]
        return {
            "overall": "FAILED",
            "failed_at": "tests",
            "results": results,
            "summary": f"Tests failed ({test.get('failed_count',0)} failures):\n" + "\n".join(failing[:10]),
        }

    passed = test.get("passed_count", 0)
    return {
        "overall": "PASSED",
        "results": results,
        "summary": f"All checks passed — build ✓, vet ✓, tests ✓ ({passed} tests)",
    }
