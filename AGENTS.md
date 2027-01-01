<!-- untern:branch-rule -->
> **Branch rule: read this before any git command.** The default branch is `dev`, not `main`.
> 1. Start with `git switch dev && git pull`, then `git switch -c feat/<topic>` (or `fix/`, `docs/`, `chore/`).
> 2. Open the PR **into `dev`**. Never commit or push to `main`: it only receives a reviewed release PR
>    `dev` → `main`. CI runs on pull requests, so one PR is one CI run.
> 3. If `git branch --show-current` prints `main`, stop and switch to `dev` first.
>
> Full flow: UnternAI/untern-org `AGENTS.md` section 3.
<!-- /untern:branch-rule -->

<!-- untern:agent-kit -->
Agent kit: this repo's skill is `.agents/skills/github/SKILL.md` (Codex, Cursor, Antigravity, Orca;
linked for Claude Code in `.claude/skills/`). Plugins `untern` come from `UnternAI/untern-skills`
and are enabled in `.claude/settings.json`. Update the skill when run or check commands change.
<!-- /untern:agent-kit -->

Org rules: UnternAI/untern-org AGENTS.md

# AGENTS.md

Rules specific to `.github`.

- This repo is public and every org repo runs its workflows: no secret, internal name or customer data here.
- Check before a PR (CI runs the same): actionlint on `.github/workflows/*.yml` and `workflow-templates/*.yml`
  (command in `README.md`), then `python3 -m unittest discover -s tests`.
- `release.yml` checks out `scripts/compute_next_version.py` from the same commit (`job.workflow_sha`). Change the
  two together, and keep the script stdlib-only and Python 3.9+.
- Reusable workflows are called by many repos: a new input needs a default that keeps today's behaviour. Never
  rename or remove an input, output or file that a caller uses; add a new one instead.
- `workflow-templates/` holds thin callers of about 25 lines: `pull_request` into `dev`/`main`, drafts skipped,
  `concurrency` with `cancel-in-progress`, least-privilege `permissions`, one `ci` gate job (the release caller
  runs on a push to `main` and never cancels).

<!-- untern:review-rule -->
## Code Review Rules

Every reviewer of a pull request in the UnternAI org follows these rules: Codex, CodeRabbit, agents and
people. Source: UnternAI/untern-org `AGENTS.md`; `scripts/branch_rule.py` copies this block into every
repo, so change it there.

Report only findings worth a change, each with the file, the line and a concrete failure or cost. Skip
style that a formatter or linter catches, and skip praise.

P0, blocks the merge:
- A check made to pass instead of fixed: an added `# noqa`, `# type: ignore`, `@ts-ignore`,
  `eslint-disable`, `as any`, skipped or focused test, `|| true`, `--no-verify` or `verify=False` without a
  matching `.loosening-allowlist.json` entry. Also the quiet forms: a deleted or weakened assertion, a
  lowered threshold, an `except` that swallows the error, a mock that replaces the code under test.
- A secret, token, customer record or real personal data in code, tests, fixtures or logs.
- A bug that breaks behaviour, loses or corrupts data, or opens a security hole.
- A product repo that imports another product, or copies logic that belongs in `untern-common*` or
  `untern-sdk-*` (report a `Shared Need` instead).

P1, fix before the merge or say in the PR why not:
- New or changed behaviour without a test, or a test that cannot fail.
- CI that runs on a push to `dev` or `main`, or a deploy that runs outside a `v*` tag or a manual dispatch.
- A hard-coded UI string, `lang` attribute or currency, or language-specific logic outside a locale module.
- A provider, model name, price, host or limit written in code that another deployment, customer or price
  change would have to edit, or a second copy of such a value (untern-org `AGENTS.md` §0.13). A named
  constant that none of them would change is not a finding.
- An outgoing call without a timeout, a retry of a call that is not idempotent, or a fake or demo default that
  production accepts (§0.11).
- A new provider, language or customer added as an `if` on its name in shared code or in callers, or a new
  abstraction with only one case that uses it; a protocol with one implementation and its test fake is fine
  (§0.12).
- A dependency version edited by hand, or a manifest change without its lockfile.
- A name that breaks the `untern` naming rules.
- Shared code (untern-org `AGENTS.md` §6), when the P0 item on product copies does not apply: product
  code in a shared repo, duplication inside or between shared repos, coupling to a shared repo's
  private API, a product workaround or runtime patch of a shared repo instead of a `Shared Need`, an
  undocumented runtime patch of a third-party dependency in production code, a public contract changed
  without a contract test, or a consumer's pinned tag changed by a PR whose topic is not bumping that
  pin.

P2, recommended: a maintainability or structure issue with a concrete future cost. Never report a
technique (subclass, mixin, `setattr`, dynamic import, test monkeypatch, long file) without evidence of
impact.
<!-- /untern:review-rule -->
