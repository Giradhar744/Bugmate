# Pull Request Summary

**Title:** Fix required flags with PersistentPreRun

**Branch:** `fix-required-flags-persistentprerun`

---

This PR addresses an issue where required flags were not being validated when a `PersistentPreRun` function was present.

**Why this change is needed:**

Previously, the `ValidateRequiredFlags` and `ValidateFlagGroups` calls were placed after the `PersistentPreRun` function in the `execute` method of the `Command` struct. This meant that if a `PersistentPreRun` function was defined, these validation checks would be skipped, leading to required flags not being enforced.

**What was changed:**

The `ValidateRequiredFlags` and `ValidateFlagGroups` calls have been moved to be executed *before* the `PersistentPreRun` function. This ensures that all required flags and flag groups are validated before any command-specific pre-run logic is executed.

Additionally, the bash completion scripts (`bash_completions.go` and `bash_completionsV2.go`) have been updated to correctly handle the current word being completed, which is crucial for accurate completion suggestions, especially when dealing with flags.

**How it was tested:**

The changes were validated by running `go test ./...` in the project's environment.

Fixes #1897