# `unternai/.github`: shared org configuration

A special public GitHub repo: GitHub applies its content to the whole org. Anyone on the internet can read it, so
put nothing secret or internal here. Member-only content lives in `unternai/.github-private`.

## What is here

| Path | Effect |
|---|---|
| `profile/README.md` | Public org profile, shown to everyone at `github.com/unternai` |
| `CODE_OF_CONDUCT.md`, `CONTRIBUTING.md`, `SECURITY.md`, `SUPPORT.md` | Default community health files for every org repo that has no file of the same kind |
| `.github/ISSUE_TEMPLATE/` (`bug_report.yml`, `feature_request.yml`, `config.yml`) | Default issue forms; blank issues off, contact links added (security, support, conduct) |
| `.github/pull_request_template.md` | Default PR template |
| `workflow-templates/` (`ci-python`, `ci-ts`, `release` + `*.properties.json`) | Thin callers of the workflows below, shown under Actions → New workflow in every org repo. Copy one, replace `<commit-sha>` and `vX.Y.Z` |
| `.github/workflows/reusable-python-ci.yml` | Reusable workflow (`on: workflow_call`) for Python CI: `uv sync --locked`, ruff check, ruff format --check, pyright (opt-in `pyright: true`), pytest; `working-directory` input |
| `.github/workflows/ci-ts.yml` | Reusable workflow for pnpm TypeScript CI: `pnpm install --frozen-lockfile` (pnpm from `packageManager`), lint (the `lint` script, Biome or ESLint), `tsc`, Vitest, build, optional `pnpm pack --dry-run` |
| `.github/workflows/release.yml` | Reusable release flow (section "Releasing" below): next SemVer, `CHANGELOG.md`, manifest bump, tag, GitHub Release, `main` synced into `dev`; outputs `tag` |
| `scripts/compute_next_version.py` | The one copy of the SemVer and changelog script, run by `release.yml`. Tests in `tests/` |
| `.github/workflows/ghcr-image.yml` | Reusable workflow (`on: workflow_call`) that builds one image from a Dockerfile and pushes it to `ghcr.io/unternai/<image>`: short-SHA, `dev` and version tags, OCI labels, optional private-deps App token as a BuildKit secret |
| `.github/workflows/lint-workflows.yml` | This repo's own CI: actionlint (+ shellcheck) on workflows and workflow templates, then `python3 -m unittest discover -s tests`; job named `ci` |

## GitHub behavior to know (checked on docs.github.com, 2026-11)

