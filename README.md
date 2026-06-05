# AI Contributor Agent for Open-Source Go Projects

An agentic AI system that automatically solves GitHub issues from open-source Go repositories.

Given an issue number, the agent:
1. Clones the target repository
2. Builds a structural map of the codebase
3. Identifies the most relevant files using keyword scoring
4. Runs a Gemini-powered tool-calling loop to read, understand, and patch the code
5. Validates changes with `go build`, `go vet`, and `go test`
6. Generates a pull request title, branch name, and body

---

## Supported Repositories

| Repository | Description |
|---|---|
| `spf13/cobra` | CLI framework for Go |
| `gin-gonic/gin` | HTTP web framework |
| `go-playground/validator` | Struct & field validation |
| `golangci/golangci-lint` | Go linter aggregator |

---

## Architecture

```
main.py                      ← CLI entry point
github_fetcher.py            ← Fetches issue data from GitHub API

agent/
  orchestrator.py            ← Main agentic loop (Gemini + tools)
  pr_writer.py               ← Generates PR title/body/branch

context/
  repo_map.py                ← Builds exported-symbol map of the repo
  convention_extractor.py    ← Extracts project coding conventions

tools/
  repo_tools.py              ← clone, list_files, read_file, search_code, get_diff
  code_tools.py              ← patch_file, create_new_file, append_to_file
  validation_tools.py        ← go build, go vet, go test

config/
  project_rules.yaml         ← Per-repo conventions, key files, ignore patterns

sample_output/               ← Agent outputs saved here (pr_summary.md, patch.diff)
```

### How the agent loop works

The orchestrator uses **Gemini 2.0 Flash** with structured function calling. It is a **pipeline agent**, not a free-form ReAct loop — each phase has a clear purpose:

- **Context phase**: Build repo map + extract conventions + find top-N relevant files by keyword score
- **Tool-calling phase**: Gemini reads files, searches code, patches files. Up to 20 turns.
- **Finish phase**: Agent calls `finish()` with a change summary → triggers validation
- **PR phase**: Gemini writes a human-quality PR description from the diff + validation result

The agent uses **exact-snippet patching** (not line-number based), which is safer across multi-turn edits.

---

## Setup

### Prerequisites

- Python 3.10+
- Go installed (for validation — `go build`, `go vet`, `go test`)
- Git installed

### 1. Clone this repo

```bash
git clone <your-repo-url>
cd ai-contributor-agent
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure API keys

```bash
cp .env.example .env
```

Edit `.env`:

```env
GEMINI_API_KEY=your_gemini_api_key_here   # Required
GITHUB_TOKEN=your_github_token_here        # Recommended (avoids rate limits)
```

- **Gemini API key**: Get one free at https://aistudio.google.com/app/apikey
- **GitHub token**: Create at https://github.com/settings/tokens (needs `public_repo` read scope)

---

## Usage

### List open issues for a repo

```bash
python main.py --repo spf13/cobra --list-issues
```

### Run the agent on a specific issue

```bash
python main.py --repo spf13/cobra --issue 1234
```

### Other options

```bash
python main.py --repo gin-gonic/gin --issue 567 --max-turns 15
python main.py --repo spf13/cobra --issue 1234 --output ./my_outputs
```

```
Options:
  --repo          Target repository (required)
  --issue         Issue number to solve
  --list-issues   Browse open issues and exit
  --max-turns     Max agent turns (default: 20)
  --workspace     Where to clone repos (default: system temp dir)
  --output        Where to save outputs (default: ./sample_output)
  --gemini-key    Override GEMINI_API_KEY env var
  --github-token  Override GITHUB_TOKEN env var
```

---

## Output

For each issue solved, the agent saves to `sample_output/issue_<number>/`:

| File | Contents |
|---|---|
| `pr_summary.md` | PR title, branch name, and full PR body |
| `patch.diff` | Git diff of all changes made |
| `result.json` | Validation results, PR metadata, status |

---

## Sample Output

See `sample_output/` for an example run against `spf13/cobra`.

---

## Design Decisions

**Why Gemini 2.0 Flash?**
Fast, capable at code understanding, and has native function calling. The structured tool API is essential for a reliable agent loop.

**Why exact-snippet patching instead of line numbers?**
Line numbers shift as edits accumulate across turns. Exact string matching is safer for multi-turn edits, and the agent is prompted to always read before patching.

**Why a pipeline instead of ReAct?**
A structured pipeline (explore → understand → fix → validate → PR) is more predictable and easier to debug than an open-ended loop. Each phase has a clear exit condition.

**Why keyword-based file relevance scoring?**
Embedding-based search is overkill for focused issues. Keyword frequency scoring (with filename-match bonus) reliably surfaces the right files and is fast with no vector DB dependency.

---

## Limitations

- Only supports Go repositories (validation uses `go` toolchain)
- Validation is skipped if Go is not installed in the environment
- Very large architectural changes or security-sensitive issues are out of scope by design
