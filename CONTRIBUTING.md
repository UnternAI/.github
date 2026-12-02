# Contributing to Untern repositories

This guide applies to every repository in the [`UnternAI`](https://github.com/UnternAI) organization that has no
`CONTRIBUTING.md` of its own. Team members also follow the org rules in `UnternAI/untern-org` `AGENTS.md`
(naming, Linear, branches, releases, review); where the two differ, the org rules win.

By taking part you agree to follow our [Code of Conduct](https://github.com/UnternAI/.github/blob/HEAD/CODE_OF_CONDUCT.md).

## Before you start

- Security issues: never open a public issue. Follow our [Security Policy](https://github.com/UnternAI/.github/blob/HEAD/SECURITY.md).
- Questions and help: see [SUPPORT.md](https://github.com/UnternAI/.github/blob/HEAD/SUPPORT.md).
- Team members: take the Linear issue (team `UNT`) before you write code, and do not start one that someone else
  has taken.
- Everyone else: search existing issues first, then open one with the issue forms. For anything larger than a small
  fix, agree on the approach in the issue before writing code.

## Making a change

1. Branch from the default branch, `dev` in almost every repository (fork the repository first if you are not a
   member): `git switch dev && git pull && git switch -c feat/UNT-<n>-<slug>` (or `fix/`, `docs/`, `chore/`).
2. Keep each pull request to one topic. Add or update tests and documentation with the code.
3. Run the repository's check command before you push: `make check`, or the commands in its `README.md`. For our
   Python repositories this is usually:

   ```sh
   uv sync --locked
   uv run ruff check .
   uv run ruff format --check .
   uv run pytest
   ```

   For TypeScript repositories: `pnpm install --frozen-lockfile`, `pnpm lint`, `pnpm typecheck`, `pnpm test`.
4. Team members: review your diff with `coderabbit review --agent --include-untracked` and fix what it finds.
5. Open the pull request into the default branch and fill in the template. Link the work it closes:
   `Closes UNT-<n>` for a Linear issue, `Closes #<n>` for a GitHub issue.
6. Before the merge, the required check `ci` passes and every review thread is resolved. Codex and CodeRabbit review
   each pull request under the Code Review Rules at the end of the repository's `AGENTS.md`: a P0 blocks the merge,
   and each P1 gets a fix or a reason in its thread.
7. Pull requests are squash-merged, so the title becomes the commit message. Write it as a
   [Conventional Commit](https://www.conventionalcommits.org/) in the imperative mood, for example
   `fix(auth): refresh the token once per request`. Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`.
   The release workflow reads them to pick the next version.

## Branches and releases

`dev` takes every pull request; merging into it runs no CI or deploy. `main` holds released code and takes only the
release pull request `dev` → `main`, merged with a merge commit, and hotfixes. Merging into `main` runs the release
workflow: next version, `CHANGELOG.md`, tag and GitHub Release. Deploys run from the tag.

Hotfix: branch from `main`, open the pull request into `main`, then a pull request from `main` into `dev` the same day.

The full flow is in `UnternAI/untern-org` `AGENTS.md` section 3.

## AI-assisted contributions

You may use AI coding assistants. You are responsible for every line you submit: make sure you understand it, that
it is tested, and that it does not include code or data you are not allowed to share.

## Licensing

Unless a repository says otherwise, contributions are accepted under the license in that repository's `LICENSE`
file. Do not submit code you do not have the right to contribute.
