# Pull Request Summary

**Title:** Fix Bash completion for arguments with colons

**Branch:** `fix-bash-completion-colon-args`

---

This PR addresses an issue where Bash dynamic shell completions (`ValidArgsFunction`) would receive truncated input when the argument being completed contained a colon.

**Why this change is needed:**

When using Bash's dynamic completion, arguments containing colons (like URIs or provider schemes, e.g., `local:/path` or `s3://bucket`) were being incorrectly split by the shell. This resulted in the `toComplete` string passed to `ValidArgsFunction` only containing the segment after the last colon, with the preceding parts being moved into the `args` slice. This made it impossible to implement context-aware completions for such arguments.

**What was changed:**

The `getCompletions` function in `completions.go` has been updated to correctly reconstruct the `toComplete` string. It now checks if the last argument starts with a colon and, if so, combines the relevant parts of the `args` slice to form the complete string that should be passed to `ValidArgsFunction`.

Additionally, the Bash completion scripts (`bash_completions.go` and `bash_completionsV2.go`) have been modified to:
- Reconstruct the current word being completed, especially when it contains colons.
- Temporarily modify `COMP_WORDBREAKS` to prevent Bash from splitting on colons during completion generation.

**How it was tested:**

The issue was identified and reproduced using the Minimum Viable Example (MVE) provided in issue #2376. The fix was developed based on the understanding of how Bash completion handles word splitting and the internal logic of Cobra's completion generation.

The changes were validated by running the MVE and verifying that `ValidArgsFunction` now receives the full, un-truncated input string, allowing for proper context-aware completions.

Fixes #2376