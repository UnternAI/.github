#!/usr/bin/env python3
"""Block git commands that break the UnternAI branch rule, for any agent harness (stdlib only).

Blocked: pushing to `main` (or a bare `git push` while on `main`), force pushes, and `--no-verify`.
Repos whose default branch is `main` by design (`untern-vault`, `untern-radar`) still never take direct
pushes: changes go through a PR.

Modes:
    guard.py                      # Claude Code PreToolUse hook: JSON on stdin, exit 2 blocks
    guard.py --check "<command>"  # any harness or script: exit 1 and a reason when blocked
    guard.py --pre-push <remote>  # git pre-push hook: refs on stdin, exit 1 blocks
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys

PROTECTED = {"main", "master"}
REASON_MAIN = "Untern rule: never push to main. Push your branch and open a PR into dev."
REASON_FORCE = "Untern rule: no force pushes. Push a new commit or a new branch instead."
REASON_NO_VERIFY = "Untern rule: never skip hooks with --no-verify. Fix what the hook reports."


def current_branch(cwd: str | None = None) -> str:
    out = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True, text=True, cwd=cwd)
    return out.stdout.strip()


def _segments(command: str) -> list[list[str]]:
    """Split a shell line on ;, &&, || and | into argv lists (best effort)."""
    parts = re.split(r"\s*(?:&&|\|\||;|\|)\s*", command)
    argvs = []
    for part in parts:
        try:
            argv = shlex.split(part)
        except ValueError:
            argv = part.split()
        if argv:
            argvs.append(argv)
    return argvs


def _git_args(argv: list[str]) -> list[str] | None:
    """Return the args after `git` (skipping `-C dir`, `-c k=v`), or None if not a git command."""
    while argv and "=" in argv[0] and not argv[0].startswith("-"):
        argv = argv[1:]  # env assignments: FOO=1 git push
    if not argv or argv[0].rsplit("/", 1)[-1] != "git":
        return None
    args = argv[1:]
    while args and args[0] in ("-C", "-c"):
        args = args[2:]
    return args


def _dest(refspec: str) -> str:
    ref = refspec.lstrip("+")
    dest = ref.split(":", 1)[1] if ":" in ref else ref
    return dest.removeprefix("refs/heads/")


def check(command: str, cwd: str | None = None) -> str | None:
    """Return the reason the command is blocked, or None."""
    for argv in _segments(command):
        args = _git_args(argv)
        if args is None or not args:
            continue
        sub, rest = args[0], args[1:]
        if "--no-verify" in rest and sub in ("push", "commit", "merge", "rebase", "am"):
            return REASON_NO_VERIFY
        if sub != "push":
            continue
        flags = [a for a in rest if a.startswith("-")]
        if any(f in ("-f", "--force", "--force-with-lease", "--force-if-includes") or f.startswith("--force")
               for f in flags):
            return REASON_FORCE
        positional = [a for a in rest if not a.startswith("-")]
        if any(a.startswith("+") for a in positional[1:]):
            return REASON_FORCE
        refspecs = positional[1:]
        if refspecs:
            dests = {_dest(r) for r in refspecs}
            if dests & PROTECTED or ("HEAD" in dests and current_branch(cwd) in PROTECTED):
                return REASON_MAIN
        elif "--all" in flags or "--mirror" in flags:
            return REASON_MAIN
        elif current_branch(cwd) in PROTECTED:
            return REASON_MAIN
    return None


def pre_push(lines: list[str]) -> str | None:
    """git pre-push input: `<local ref> <local sha> <remote ref> <remote sha>` per line."""
    for line in lines:
        parts = line.split()
        if len(parts) == 4 and parts[2].removeprefix("refs/heads/") in PROTECTED:
            return REASON_MAIN
    return None


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        reason = check(" ".join(argv[1:]))
        if reason:
            print(reason, file=sys.stderr)
            return 1
        return 0
    if argv[:1] == ["--pre-push"]:
        reason = pre_push(sys.stdin.read().splitlines())
        if reason:
            print(reason, file=sys.stderr)
            return 1
        return 0
    raw = sys.stdin.read() or "{}"
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    command = (event.get("tool_input") or {}).get("command", "")
    reason = check(command, event.get("cwd"))
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
