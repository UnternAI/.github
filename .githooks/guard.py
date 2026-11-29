#!/usr/bin/env python3
"""Block git commands that break the UnternAI branch rule, for any agent harness (stdlib only).

Blocked: pushing to `main` (or a bare push while on `main`), force pushes, and skipping hooks.
Repos whose default branch is `main` by design (`untern-vault`, `untern-radar`) still never take direct
pushes: changes go through a PR.

Modes:
    guard.py                      # Claude Code PreToolUse hook: JSON on stdin, exit 2 blocks
    guard.py --check "<command>"  # any harness or script: exit 1 and a reason when blocked
    guard.py --pre-push <remote>  # git pre-push hook: refs on stdin, exit 1 blocks
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED = {"main", "master"}
REASON_MAIN = "Untern rule: never push to main. Push your branch and open a PR into dev."
REASON_FORCE = "Untern rule: no force pushes. Push a new commit or a new branch instead."
REASON_NO_VERIFY = "Untern rule: never skip hooks with --no-verify. Fix what the hook reports."


def current_branch(cwd: str | None = None) -> str:
    try:
        out = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True, text=True,
                             cwd=cwd, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""  # unknown directory: decide from the refspecs alone
    return out.stdout.strip()


def _segments(command: str) -> list[list[str]]:
    """Split a shell script on newlines, ;, &&, || and | into argv lists (best effort)."""
    parts = re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", command)
    argvs = []
    for part in parts:
        try:
            argv = shlex.split(part)
        except ValueError:
            argv = part.split()
        if argv:
            argvs.append(argv)
    return argvs


# git global options that take a separate value (`git -C dir`, `git -c k=v`, `git --git-dir dir`).
_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                      "--super-prefix", "--list-cmds"}


def _git_args(argv: list[str]) -> tuple[list[str], str | None] | None:
    """Return (args after git and its global options, `-C` directory or None), or None if not git."""
    while argv and "=" in argv[0] and not argv[0].startswith("-"):
        argv = argv[1:]  # env assignments: FOO=1 git push
    if not argv or argv[0].rsplit("/", 1)[-1] != "git":
        return None
    args, chdir = argv[1:], None
    while args and args[0].startswith("-"):
        opt = args[0]
        if opt in _GLOBAL_WITH_VALUE:
            if opt == "-C" and len(args) > 1:
                chdir = args[1] if chdir is None else os.path.join(chdir, args[1])
            args = args[2:]
        else:
            args = args[1:]  # --no-pager, -p, --bare, --git-dir=x, ...
    return args, chdir


def _short_flags(arg: str, stop: str) -> str:
    """Letters of a short-option cluster up to the first one that takes a value (`-uf` -> "uf")."""
    if not re.fullmatch(r"-[A-Za-z]+", arg):
        return ""
    letters = arg[1:]
    for i, ch in enumerate(letters):
        if ch in stop:
            return letters[: i + 1]
    return letters


def _dest(refspec: str) -> str:
    ref = refspec.lstrip("+")
    dest = ref.split(":", 1)[1] if ":" in ref else ref
    return dest.removeprefix("refs/heads/")


def _switch_target(sub: str, rest: list[str]) -> str | None:
    """Branch a `git switch` / `git checkout` would leave HEAD on, if it can be read from argv."""
    if sub not in ("switch", "checkout"):
        return None
    for i, arg in enumerate(rest):
        if arg in ("-c", "-C", "-b", "-B", "--create", "--force-create") and i + 1 < len(rest):
            return rest[i + 1]
    positional = [a for a in rest if not a.startswith("-")]
    return positional[0] if positional and positional[0] != "--" else None


def check(command: str, cwd: str | None = None) -> str | None:
    """Return the reason the command is blocked, or None."""
    branch: str | None = None  # set when an earlier command in the same script switches branch
    for argv in _segments(command):
        parsed = _git_args(argv)
        if parsed is None or not parsed[0]:
            continue
        args, chdir = parsed
        where = os.path.join(cwd or ".", chdir) if chdir else cwd
        sub, rest = args[0], args[1:]
        target = _switch_target(sub, rest)
        if target and not chdir:
            branch = target
        if "--no-verify" in rest and sub in ("push", "commit", "merge", "rebase", "am", "cherry-pick"):
            return REASON_NO_VERIFY
        if sub == "commit" and any("n" in _short_flags(a, "mFCct") for a in rest):
            return REASON_NO_VERIFY  # commit -n skips hooks too
        if sub != "push":
            continue
        flags = [a for a in rest if a.startswith("-")]
        if any(f.startswith("--force") or "f" in _short_flags(f, "o") for f in flags):
            return REASON_FORCE
        positional = [a for a in rest if not a.startswith("-")]
        refspecs = positional[1:]
        if any(r.startswith("+") for r in refspecs):
            return REASON_FORCE
        def on_protected() -> bool:
            return (branch if (branch and not chdir) else current_branch(where)) in PROTECTED

        if refspecs:
            dests = {_dest(r) for r in refspecs}
            if dests & PROTECTED or "" in dests or ("HEAD" in dests and on_protected()):
                return REASON_MAIN  # "" is the matching refspec `:`, which pushes main too
        elif "--all" in flags or "--mirror" in flags or on_protected():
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
