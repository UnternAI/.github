#!/usr/bin/env python3
"""Untern push guard: blocks pushes to main, force pushes and skipped hooks, for any agent harness.

Modes:
    guard.py                      # Claude Code PreToolUse hook: JSON on stdin, exit 2 blocks
    guard.py --check "<command>"  # any harness or script: exit 1 and a reason when blocked
    guard.py --pre-push <remote>  # git pre-push hook: refs on stdin, exit 1 blocks

The rules are in guard_rules.py next to this file; its docstring says what is blocked and how a
command is read. This entry point stays small because it runs on every Bash call and Python compiles
a script it runs from scratch each time, while a module's compiled code can be cached. It loads the
rules as a module, so `guard.check`, `guard.main`, … are the rules' own (`guard.rules` is the
module).

The bytecode cache goes to PYTHONPYCACHEPREFIX when that is set, else to
$XDG_CACHE_HOME/untern-guard (by default ~/.cache/untern-guard), never next to the source, so a
read-only install and a repo's .githooks/ stay untouched. It is checked against the source's size
and modification time, as for any import. If it cannot be written, there is no home directory, or
PYTHONDONTWRITEBYTECODE (or -B) is set, nothing is written and the rules are compiled in memory. If
the rules cannot be loaded at all, the guard blocks the command and says so.
"""

from __future__ import annotations

import os
import sys
import types
from importlib.machinery import SourceFileLoader
from pathlib import Path


def _cache_prefix() -> str | None:
    if sys.pycache_prefix:
        return sys.pycache_prefix
    base = Path(os.environ.get("XDG_CACHE_HOME", ""))
    if not base.is_absolute():
        try:
            base = Path.home() / ".cache"
        except (KeyError, RuntimeError):  # no home directory
            return None
        if not base.is_absolute():
            return None
    return str(base / "untern-guard")


class _RulesLoader(SourceFileLoader):
    """Loads guard_rules.py with its bytecode cache in _cache_prefix()."""

    def get_code(self, fullname: str) -> types.CodeType:
        prefix = _cache_prefix()
        saved = sys.pycache_prefix, sys.dont_write_bytecode
        sys.pycache_prefix = prefix
        sys.dont_write_bytecode = saved[1] or prefix is None  # never next to the source
        try:
            return super().get_code(fullname)
        finally:
            sys.pycache_prefix, sys.dont_write_bytecode = saved


def _load_rules() -> types.ModuleType:
    loader = _RulesLoader(
        "untern_guard_rules", str(Path(__file__).resolve().with_name("guard_rules.py"))
    )
    module = types.ModuleType(loader.name)
    module.__file__, module.__loader__ = loader.path, loader
    loader.exec_module(module)
    return module


try:
    rules = _load_rules()
except Exception as e:
    if __name__ != "__main__":
        raise
    if sys.stderr is not None:
        sys.stderr.write(
            f"Untern guard: cannot load guard_rules.py next to {__file__} "
            f"({type(e).__name__}: {e}); not running this command. Reinstall the guard.\n"
        )
    sys.exit(1 if sys.argv[1:2] in (["--check"], ["--pre-push"]) else 2)


def __getattr__(name: str) -> object:
    """guard.check, guard.REASON_MAIN, …: the rules' own."""
    return getattr(rules, name)


if __name__ == "__main__":
    sys.exit(rules.main(sys.argv[1:]))