- Default community health files apply to every org repo, private ones included, when the repo has no file of the
  same kind (in `.github/`, the root or `docs/`). The `.github` repo must be public.
  Source: [Creating a default community health file](https://docs.github.com/en/communities/setting-up-your-project-for-healthy-contributions/creating-a-default-community-health-file).
- Issue templates are all or nothing: if a repo has its own valid `.github/ISSUE_TEMPLATE/`, the whole default
  folder here is ignored (`config.yml` included).
- Labels used in an issue form must exist in both the `.github` repo and the repo using the template. The two forms
  here use `type/bug` and `type/feature` from `templates/labels.json` (bootstrap phase 4 creates the labels in every
  repo, `.github` included). If you change the label set, keep these two labels or edit `labels:` in the forms. A repo
  created after bootstrap (from a template too) has only GitHub's default labels: run bootstrap again or
  `gh label clone unternai/.github --repo unternai/<repo>`.
- An org cannot have a default `LICENSE`. Each public repo adds its own `LICENSE`.
- Org profile: the public README is `profile/README.md` in the public `.github` repo; the member-only README is
  `profile/README.md` in the private `.github-private` repo. Signed-in members see the member version by default.
  Source: [Customizing your organization's profile](https://docs.github.com/en/organizations/collaborating-with-groups-in-organizations/customizing-your-organizations-profile).
- Workflow templates in the public `.github` repo work for every repo type (public and private). Each template needs a
  `<name>.properties.json` with the same name (`name`, `description` required; `iconName`, `categories`,
  `filePatterns` optional). `$default-branch` is replaced with the default branch when the workflow is created.
  Sources: [Creating workflow templates](https://docs.github.com/en/actions/how-tos/reuse-automations/create-workflow-templates),
  [Reusing workflow configurations](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations).
- A private repo can call a reusable workflow in a public org repo (a private caller can use private and public
  workflows; a public caller only public ones). The caller repo's Actions policy must allow actions and reusable
  workflows from `UnternAI`.
- Secrets do not pass into a reusable workflow on their own. The caller must pass them (`secrets:`); the templates
  here pass only `PRIVATE_DEPS_APP_PRIVATE_KEY` (`ci-ts` passes none). `GITHUB_TOKEN` in the called workflow can only
  lose permissions.
- Org secrets and variables do not work for private repos on GitHub Free. You need Team or higher, or set the secret
  per repo.

## Required status check `ci`

Each repo's ruleset requires one check named `ci` (GitHub Free enforces rulesets only on public repos). Jobs in a
reusable workflow report as `<caller job> / <called job>` (for example `python / python-ci`), so the caller always
adds a gate job named `ci` (`needs: [...]`, `if: ${{ !cancelled() }}`, fails unless every child job is `success`).
See `workflow-templates/ci-python.yml`. A repo with Python and TypeScript keeps one CI workflow: both calls and one
`ci` gate with `needs: [python, ts]`.

## Releasing (`release.yml`)

A repo's `.github/workflows/release.yml` is the caller in `workflow-templates/release.yml`. On a push to `main` (the
merged release PR `dev` → `main`) or a manual dispatch:

1. `scripts/compute_next_version.py` reads the commits since the last `vX.Y.Z` tag. Merge commits and
   `chore(release): vX.Y.Z` commits do not count. Breaking (`type!:` or a `BREAKING CHANGE:` footer) bumps major, or
   minor while on `0.x`; `feat` bumps minor; any other commit bumps patch. With no tag yet, the first release is the
   manifest version. The manifest version is also a floor: to leave `0.x`, set it to `1.0.0` in a PR. Nothing new
   since the last tag: no release, and the `tag` output is empty.
2. It prepends the section to `CHANGELOG.md` and bumps the manifest: the first of `VERSION`, `pyproject.toml`
   (`uv version`, which updates `uv.lock` when there is one) or `package.json` (input `manifest` to choose).
   `sync-command` copies the version into more tracked files (`Cargo.toml`, `app.json`).
3. It commits `chore(release): vX.Y.Z` to `main`, creates the tag and the GitHub Release, then merges `main` into `dev`
   (a fast-forward when `dev` has not moved; a warning in the run summary when it cannot).

A tag created with `GITHUB_TOKEN` starts no workflow, so image and deploy jobs run in the same run:
`needs: release` and `if: needs.release.outputs.tag != ''`.

The job checks out `scripts/compute_next_version.py` from this repo at `job.workflow_sha`, the commit of
`release.yml` the caller pinned ([contexts reference, `job` context](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts);
[changelog 2026-09-03](https://github.blog/changelog/2026-09-03-github-actions-early-september-2026-updates)). The
script and the workflow therefore always come from the same commit. actionlint 1.7.12 does not know
`job.workflow_sha` or `job.workflow_repository` yet (rhysd/actionlint#707), so `lint-workflows.yml` ignores exactly
those two messages.

## Changing a reusable workflow

Callers pin a full commit SHA of this repo with the release tag in a comment
(`uses: UnternAI/.github/.github/workflows/release.yml@<sha> # v1.0.0`). A change reaches a repo only when that repo
bumps its pin (Dependabot `github-actions` updates reusable workflow references too). The five repos that still
call `reusable-python-ci.yml@main` get every change on `main` at once, so:

1. Backward-compatible change (new input with a default, bug fix): merge as usual through a PR.
2. Breaking change: add a new file (`reusable-python-ci-v2.yml`) and let caller repos move over.
3. Pin actions to a full commit SHA with a `# vX.Y.Z` comment.

Check locally before you push (the same commands as CI):

```sh
uvx --with shellcheck-py --from actionlint-py==1.7.12.25 actionlint \
  -ignore 'property "workflow_(repository|sha)" is not defined in object type \{check_run_id: number;' \
  .github/workflows/*.yml workflow-templates/*.yml
python3 -m unittest discover -s tests
```

## After replacing the placeholders

Replace the description sentence in `profile/README.md`, check that the `security@`, `conduct@` and `support@`
addresses exist (see `docs/03-email-identity/`), and turn on Private vulnerability reporting for public repos.
