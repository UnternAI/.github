<!-- Into `dev` (a release is `dev` → `main`). Title: a Conventional Commit, it becomes the squash commit message. -->

## What and why

<!-- What this PR changes and why. Closes UNT-<n> (Refs UNT-<n> when the work spans several PRs). -->

## How it was checked

<!-- Commands you ran and their result: the repo's check command, `coderabbit review --agent --include-untracked`. -->

## Not verified

<!-- What you did not check, and why. Breaking changes, migrations and new env vars go here too. -->

## Checklist

- [ ] One topic; the title is a Conventional Commit in the imperative mood
- [ ] Tests cover the change, and the check command passes
- [ ] No check loosened (`# noqa`, `@ts-ignore`, a skipped test, `|| true`…) without a `.loosening-allowlist.json` entry
- [ ] No secrets, credentials, customer data or real personal data in code, config, logs or fixtures
- [ ] `README.md`, `AGENTS.md` and the repo skill updated if run or check commands changed

<!-- Urgent fix only: add the line `Bypass: <reason>` (and `local review skipped` if you skipped CodeRabbit),
     then fix any P0 the reviews raise in a follow-up PR the same day. -->
