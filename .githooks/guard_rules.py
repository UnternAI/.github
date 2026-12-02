#!/usr/bin/env python3
"""Block git commands that break the UnternAI branch rule, for any agent harness (stdlib only).

Blocked: pushing to `main` or `master` (a refspec, a bare push or `HEAD`/`@` while on it, `--all`,
`--mirror`, `:`, a `push.default`/`remote.*.push` setting that reaches it, `git send-pack`), force
pushes, and skipping hooks (the no-verify flag, `commit -n`, `am -n`, or `core.hooksPath` set with
`-c`, `git config` or `GIT_CONFIG_*`). Repos whose default branch is `main` by design
(`untern-vault`, `untern-radar`) still never take direct pushes: changes go through a PR.

How a command is read: it is tokenized the way a POSIX shell reads it (quotes, escapes, comments,
heredocs and here-strings, `;` `&&` `||` `|` `&` and newlines, `( … )`, `{a,b}`, globs), and every
command in it is checked: also the ones inside `$( … )` and backticks, a shell run with `-c` or fed
by a pipe or heredoc, `eval`, `xargs` (each batch), `parallel`, `find -exec`, `watch`,
`flock`/`script`/`su -c`, `rebase -x`, `submodule foreach`, `bisect run`, settings that name a
command (`core.pager`, `GIT_EDITOR`, …), git commands spelled out in the strings of `python
-c`/`node -e`/`perl -e`/`ruby -e` code (best effort), and the commands behind wrappers and runners
(`env`, `command`, `sudo`, `nohup`, `time`, `exec`, `nice`, `timeout`, `uv run`, `npx`, …). The
script's own `cd`/`pushd`, `git switch`/`checkout`, variables and `git config` writes are followed,
git aliases (`-c alias.x=…`, `GIT_CONFIG_*`, or configured in the target repo) are expanded, and
long options may be abbreviated as git allows (`--mir`, `--no-veri`).

Parts the guard cannot read: `$( … )`, backticks and `$VAR` are filled in when that is safe (`echo
…`, `cat <<EOF`, `pwd`, `git branch --show-current`, `git rev-parse --show-toplevel`, variables the
script set); otherwise the part is unreadable. An unreadable part blocks the command
(REASON_UNREADABLE) only where it can change what a push or a commit does: the git subcommand, an
option, a refspec or the remote of a push, an option or argument of
commit/merge/pull/rebase/am/cherry-pick before `--`, a `-c` or `git config` key, xargs batches of
unknown size, or the directory or branch that a bare push or `HEAD` resolves to. As the value of an
option it passes as long as it stays one word (quoted), so `git commit -m "$(cat msg)"` and
`--author "$NAME"` work; so does anything in other commands. A script the guard cannot see (`bash
deploy.sh`, `eval "$(tool init)"`, `make`, code that builds its git command at run time) is not
inspected: the git pre-push hook (`--pre-push`) is the backstop for those.

Modes:
    guard.py                      # Claude Code PreToolUse hook: JSON on stdin, exit 2 blocks
    guard.py --check "<command>"  # any harness or script: exit 1 and a reason when blocked
    guard.py --pre-push <remote>  # git pre-push hook: refs on stdin, exit 1 blocks

These are the rules; guard.py next to this file is the entry point that loads them with a bytecode
cache, since the guard runs on every Bash call. Running this file directly works the same, only
slower. Modules that only some commands need (subprocess, glob, shlex, …) are imported where they
are used.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

PROTECTED = {"main", "master"}
REASON_MAIN = "Untern rule: never push to main. Push your branch and open a PR into dev."
REASON_FORCE = "Untern rule: no force pushes. Push a new commit or a new branch instead."
REASON_NO_VERIFY = "Untern rule: never skip hooks with --no-verify. Fix what the hook reports."
REASON_UNREADABLE = (
    "Untern rule: write git push and commit arguments out in full. The guard cannot read "
    "$(…), `…`, $VAR or xargs input where it can change the branch, the options or the hooks."
)
REASON_BAD_INPUT = "Untern guard: the hook input has a command that is not text; not running it."
REASON_ERROR = (
    "Untern guard: could not read this command ({}); not running it. Run the git steps one by one."
)

UNKNOWN = "\x00"  # stands in for the part of a word the guard cannot read
_KEEP, _MISSING, _UNSET = object(), object(), object()
_MAX_DEPTH = 8  # nested sh -c / eval / alias levels


def _start_git(query: str, where: str | None, git_dir: str | None):
    """Start one of the guard's read-only git queries in `where`; None when it cannot start. Each
    one is fixed words: the directory goes in cwd and a --git-dir in GIT_DIR (which is what git's
    --git-dir sets), so nothing from the command being checked reaches git's arguments. /usr/bin/env
    runs the `git` on PATH."""
    import subprocess

    env = {**os.environ, "GIT_DIR": git_dir} if git_dir else None
    out = {
        "cwd": where,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    try:
        if query == "branch":
            return subprocess.Popen(
                ["/usr/bin/env", "git", "symbolic-ref", "--short", "-q", "HEAD"], **out
            )
        if query == "push settings":  # the keys _PUSH_SETTINGS matches
            return subprocess.Popen(
                [
                    "/usr/bin/env",
                    "git",
                    "config",
                    "--get-regexp",
                    "^(push\\.default|remote\\..+\\.(push|mirror)|branch\\..+\\.merge)$",
                ],
                **out,
            )
        if query == "aliases":
            return subprocess.Popen(
                ["/usr/bin/env", "git", "config", "-z", "--get-regexp", "^alias\\."], **out
            )
        if query == "toplevel":
            return subprocess.Popen(["/usr/bin/env", "git", "rev-parse", "--show-toplevel"], **out)
        if query == "git dir":
            return subprocess.Popen(
                ["/usr/bin/env", "git", "rev-parse", "--absolute-git-dir"], **out
            )
        if query == "previous branch":
            return subprocess.Popen(
                ["/usr/bin/env", "git", "rev-parse", "--symbolic-full-name", "@{-1}"], **out
            )
        if query == "refs":
            return subprocess.Popen(
                [
                    "/usr/bin/env",
                    "git",
                    "for-each-ref",
                    "--format=%(refname)",
                    "refs/heads/",
                    "refs/remotes/",
                ],
                **out,
            )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    raise ValueError(query)


def _git_at_once(
    where: str | None, git_dir: str | None, *queries: str
) -> list[tuple[int, str] | None]:
    """Queries run side by side, as each git process costs several ms: (returncode, stdout) for each
    one that finished within 5 s of its start, else None (where subprocess.run(…, timeout=5) would
    have raised)."""
    import subprocess
    import time

    started = [(_start_git(query, where, git_dir), time.monotonic() + 5) for query in queries]
    results: list[tuple[int, str] | None] = []
    for proc, deadline in started:
        if proc is None:
            results.append(None)
            continue
        with proc:  # waits for the process on the way out
            try:
                out, _ = proc.communicate(timeout=max(0.0, deadline - time.monotonic()))
                results.append((proc.returncode, out))
            except (
                OSError,
                subprocess.SubprocessError,
                ValueError,
            ):  # timed out, or output that is not text
                proc.kill()
                results.append(None)
    return results


def current_branch(cwd: str | None = None, git_dir: str | None = None) -> str | None:
    (result,) = _git_at_once(cwd, git_dir, "branch")
    return _branch_answer(result, cwd)


def _branch_answer(result: tuple[int, str] | None, cwd: str | None) -> str | None:
    """The branch query's answer: the branch; "" when git says there is none (detached HEAD exits 1,
    not a checkout 128) or the directory does not exist yet, so the refspecs decide; None when git
    could not be asked (it did not start, ran out of time, or is not on PATH: env exits 127)."""
    if result is None:
        return "" if cwd and not _is_dir(cwd) else None
    code, out = result
    return out.strip() if code in (0, 1, 128) else None


def _git_out(where: str | None, git_dir: str | None, query: str) -> str | None:
    """stdout of a git query in `where`, or None if it fails."""
    (result,) = _git_at_once(where, git_dir, query)
    return result[1].rstrip("\n") if result is not None and result[0] == 0 else None


# --------------------------------------------------------------------------------------------------
# Shell tokenizer: words keep track of what came from quotes and what the guard cannot read.


class _Word:
    """A shell word. parts: (kind, value, quoted) with kind lit | var | sub | psub | unk; cmds: the
    token lists of the commands it runs ($( … ), backticks, <( … ), the body of an unquoted
    heredoc); feeds: >( … ), which read what the command writes; body: for a heredoc delimiter, the
    heredoc text as one quoted word."""

    __slots__ = ("body", "cmds", "feeds", "parts")

    def __init__(self) -> None:
        self.parts: list[tuple[str, object, bool]] = []
        self.cmds: list[list] = []
        self.feeds: list[list] = []
        self.body: _Word | None = None

    def lit(self, text: str, quoted: bool) -> None:
        if text or quoted:  # "" is an argument
            self.parts.append(("lit", text, quoted))


_OPERATORS = sorted(
    [
        "&&",
        "||",
        ";;&",
        ";;",
        ";&",
        "|&",
        "&>>",
        "&>",
        "<<<",
        "<<-",
        "<<",
        "<>",
        "<&",
        ">&",
        ">>",
        ">|",
        "|",
        "&",
        ";",
        "(",
        ")",
        "<",
        ">",
    ],
    key=len,
    reverse=True,
)
_REDIRECTS = {"&>>", "&>", "<<<", "<<-", "<<", "<>", "<&", ">&", ">>", ">|", "<", ">"}


class _Redirect(str):
    """A redirection operator with the descriptor written before it (`3` in `3<notes.txt`)."""

    fd = ""


_PLAIN = re.compile(r"[^ \t\n\r\f\v'\"\\$`|&;()<>\x00]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`\x00]+")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ANSI_ESCAPE = re.compile(
    r"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|c.|.)", re.S
)
_ANSI_CHARS = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "v": "\v",
}


def _ansi_c(m: re.Match) -> str:
    """One escape of bash's $'…'."""
    e = m.group(1)
    if e[0] in "xuU" and len(e) > 1:
        return chr(min(int(e[1:], 16), 0x10FFFF))
    if e[0] in "01234567":
        return chr(int(e, 8))
    if e[0] == "c" and len(e) == 2:
        return chr(ord(e[1]) & 31)
    return _ANSI_CHARS.get(e, e)


class _Lexer:
    """Split shell text into _Word objects and operator strings (newlines included), as sh reads
    it."""

    def __init__(self, text: str) -> None:
        self.s, self.i = text, 0
        self.heredocs: list[tuple[_Word, bool]] = []
        self.raw = False  # reading a heredoc delimiter: $ and backticks are plain text

    def tokens(self, close: bool = False) -> list:
        """Tokens up to the end of the text or, with close, up to the `)` that ends a `$(`."""
        s, out, depth = self.s, [], 0
        word: _Word | None = None
        delim_for = ""  # set after << or <<-: the next word is a heredoc delimiter

        def finish() -> None:
            nonlocal word, delim_for
            if word is not None:
                out.append(word)
                if delim_for:
                    self.heredocs.append((word, delim_for == "<<-"))
                word, delim_for = None, ""

        while self.i < len(s):
            c = s[self.i]
            if c == "\\" and s.startswith("\n", self.i + 1):  # line continuation
                self.i += 2
            elif c in " \t\r\f\v":
                finish()
                self.i += 1
            elif c == "#" and word is None:  # comment
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end
            elif c == "\n":
                finish()
                delim_for = ""
                out.append("\n")
                self.i += 1
                self._heredoc_bodies()
            elif c in "<>" and s.startswith("(", self.i + 1):  # <( … ) and >( … ) run a command
                self.i += 2
                word = word or _Word()
                cmds = self.tokens(close=True)
                word.parts.append(("psub", cmds, False) if c == "<" else ("unk", None, False))
                (word.cmds if c == "<" else word.feeds).append(cmds)
            elif c in "|&;()<>":
                op = next(o for o in _OPERATORS if s.startswith(o, self.i))
                if op == ")" and close and depth == 0:
                    finish()
                    self.i += 1
                    return out
                tok = op
                if (
                    op in _REDIRECTS
                    and word is not None
                    and all(k == "lit" and not q and str(v).isdigit() for k, v, q in word.parts)
                ):
                    tok = _Redirect(op)
                    tok.fd = "".join(str(v) for _, v, _ in word.parts)
                    word = None  # the 2 in 2>&1
                finish()
                delim_for = op if op in ("<<", "<<-") else ""
                out.append(tok)
                self.i += len(op)
                depth += (op == "(") - (op == ")")
            else:
                word = word or _Word()
                raw, self.raw = self.raw, bool(delim_for)
                self._part(word)
                self.raw = raw
        finish()
        return out

    def _part(self, word: _Word) -> None:
        s, i = self.s, self.i
        c = s[i]
        if c == "'":
            end = s.find("'", i + 1)
            end = len(s) if end < 0 else end  # an unclosed quote runs to the end
            word.lit(s[i + 1 : end], True)
            self.i = end + 1
        elif c == '"':
            self.i += 1
            word.lit("", True)
            self._double(word, '"')
        elif c == "\\":
            word.lit(s[i + 1 : i + 2], True)
            self.i = i + 2
        elif c == "$":
            self._dollar(word, False)
        elif c == "`":
            self._backtick(word, False)
        elif c == UNKNOWN:
            word.parts.append(("unk", None, False))
            self.i += 1
        else:
            m = _PLAIN.match(s, i)
            word.lit(m.group(), False)
            self.i = m.end()

    def _double(self, word: _Word, end: str | None) -> None:
        """Inside "…" (end='"') or an unquoted heredoc body (end=None): $ and backticks still
        expand."""
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == end:
                self.i += 1
                return
            if c == "\\":
                nxt = s[self.i + 1 : self.i + 2]
                word.lit(nxt if nxt in '$`"\\' else ("" if nxt == "\n" else c + nxt), True)
                self.i += 2
            elif c == "$":
                self._dollar(word, True)
            elif c == "`":
                self._backtick(word, True)
            elif c == UNKNOWN:
                word.parts.append(("unk", None, True))
                self.i += 1
            else:
                m = _DQ_PLAIN.match(s, self.i)
                text = m.group() if m else c
                word.lit(text, True)
                self.i += len(text)

    def _dollar(self, word: _Word, quoted: bool) -> None:
        s, i = self.s, self.i
        nxt = s[i + 1 : i + 2]
        if self.raw and not (nxt in ("'", '"') and not quoted):  # <<$END: the delimiter is `$END`
            end = self._skip(i + 1, nxt, ")" if nxt == "(" else "}") if nxt in ("(", "{") else i + 1
            word.lit(s[i:end], quoted)
            self.i = end
        elif s.startswith("$((", i):  # arithmetic: no command, value unknown
            self.i = self._skip(i + 1, "(", ")")
            word.parts.append(("unk", None, quoted))
        elif nxt == "(":
            self.i = i + 2
            cmds = self.tokens(close=True)
            word.parts.append(("sub", cmds, quoted))
            word.cmds.append(cmds)
        elif nxt == "{":
            self.i = self._skip(i + 1, "{", "}")
            inner = s[i + 2 : self.i - 1]
            if _NAME.fullmatch(inner) or (len(inner) == 1 and inner in "0123456789@*#?$!-"):
                word.parts.append(("var", inner, quoted))
            else:  # ${x:-…} and friends: unknown, but commands inside still run
                word.parts.append(("unk", None, quoted))
                inside = _Word()
                _Lexer(inner)._double(inside, None)
                word.cmds.extend(inside.cmds)
        elif nxt == "'" and not quoted:  # $'…' with C escapes
            j = i + 2
            while j < len(s) and s[j] != "'":
                j += 2 if s[j] == "\\" else 1
            word.lit(_ANSI_ESCAPE.sub(_ansi_c, s[i + 2 : j]), True)
            self.i = j + 1
        elif nxt == '"' and not quoted:  # $"…" is "…"
            self.i = i + 1
        else:
            m = _NAME.match(s, i + 1)
            if m:
                word.parts.append(("var", m.group(), quoted))
                self.i = m.end()
            elif nxt and nxt in "0123456789@*#?$!-":
                word.parts.append(("var", nxt, quoted))
                self.i = i + 2
            else:
                word.lit("$", quoted)
                self.i = i + 1

    def _skip(self, j: int, opening: str, closing: str) -> int:
        """Index after the `closing` that balances the `opening` at s[j]."""
        depth = 0
        while j < len(self.s):
            c = self.s[j]
            j += 1
            depth += (c == opening) - (c == closing)
            if depth == 0:
                break
        return j

    def _backtick(self, word: _Word, quoted: bool) -> None:
        if self.raw:  # in a heredoc delimiter
            word.lit("`", quoted)
            self.i += 1
            return
        s, j, buf = self.s, self.i + 1, []
        while j < len(s) and s[j] != "`":
            if s[j] == "\\" and s[j + 1 : j + 2] in ("`", "\\", "$"):
                j += 1
            buf.append(s[j])
            j += 1
        self.i = j + 1
        cmds = _Lexer("".join(buf)).tokens()
        word.parts.append(("sub", cmds, quoted))
        word.cmds.append(cmds)

    def _heredoc_bodies(self) -> None:
        """Read the bodies of the heredocs started on the line that just ended; only unquoted ones
        expand."""
        s = self.s
        for word, strip_tabs in self.heredocs:
            delim = "".join(str(v) for k, v, _ in word.parts if k == "lit")
            start = end = self.i
            while self.i < len(s):
                nl = s.find("\n", self.i)
                nl = len(s) if nl < 0 else nl
                line, end = s[self.i : nl], self.i
                self.i = min(nl + 1, len(s))
                if (line.lstrip("\t") if strip_tabs else line) == delim:
                    break
            else:
                end = len(s)
            body = _Word()
            if any(q for _, _, q in word.parts):  # <<'EOF': plain text
                body.lit(s[start:end], True)
            else:
                _Lexer(s[start:end])._double(body, None)
                word.cmds.extend(body.cmds)
            word.body = body
        self.heredocs = []


# --------------------------------------------------------------------------------------------------
# Expansion: words become arguments, with UNKNOWN where the guard cannot tell the value.


class _Arg(str):
    """An expanded argument; `multi` marks an unquoted unreadable part, which the shell may turn
    into several words (or none). (Not named `split`: that would hide str.split.)"""

    multi = False


def _arg(text: str, multi: bool = False) -> _Arg:
    arg = _Arg(text)
    arg.multi = multi
    return arg


def _unreadable(arg: str) -> bool:
    return UNKNOWN in arg or getattr(arg, "multi", False)


# Unquoted { , } * ? [ are marked so that only they expand.
_MARKS = str.maketrans(
    {"{": "\ue000", ",": "\ue001", "}": "\ue002", "*": "\ue005", "?": "\ue006", "[": "\ue007"}
)
_UNMARK = str.maketrans(
    {"\ue000": "{", "\ue001": ",", "\ue002": "}", "\ue005": "*", "\ue006": "?", "\ue007": "["}
)
_SLOT = re.compile("[\ue100-\ue1ff]")
_MARKER = re.compile("[\ue000-\ue1ff]")  # the marks and slots above, when the input itself has them
_RANGE = re.compile(r"[^.]+\.\.[^.]+(\.\.[^.]+)?")


def _braces(text: str) -> list[str] | None:
    """Bash brace expansion over marked (unquoted) braces: x{a,b}y -> xay xby; {1..3} counts as
    unreadable. None when it makes more than 64 words."""
    depth = start = 0
    for i, c in enumerate(text):
        if c == "\ue000":
            start = i if depth == 0 else start
            depth += 1
        elif c == "\ue002" and depth:
            depth -= 1
            if depth:
                continue
            inner, alts, level, last = text[start + 1 : i], [], 0, 0
            for j, d in enumerate(inner):
                level += (d == "\ue000") - (d == "\ue002")
                if d == "\ue001" and level == 0:
                    alts.append(inner[last:j])
                    last = j + 1
            alts.append(inner[last:])
            head, tail = text[:start], text[i + 1 :]
            if len(alts) > 1:
                out: list[str] = []
                for alt in alts:
                    more = _braces(head + alt + tail)
                    if more is None or len(out) + len(more) > 64:
                        return None
                    out += more
                return out
            if _RANGE.fullmatch(inner):
                return [head + UNKNOWN + tail]
    return [text]


def _expand(word: _Word, st: _State) -> list[_Arg]:
    """The arguments a word becomes: quotes removed, a leading ~, variables and $( … ) filled in
    when known, and {a,b} expanded."""
    template, values = [], []
    for n, (kind, value, quoted) in enumerate(word.parts):
        if kind == "lit":
            text = _MARKER.sub(UNKNOWN, str(value))
            if n == 0 and not quoted and text.startswith("~"):  # ~ and ~user
                head, sep, tail = text.partition("/")
                template.append(_expanduser(head))
                text = sep + tail
            template.append(text if quoted else text.translate(_MARKS))
            continue
        if len(values) > 255:
            return [_arg(UNKNOWN, True)]
        if kind == "psub":  # <( … ): a /dev/fd path whose content is what the command prints
            st.cache["psub"] = st.cache.get("psub", 62) + 1
            text = f"/dev/fd/{st.cache['psub']}"
            out = _output(value, st)
            st.files[_key_path(st, text)] = UNKNOWN if out is None else out
        else:
            text = (
                st.var(str(value))
                if kind == "var"
                else _output(value, st)
                if kind == "sub"
                else None
            )
        if kind == "sub" and text is not None:
            text = text.rstrip("\n")
        if text is not None:
            text = _MARKER.sub(UNKNOWN, text)
        template.append(chr(0xE100 + len(values)))
        if text is None:
            values.append((UNKNOWN, not quoted))
        else:  # an unquoted value is split into words at spaces (marked \ue003 until then)
            values.append((text if quoted else re.sub(r"[ \t\n]+", "\ue003", text), False))
    joined = "".join(template)
    keep_empty = any(
        kind == "lit" or quoted for kind, _, quoted in word.parts
    )  # "" is an argument, $EMPTY is not
    out = []
    results = (_braces(joined) or [UNKNOWN]) if "\ue000" in joined else [joined]
    for text in results:
        split = any(values[ord(m) - 0xE100][1] for m in _SLOT.findall(text))
        filled = _SLOT.sub(lambda m: values[ord(m.group()) - 0xE100][0], text)
        fields = [f for f in filled.split("\ue003") if f] or (
            [""] if keep_empty and len(results) == 1 else []
        )
        for field in fields:  # x{a,}: bash drops the empty word
            out += _glob(field, st, split)
    return out


def _glob(field: str, st: _State, split: bool) -> list[_Arg]:
    """Pathname expansion of the marked * ? [ (no match: the word stays as it is, as in bash)."""
    text = field.translate(_UNMARK)
    if not re.search("[\ue005\ue006]|\ue007.*\\]", field) or UNKNOWN in field:
        return [_arg(text, split)]  # no glob ([ alone, as in `[ -d x ]`, is not one)
    import glob

    pattern = glob.escape(field).translate(_UNMARK)
    if Path(pattern).is_absolute():
        hits = _shell_glob(pattern)
    elif st.cwd == UNKNOWN:
        return [_arg(UNKNOWN, True)]
    else:  # the directory's * ? [ are escaped; the pattern keeps a trailing / (directories only)
        base = st.cwd or "."
        hits = [
            os.path.relpath(h, base)
            for h in _shell_glob(glob.escape(base).rstrip("/") + "/" + pattern)
        ]
    return [_arg(h) for h in sorted(hits)] or [_arg(text, split)]


_MAGIC = re.compile("[*?[]")


def _shell_glob(pattern: str) -> list[str]:
    """glob.glob(pattern): names that start with a dot only for a pattern part that does, a trailing
    / only directories, as the shell expands them (Path.glob does neither)."""
    return list(_glob_parts(pattern, dirs_only=False))


def _glob_parts(pattern: str, dirs_only: bool):
    head, last = os.path.split(pattern)
    if not _MAGIC.search(pattern):
        if os.path.lexists(pattern) if last else _is_dir(head):
            yield pattern
        return
    if not head:
        yield from _glob_names(head, last, dirs_only)
        return
    parents = (
        _glob_parts(head, dirs_only=True) if head != pattern and _MAGIC.search(head) else [head]
    )
    for parent in parents:
        if _MAGIC.search(last):
            names = _glob_names(parent, last, dirs_only)
        elif os.path.lexists(str(Path(parent) / last)) if last else _is_dir(parent):
            names = [last]
        else:
            names = []
        for name in names:
            yield str(Path(parent) / name) + ("" if name else "/")


def _glob_names(parent: str, pattern: str, dirs_only: bool) -> list[str]:
    import fnmatch

    names = []
    try:
        with os.scandir(parent or ".") as entries:
            for entry in entries:
                try:
                    if not dirs_only or entry.is_dir():
                        names.append(entry.name)
                except OSError:
                    pass
    except OSError:
        return []
    if not pattern.startswith("."):
        names = [name for name in names if not name.startswith(".")]
    return fnmatch.filter(names, pattern)


def _output(cmds: list, st: _State) -> str | None:
    """What `$( … )` prints, when it is one pipeline the guard can evaluate (echo, cat <<EOF, pwd, a
    branch query)."""
    body = list(cmds)
    while body and body[-1] == "\n":
        body.pop()
    words = [t for t in body if isinstance(t, _Word)]
    if not words or any(
        isinstance(t, str) and t not in _REDIRECTS and t not in ("|", "|&") for t in body
    ):
        return None
    if any(w.cmds or w.feeds for w in words):
        return None  # one level only: keeps the guard linear
    out = _walk(body, st.copy())[1]
    if out is None and len(words) == len(body) and _name(_text(words[0], st)) in _ENV_TOOLS:
        return ""  # eval "$(ssh-agent -s)": the setup code of a known tool
    return out


def _text(word: _Word, st: _State) -> str:
    return " ".join(_expand(word, st))


# --------------------------------------------------------------------------------------------------
# Interpreter: walk the commands in order, keeping what the shell would know.


class _State:
    """What the shell knows at one point of the script."""

    def __init__(self, cwd: str | None) -> None:
        self.cwd, self.oldpwd, self.dirs = cwd, UNKNOWN, []
        self.vars: dict[str, str | None] = {}
        self.stdin: str | None = None  # after `exec < file`: what later commands read
        # Repository and file state outlives subshells, so copies share these:
        self.config: dict[
            str, object
        ] = {}  # `git config` writes earlier in the script: str, None (unreadable), _UNSET
        self.switches: list[
            tuple[str | None, str | None, object]
        ] = []  # (dir, git dir, target) per switch
        self.files: dict[
            str, str
        ] = {}  # files the script wrote or may have changed: content, or UNKNOWN
        self.depth, self.cache = 0, {}

    def copy(self) -> _State:
        """The state of a subshell: its own directory and variables (the rest is shared, as with
        copy.copy)."""
        new = _State.__new__(_State)
        new.__dict__.update(self.__dict__)
        new.dirs, new.vars = list(self.dirs), dict(self.vars)
        return new

    def var(self, name: str) -> str | None:
        if name in self.vars:
            return self.vars[name]
        if name == "HOME":
            return _expanduser("~")
        if name == "IFS":
            return " \t\n"
        if name == "PWD" and self.cwd != UNKNOWN:
            return self.cwd or str(Path.cwd())
        return None


def _script(text: str, st: _State) -> str | None:
    if st.depth >= _MAX_DEPTH:
        return REASON_UNREADABLE
    st.depth += 1
    try:
        return _run(_Lexer(text).tokens(), st)
    finally:
        st.depth -= 1


def _nested(word: _Word, st: _State) -> str | None:
    """Check the commands a word runs ($( … ), backticks, <( … ), heredoc bodies), each in a
    subshell."""
    for cmds in word.cmds:
        reason = _run(cmds, st.copy())
        if reason:
            return reason
    return None


def _run(tokens: list, st: _State) -> str | None:
    """Check each command of a token list in order, updating st the way the shell would."""
    return _walk(tokens, st)[0]


def _walk(tokens: list, st: _State, stdin: str | None = None) -> tuple[str | None, str | None]:
    """_run, and also what the last command prints when the guard can tell; stdin feeds the first
    command."""
    saved: list = []  # the state to restore at `)`; None for `f()` and `a=( … )`
    words: list[_Word] = []
    feeds: list[list] = []  # >( … ) of the current command: they read what it prints
    # Stdin of a command: what the pipe brings (UNKNOWN when the guard cannot tell what the left
    # side prints), or fed by <<, <<<, < file, < <( … ) or <&n; otherwise what `exec <` set (None:
    # the tool's own stdin).
    redirect, piped, fed, last = "", stdin, _MISSING, None
    writes: list[tuple[str, str, bool]] = []  # (operator, path, gets stdout) of > and >>, …
    for tok in [*tokens, ";"]:
        if isinstance(tok, _Word):
            feeds += tok.feeds
            if not redirect:
                words.append(tok)
                continue
            reason = _nested(
                tok, st
            )  # a redirection target is not an argument, but <( … ) still runs
            if reason:
                return reason, None
            target = _text(tok, st) if redirect not in ("<<", "<<-") else ""
            fd = getattr(redirect, "fd", "") or ("0" if "<" in redirect else "1")
            if fd != "0":
                pass  # 3<notes.txt opens another descriptor: stdin stays
            elif redirect in ("<<", "<<-"):
                fed = _text(tok.body, st) if tok.body is not None else None
            elif redirect == "<<<":
                fed = target + "\n"
            elif redirect in ("<", "<>"):
                content = _file(st, target)
                fed = "" if content is None else content  # a missing file: the command does not run
            elif redirect == "<&":
                fed = None if target == "-" else UNKNOWN  # 0<&3: another descriptor
            if redirect in (">", ">|", ">>", "&>", "&>>", "<>") or (
                redirect == ">&" and not target.isdigit()
            ):
                writes.append((redirect, target, fd == "1"))
            redirect = ""
            continue
        if tok in _REDIRECTS:
            redirect = tok
            continue
        out = None
        if words:
            for w in words:
                reason = _nested(w, st)
                if reason:
                    return reason, None
            args = [a for w in words for a in _expand(w, st)]
            if args == ["exec"] and fed is not _MISSING:
                st.stdin = fed  # exec < file: later commands read it
            stdin_now = fed if fed is not _MISSING else piped if piped is not None else st.stdin
            reason, out = _command(args, st, stdin_now)
            if reason:
                return reason, None
            last = out
        for op, path, stdout in writes:  # echo … > x.sh; bash x.sh (2> and <> get no stdout)
            key, before = _key_path(st, path), _file(st, path) if op in (">>", "&>>", "<>") else ""
            st.files[key] = (
                UNKNOWN
                if out is None or before == UNKNOWN
                else (before or "") + (out if stdout else "")
            )
        for feed in feeds:  # tee >(sh), echo … > >(bash)
            reason = _walk(feed, st.copy(), UNKNOWN if out is None else out)[0]
            if reason:
                return reason, None
        piped = (UNKNOWN if out is None else out) if tok in ("|", "|&") else None
        fed, feeds, writes = _MISSING, [], []
        if tok == "(":
            saved.append(None if words else st)
            st = st if words else st.copy()
        elif tok == ")" and saved:
            st = saved.pop() or st
        words, redirect = [], ""
    return None, last


_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_KEYWORDS = {
    "!",
    "{",
    "}",
    "if",
    "then",
    "else",
    "elif",
    "do",
    "while",
    "until",
    "coproc",
    "fi",
    "done",
    "esac",
}
_STATEMENTS = {"for", "select", "case", "in", "function", "[["}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"}
# Commands that run another command: short options with a value, long options with a value, and how
# many positionals come before the command (timeout DURATION, flock FILE; -1: only a -c script, as
# for su).
_WRAPPERS = {
    "command": ("", (), 0),
    "builtin": ("", (), 0),
    "nohup": ("", (), 0),
    "noglob": ("", (), 0),
    "nocorrect": ("", (), 0),
    "exec": ("a", (), 0),
    "time": ("fo", ("--format", "--output"), 0),
    "nice": ("n", ("--adjustment",), 0),
    "ionice": ("cnpPu", ("--class", "--classdata", "--pid", "--pgid", "--uid"), 0),
    "timeout": ("sk", ("--signal", "--kill-after"), 1),
    "gtimeout": ("sk", ("--signal", "--kill-after"), 1),
    "stdbuf": ("ioe", ("--input", "--output", "--error"), 0),
    "caffeinate": ("tw", (), 0),
    "taskset": ("", (), 1),
    "chrt": ("TPD", (), 1),
    "doas": ("uC", (), 0),
    "env": ("uCSP", ("--unset", "--chdir", "--split-string"), 0),
    "sudo": (
        "ugCDhprtTUR",
        (
            "--user",
            "--group",
            "--close-from",
            "--chdir",
            "--host",
            "--prompt",
            "--role",
            "--type",
            "--command-timeout",
            "--other-user",
            "--chroot",
        ),
        0,
    ),
    "flock": ("wEc", ("--timeout", "--wait", "--conflict-exit-code", "--command"), 1),
    "script": (
        "tTEIOBmco",
        (
            "--command",
            "--log-in",
            "--log-out",
            "--log-io",
            "--log-timing",
            "--echo",
            "--logging-format",
            "--output-limit",
        ),
        1,
    ),
    "su": (
        "csgGw",
        (
            "--command",
            "--session-command",
            "--shell",
            "--group",
            "--supp-group",
            "--whitelist-environment",
        ),
        -1,
    ),
    "runuser": (
        "csgGw",
        (
            "--command",
            "--session-command",
            "--shell",
            "--group",
            "--supp-group",
            "--whitelist-environment",
        ),
        -1,
    ),
}
_SCRIPT_OPTS = {
    "-c",
    "--command",
    "--session-command",
}  # flock, script, su, runuser: a shell command line
_CHDIR = {("env", "-C"), ("env", "--chdir"), ("sudo", "-D"), ("sudo", "--chdir")}
# Tools that start a command named later on their line. Per tool: the subcommands that do it ("|"
# between choices, "" when the command follows the options), options with a value, options whose
# value is a shell command line, and the positionals before the command (-1: none, only a script
# option; -2: only after `--`). A command after `--` always counts. Anything these miss is still
# caught by _backstop.
_UV_VALUES = (
    "-p --python -w --with --with-editable --with-requirements --project --directory "
    "--env-file --extra --group --only-group --no-group --package -i --index-url --index "
    "--default-index --extra-index-url -f --find-links --cache-dir --config-file --color "
    "--python-preference --python-platform --resolution --prerelease --exclude-newer --link-mode "
    "--refresh-package --reinstall-package -P --upgrade-package --no-binary-package "
    "--no-build-package --keyring-provider --index-strategy -C --config-setting "
    "--allow-insecure-host --from"
)
_NPM_VALUES = (
    "-p --package --shell --registry --prefix --userconfig --cache -w --workspace --loglevel"
)
_RUNNERS = {
    "uv": ("run|tool run", _UV_VALUES, "", 0),
    "uvx": ("", _UV_VALUES, "", 0),
    "npx": ("", _NPM_VALUES, "-c --call", 0),
    "npm": ("exec|x", _NPM_VALUES, "-c --call", 0),
    "pnpm": ("exec|dlx", "--package -F --filter -C --dir --reporter --loglevel", "", 0),
    "yarn": ("exec|dlx", "-p --package", "", 0),
    "bunx": ("", "-p --package", "", 0),
    "poetry": ("run", "-C --directory -P --project", "", 0),
    "pipenv": ("run", "--python --pypi-mirror", "", 0),
    "pdm": ("run", "-p --project -L --lockfile", "", 0),
    "hatch": ("run|env run", "-e --env --data-dir --cache-dir", "", 0),
    "rye": ("run", "--pyproject", "", 0),
    "pixi": ("run|exec", "-e --environment --manifest-path -s --spec", "", 0),
    "conda": ("run", "-n --name -p --prefix --cwd", "", 0),
    "mamba": ("run", "-n --name -p --prefix --cwd", "", 0),
    "micromamba": ("run", "-n --name -p --prefix --cwd", "", 0),
    "mise": ("exec|x", "-C --cd -j --jobs", "-c --command", -2),
    "rtx": ("exec|x", "-C --cd -j --jobs", "-c --command", -2),
    "asdf": ("exec", "", "", 0),
    "direnv": ("exec", "", "", 1),
    "bundle": ("exec", "--gemfile", "", 0),
    "devbox": ("run", "-c --config -e --env --env-file", "", 0),
    "dotenv": ("|run", "-e -v -c -p -f --file", "", 0),
    "op": ("run", "--env-file", "", 0),
    "doppler": ("run", "-p --project -c --config --token --scope", "--command", 0),
    "aws-vault": ("exec", "-d --duration -r --region -t --mfa-token --prompt", "", 1),
    "nix-shell": ("", "-I --arg --argstr -p --packages -A --attr --option", "--run --command", -1),
    "nix": (
        "develop|shell",
        "--override-input --option --profile",
        "",
        -1,
    ),  # its -c/--command: see _runner
    "setsid": ("", "", "", 0),
    "unbuffer": ("", "", "", 0),
    "chronic": ("", "", "", 0),
    "busybox": ("", "", "", 0),
    "strace": ("", "-o -e -p -s -u -E -a -b -I -O -P -S -X", "", 0),
    "ltrace": ("", "-o -e -p -s -u -n -a -A -D -F -l -x", "", 0),
    "valgrind": ("", "", "", 0),
    "xvfb-run": (
        "",
        "-n --server-num -s --server-args -f --auth-file -e --error-file -w --wait",
        "",
        0,
    ),
    "ssh-agent": ("", "-a -E -t -O -P", "", 0),
    "proxychains": ("", "-f", "", 0),
    "proxychains4": ("", "-f", "", 0),
    "torsocks": ("", "-u -p -a -P", "", 0),
    "screen": ("", "-c -e -h -p -S -T -s", "", 0),  # -X: see _runner
    "entr": ("", "", "", 0),
    "firejail": ("", "", "", 0),
    "prlimit": ("", "--pid", "", 0),  # entr -s: see _runner
    "systemd-run": (
        "",
        "-p --property -E --setenv -u --unit --uid --gid --nice --working-directory -M "
        "--machine -H --host --description --slice",
        "",
        0,
    ),
}
_INTERPRETER = re.compile(
    r"(python|pypy)[0-9.]*|node|nodejs|bun|deno|perl|ruby|php|Rscript|lua[0-9.]*|osascript"
)
_CODE_OPT = re.compile(
    r"-[A-Za-z]*[ceEpr]|--eval|--print"
)  # python -c, node -e/-p, perl -ne, php -r, …
# Commands whose arguments and stdin are only data: the backstop does not read git commands into
# them.
_DATA = {
    "echo",
    "printf",
    "print",
    "grep",
    "egrep",
    "fgrep",
    "rg",
    "ag",
    "ack",
    "cat",
    "tac",
    "tee",
    "head",
    "tail",
    "less",
    "more",
    "wc",
    "sort",
    "uniq",
    "cut",
    "tr",
    "column",
    "nl",
    "fold",
    "fmt",
    "ls",
    "stat",
    "file",
    "touch",
    "mkdir",
    "rmdir",
    "rm",
    "cp",
    "mv",
    "ln",
    "chmod",
    "chown",
    "man",
    "which",
    "type",
    "whereis",
    "whatis",
    "apropos",
    "info",
    "help",
    "test",
    "[",
    "true",
    "false",
    ":",
    "jq",
    "yq",
    "curl",
    "wget",
    "gh",
    "diff",
    "cmp",
    "base64",
    "md5",
    "md5sum",
    "shasum",
    "sha1sum",
    "sha224sum",
    "sha256sum",
    "sha384sum",
    "sha512sum",
    "b2sum",
    "cksum",
    "basename",
    "dirname",
    "realpath",
    "readlink",
    "date",
    "sleep",
    "open",
    "pbcopy",
    "say",
    "code",
    "brew",
    "export",
    "declare",
    "typeset",
    "local",
    "readonly",
    "unset",
    "cd",
    "pushd",
    "popd",
    "alias",
    "unalias",
}
# Tools whose `eval "$(tool …)"` / `source <(tool …)` output is trusted setup code.
_ENV_TOOLS = {
    "ssh-agent",
    "pyenv",
    "rbenv",
    "nodenv",
    "jenv",
    "goenv",
    "direnv",
    "brew",
    "conda",
    "mamba",
    "micromamba",
    "starship",
    "zoxide",
    "fnm",
    "mise",
    "rtx",
    "keychain",
    "opam",
    "luarocks",
    "kubectl",
    "helm",
    "gh",
    "npm",
    "pip",
    "pip3",
    "uv",
    "poetry",
    "rustup",
    "docker-machine",
    "minikube",
    "gcloud",
    "aws",
}
# Commands that do not write the files they name (the rest may: their files count as changed).
_READERS = {
    "echo",
    "printf",
    "print",
    "grep",
    "egrep",
    "fgrep",
    "rg",
    "ag",
    "ack",
    "cat",
    "tac",
    "head",
    "tail",
    "less",
    "more",
    "wc",
    "sort",
    "uniq",
    "cut",
    "tr",
    "column",
    "nl",
    "fold",
    "fmt",
    "ls",
    "stat",
    "file",
    "touch",
    "chmod",
    "chown",
    "man",
    "which",
    "type",
    "whereis",
    "test",
    "[",
    "true",
    "false",
    ":",
    "jq",
    "yq",
    "diff",
    "cmp",
    "base64",
    "md5",
    "md5sum",
    "shasum",
    "sha256sum",
    "basename",
    "dirname",
    "realpath",
    "readlink",
    "cd",
    "pushd",
    "popd",
    "export",
    "source",
    ".",
    "eval",
    "tee",
    *_SHELLS,
}  # tee: its writes are modelled
_GIT_WRITES = {
    "checkout",
    "restore",
    "switch",
    "reset",
    "stash",
    "apply",
    "am",
    "mv",
    "merge",
    "pull",
    "rebase",
    "cherry-pick",
    "revert",
    "show",
}
# Commands whose stdin the precise reading already checks (or that only read it as data).
_READS_STDIN = {"git", "xargs", "parallel", "at", "batch", "source", ".", *_SHELLS}
# Settings and variables whose value git (or a pager, an editor, ssh) runs as a command.
_COMMAND_SETTINGS = {
    "core.pager",
    "core.editor",
    "core.sshcommand",
    "core.fsmonitor",
    "core.askpass",
    "credential.helper",
    "diff.external",
    "sequence.editor",
    "gpg.program",
    "GIT_PAGER",
    "PAGER",
    "GIT_EDITOR",
    "EDITOR",
    "VISUAL",
    "GIT_SEQUENCE_EDITOR",
    "GIT_SSH_COMMAND",
    "GIT_EXTERNAL_DIFF",
    "GIT_ASKPASS",
    "SSH_ASKPASS",
}


def _name(arg: str) -> str:
    """The command a word names: its basename; "git" for git, hub, zsh's =git, the dashed builtins
    in git's exec-path (`$(git --exec-path)/git-push`), and a name the guard cannot read."""
    base = (arg[1:] if arg.startswith("=") else arg).rpartition("/")[2]
    return "git" if UNKNOWN in base or base == "hub" or _dashed(base) else base


def _git_subcommand(rest: list[_Arg]) -> str:
    """The subcommand word of a git argv that comes after `git`: past -C dir, -c k=v, --git-dir dir,
    …"""
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        i += 2 if rest[i] in _GLOBAL_WITH_VALUE else 1
    return rest[i] if i < len(rest) else ""


def _dashed(arg: str) -> str | None:
    """`git-push` → `push`: git's builtins also exist as programs in its exec-path."""
    base = arg.rpartition("/")[2]
    return base[4:] if base.startswith("git-") and base[4:] in _BUILTINS | _HOOKED else None


def _command(args: list[_Arg], st: _State, stdin: str | None) -> tuple[str | None, str | None]:
    """Check one expanded simple command; return (reason, what it prints when the guard can tell).
    The precise reading comes first, then the backstop."""
    final: list[str] = []
    reason, out = _dispatch(args, st, stdin, final)
    reason = reason or _backstop(args, final[-1] if final else "", st, stdin)
    if not reason:
        _touch(args, final[-1] if final else "", st)
    return reason, out


def _backstop(args: list[_Arg], name: str, st: _State, stdin: str | None) -> str | None:
    """A net under the precise reading, for runners and options it does not model. Each later word
    that names git (`git`, `/usr/bin/git`, `git-push`, a glob or brace that expands to it, or an
    unreadable word right before push/commit/…) starts a candidate git command line; a word that
    holds a git command line (`… 'git push …'`) and a known stdin are read as scripts. A candidate
    that would be blocked blocks the command, except in commands whose arguments are data (echo,
    grep, …); a candidate whose subcommand cannot be read, or a script whose push cannot be read,
    does not."""
    if name in _DATA:
        return None
    for k in range(1, len(args)):
        word, rest = (
            args[k].partition("=")[2] or args[k],
            list(args[k + 1 :]),
        )  # --cmd=git push …: the value
        if (UNKNOWN in word and _git_subcommand(rest) not in _HOOKED | {"send-pack"}) or _name(
            word
        ) != "git":
            continue  # an unreadable word counts as git only before push, commit, …
        sub = _dashed(word) if UNKNOWN not in word else None
        rest = [_arg(sub), *rest] if sub else rest
        reason = _git(rest, st.copy(), {})[0]
        if reason and not (reason == REASON_UNREADABLE and _unreadable(_git_subcommand(rest))):
            return reason
    for word in (
        args[1:] if name != "git" else ()
    ):  # git's own arguments are read precisely (-m "…" is text)
        for text in {word, word.partition("=")[2]}:
            if re.search(r"\s", text) and re.search(r"\bgit\b", text):
                reason = _script(text, st.copy())
                if reason and reason != REASON_UNREADABLE:
                    return reason
    if stdin is not None and name not in _READS_STDIN and not _INTERPRETER.fullmatch(name):
        return _script(stdin, st.copy())
    return None


def _dispatch(
    args: list[_Arg], st: _State, stdin: str | None, final: list[str]
) -> tuple[str | None, str | None]:
    """The precise reading of one simple command; `final` gets the name of the command that really
    runs."""
    env: dict[str, str | None] = {}
    while True:
        while args and _ASSIGN.match(args[0]):  # FOO=1 cmd
            name, _, value = args[0].partition("=")
            env[name.rstrip("+")] = None if UNKNOWN in value or name.endswith("+") else value
            args = args[1:]
        reason = _side_commands(env, st)
        if reason:
            return reason, None
        if not args:
            st.vars.update(env)
            return None, None
        name = _name(args[0])
        final.append(name)
        if name in _KEYWORDS:
            args = args[1:]
            continue
        if name in _WRAPPERS:
            kind, value, st = _unwrap(name, args[1:], st)
        elif name in _RUNNERS:
            kind, value = _runner(name, args)
        else:
            break
        if kind == "script":
            return _script(value, st.copy()), None
        if kind is None:
            return None, None
        args = value
    rest = args[1:]
    if name in _STATEMENTS:
        return None, None
    if name == "git":
        sub = _dashed(args[0])
        return _git([_arg(sub), *rest] if sub else rest, st, env)
    if name in _SHELLS:
        return _shell(rest, st, stdin), None
    if _INTERPRETER.fullmatch(name):
        return _interpreter(name, rest, st, stdin), None
    if name == "eval":
        return _run_script(" ".join(rest), st, [_arg("eval")], same_shell=True), None
    if name in ("source", ".") and rest:  # source file, . <( … ), source /dev/stdin
        text = stdin if rest[0] in _STDIN_PATHS else _script_file(st, rest[0])
        return _run_script(text, st, list(rest), same_shell=True), None
    if name == "xargs":
        return _xargs(rest, st, stdin), None
    if name == "parallel":
        return _parallel(rest, st, stdin), None
    if name == "watch":
        return _watch(rest, st), None
    if name == "find":
        return _find(rest, st), None
    if name in ("fd", "fdfind"):  # fd … -x cmd {}
        k = next((k for k, a in enumerate(rest) if a in ("-x", "--exec", "-X", "--exec-batch")), -1)
        return (
            _command([_arg(UNKNOWN) if a == "{}" else a for a in rest[k + 1 :]], st.copy(), None)[0]
            if k >= 0
            else None
        ), None
    if name in ("awk", "gawk", "mawk", "nawk"):  # system("…") in the program
        k = 0
        while k < len(rest) and rest[k].startswith("-") and rest[k] != "-":
            k += 2 if rest[k] in ("-F", "-v", "-f") else 1
        return (_code(rest[k], st, "awk") if k < len(rest) and "-f" not in rest else None), None
    if name in ("at", "batch"):  # the job's shell commands come from stdin or -f file
        k = rest.index("-f") if "-f" in rest[:-1] else -1
        return _run_script(
            _script_file(st, rest[k + 1]) if k >= 0 else stdin, st, [_arg("sh")]
        ), None
    if name == "trap" and rest:  # trap 'cmd' EXIT runs cmd later in this shell
        return _script(rest[0], st.copy()), None
    if name == "tmux":  # new-session 'cmd', send-keys 'cmd' Enter: shell command lines
        for a in rest:
            reason = _script(a, st.copy())
            if reason:
                return reason, None
        return None, None
    if name in ("cd", "pushd", "popd"):
        _cd(name, rest, st)
    elif name in ("export", "declare", "typeset", "local", "readonly"):
        new = {
            a.partition("=")[0]: (None if UNKNOWN in a else a.partition("=")[2])
            for a in rest
            if _ASSIGN.match(a)
        }
        reason = _side_commands(new, st)
        if reason:
            return reason, None
        st.vars.update(new)
    elif name == "unset":
        st.vars.update({a: "" for a in rest if _NAME.fullmatch(a)})
    elif name == "echo" and not any(UNKNOWN in a for a in rest):
        end = "\n"  # echo ends its line, so two writes to a script are two lines
        while rest and re.fullmatch(r"-[neE]+", rest[0]):
            if "e" in rest[0] and any("\\" in a for a in rest[1:]):
                return None, None
            end = "" if "n" in rest[0] else end
            rest = rest[1:]
        return None, " ".join(rest) + end
    elif (
        name == "printf"
        and rest
        and rest[0] in ("%s", "%s\\n")
        and len(rest) == 2
        and UNKNOWN not in rest[1]
    ):
        return None, rest[1] + ("\n" if rest[0] == "%s\\n" else "")
    elif name == "printf" and len(rest) == 1 and not re.search(f"[%{UNKNOWN}]", rest[0]):
        return None, re.sub(
            r"\\([nt\\])", lambda e: {"n": "\n", "t": "\t"}.get(e[1], e[1]), rest[0]
        )
    elif name == "tee":  # tee x.sh <<< '…' writes the file and passes stdin on; -a appends
        append = any(
            len(a) > 2 and "--append".startswith(a) if a.startswith("--") else "a" in a[1:]
            for a in rest
            if a.startswith("-")
        )
        for a in rest:
            if not a.startswith("-") and UNKNOWN not in a:
                before = _file(st, a) if append else ""
                unknown = stdin is None or UNKNOWN in (stdin, before)
                st.files[_key_path(st, a)] = UNKNOWN if unknown else (before or "") + stdin
        return None, stdin
    elif name == "cat" and not any(
        a.startswith("-") and a != "-" for a in rest
    ):  # cat <<EOF | sh, cat x.sh | sh
        parts = [stdin if a == "-" else _file(st, a) for a in rest or ["-"]]
        return None, None if None in parts or UNKNOWN in parts else "".join(
            parts
        )  # a missing file: unknown
    elif name == "pwd" and st.cwd != UNKNOWN:
        return None, st.cwd or str(Path.cwd())
    elif "/" in args[0]:  # ./deploy.sh: the kernel runs the script with its #! interpreter
        return _exec_file(args, st), None
    return None, None


def _exec_file(args: list[_Arg], st: _State) -> str | None:
    """A script file run as a command: shell scripts are read as scripts, python/node/… ones as
    code. A large file is taken for a program (./configure, a bundled CLI) and not read."""
    key = _key_path(st, args[0])
    if key not in st.files and _is_file(key) and Path(key).stat().st_size > _MAX_SCRIPT:
        return None
    text = _file(st, args[0])
    if text is None or (text == UNKNOWN and args[0].startswith("/dev/")):
        return None
    first = text.split("\n", 1)[0] if text != UNKNOWN else ""
    interpreter = (
        first[2:].split()[-1].rpartition("/")[2]
        if first.startswith("#!") and first[2:].split()
        else "sh"
    )
    if _INTERPRETER.fullmatch(interpreter):
        return _interpreter(interpreter, [args[0]], st, None)
    if interpreter in _SHELLS or text == UNKNOWN:
        return _run_script(text, st, list(args))
    return None


def _long_option(opt: str, known) -> str:
    """getopt_long takes any unambiguous prefix of a long option."""
    if opt in known or not opt.startswith("--"):
        return opt
    hits = [k for k in known if k.startswith(opt)]
    return hits[0] if len(hits) == 1 else opt


def _unwrap(name: str, rest: list[_Arg], st: _State) -> tuple[str | None, object, _State]:
    """Strip a wrapper and its options: ("argv", the command it runs, state), ("script", a shell
    command line, state), or (None, None, state) when it runs nothing the guard can see."""
    short, long_, skip = _WRAPPERS[name]
    i = 0
    while i < len(rest) and ((rest[i].startswith("-") and rest[i] != "-") or skip < 0):
        opt, value = rest[i], None
        i += 1
        if opt == "--":
            break
        if not opt.startswith("-") or opt == "-":
            continue  # su's user name and `-`: -c may come after them
        if opt.startswith("--"):
            opt, eq, value = opt.partition("=")
            opt = _long_option(opt, long_)
            if opt in long_ and not eq:
                value = rest[i] if i < len(rest) else ""
                i += 1
        else:
            for j, ch in enumerate(opt[1:], 1):
                if name == "command" and ch in "vV":
                    return None, None, st  # command -v only prints
                if ch in short:
                    opt, value = "-" + ch, opt[j + 1 :]
                    if not value:
                        value = rest[i] if i < len(rest) else ""
                        i += 1
                    break
        if opt in _SCRIPT_OPTS and value is not None and (skip < 0 or name in ("flock", "script")):
            return "script", value, st
        if (name, opt) in _CHDIR and value is not None:
            st = st.copy()
            st.cwd = _join(st.cwd, value)
        elif name == "env" and opt in ("-S", "--split-string") and value is not None:
            split = [
                a for w in _Lexer(value).tokens() if isinstance(w, _Word) for a in _expand(w, st)
            ]
            rest = rest[:i] + split + rest[i:]
    if skip < 0:
        return None, None, st  # su without -c: an interactive shell
    rest = rest[i + skip :]
    if rest[:1] and rest[0] in _SCRIPT_OPTS and name in ("flock", "script"):  # flock FILE -c 'cmd'
        return ("script", rest[1], st) if len(rest) > 1 else (None, None, st)
    return ("argv", rest, st) if rest else (None, None, st)


def _runner(name: str, args: list[_Arg]) -> tuple[str | None, object]:
    """Find the command a runner starts: ("argv", its words), ("script", a shell command line), or
    (None, None) when this use of the tool runs none."""
    paths, values, scripts, skip = _RUNNERS[name]
    values, scripts = set(values.split()), set(scripts.split())
    choices = [p.split() for p in paths.split("|")] if paths else [[]]
    words, i = [], 1
    while i < len(args):
        a = args[i]
        if a == "--":
            return ("argv", list(args[i + 1 :])) if words in choices else (None, None)
        if a.startswith("-") and a != "-":
            if (
                name == "nix" and a in ("-c", "--command") and words in choices
            ):  # nix develop -c cmd args
                return "argv", list(args[i + 1 :])
            if name == "screen" and a == "-X":  # screen -X stuff 'cmd\n' types into a session
                return "script", "\n".join(args[i + 1 :])
            key, eq, value = a.partition("=")
            if not a.startswith("--") and a[:2] in values | scripts and len(a) > 2:
                key, eq, value = a[:2], "=", a[2:]  # -p3.12
            key = _long_option(key, values | scripts)
            if key in values | scripts and not eq:
                value = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            if key in scripts:
                return "script", value
            if (
                name == "entr" and "s" in a[1:] and not a.startswith("--")
            ):  # entr -s 'cmd' runs through a shell
                return ("script", args[i + 1]) if i + 1 < len(args) else (None, None)
            i += 1
            continue
        if any(c[: len(words)] == words and c[len(words) : len(words) + 1] == [a] for c in choices):
            words.append(str(a))  # the subcommand (uv run, uv tool run)
            i += 1
            continue
        if words not in choices:
            return None, None  # another subcommand (uv pip install …): nothing runs
        if (
            skip < 0
        ):  # positionals that are not the command (mise tools, nix-shell files): keep looking
            i += 1
            continue
        i += skip
        if args[i : i + 1] == ["--"]:
            i += 1
        return ("argv", list(args[i:])) if i < len(args) else (None, None)
    return None, None


def _shell(rest: list[_Arg], st: _State, stdin: str | None) -> str | None:
    """A shell gets its script from -c, from a script file (on disk, written earlier in this command
    line, or <( … )), or from stdin (a pipe, a heredoc, a here-string, < file, < <( … ), exec <). A
    script the guard cannot read is refused; a shell with no script but the tool's own stdin is
    not."""
    i, has_c, has_s = 0, False, False
    while i < len(rest) and rest[i][:1] in "-+" and rest[i] not in ("-", "+"):
        opt = rest[i]
        i += 1
        if opt == "--":
            break
        if opt in ("--rcfile", "--init-file") or (not opt.startswith("--") and opt[-1] in "oO"):
            i += 1  # -o pipefail, -O extglob
        elif not opt.startswith("--"):
            has_c, has_s = has_c or "c" in opt[1:], has_s or "s" in opt[1:]
    if has_c:
        return (
            _run_script(rest[i], st, list(rest[i + 1 :]) or [_arg("sh")]) if i < len(rest) else None
        )
    if i < len(rest) and not has_s and rest[i] not in _STDIN_PATHS:
        return _run_script(_script_file(st, rest[i]), st, list(rest[i:]))  # bash ./x.sh args
    return _run_script(stdin, st, [_arg("sh"), *rest[i + (0 if has_s else 1) :]])


def _lang(name: str) -> str:
    """The language family of an interpreter, for the code rules below."""
    for prefix, lang in (
        ("python", "python"),
        ("pypy", "python"),
        ("node", "js"),
        ("bun", "js"),
        ("deno", "js"),
        ("perl", "perl"),
        ("ruby", "ruby"),
        ("php", "php"),
        ("lua", "lua"),
    ):
        if name.startswith(prefix):
            return lang
    return "awk" if name.endswith("awk") else "other"


def _interpreter(name: str, rest: list[_Arg], st: _State, stdin: str | None) -> str | None:
    """Inline code of python -c, node -e, perl -e, …, a script file, or a script fed on stdin."""
    codes = [rest[k + 1] for k in range(len(rest) - 1) if _CODE_OPT.fullmatch(rest[k])]
    if name == "deno" and rest[:1] == ["eval"]:
        codes += rest[1:2]
    script = next((a for a in rest if not a.startswith("-")), "-")
    if not codes and "-m" not in rest:  # python script.py, python - < <( … ), node <<EOF
        codes = [stdin if script in _STDIN_PATHS else _script_file(st, script)]
    for code in codes:
        if code is not None and not code.replace(UNKNOWN, "").strip():
            return REASON_UNREADABLE if UNKNOWN in code else None
        reason = _code(code, st, _lang(name)) if code else None
        if reason:
            return reason
    return None


def _literals(code: str):
    """String literals in code: (start, end, prefix, text). Quotes '…' and "…" end at the line;
    triple quotes and backticks may span lines."""
    i, n = 0, len(code)
    while i < n:
        if code[i] not in "\"'`":
            i += 1
            continue
        quote = code[i : i + 3] if code[i : i + 3] in ('"""', "'''") else code[i]
        j = i + len(quote)
        while (
            j < n
            and not code.startswith(quote, j)
            and (len(quote) == 3 or quote == "`" or code[j] != "\n")
        ):
            j += 2 if code[j] == "\\" else 1
        if not code.startswith(quote, j):
            i += 1  # not closed: not a literal
            continue
        prefix = re.search(r"[fFrRbBuU]{0,2}$", code[max(0, i - 2) : i])[0]
        yield i - len(prefix), j + len(quote), prefix, code[i + len(quote) : j]
        i = j + len(quote)


# Code rules. Interpreter code is a full language, so the guard does not chase spellings: it reads
# only code that can start a process (_SPAWN), joins the string literals the way the language joins
# them and checks the git command lines that come out (rule a), and refuses code that also runs or
# decodes text it cannot read (rule b).
_SPAWN = {
    "python": r"\bos\.(system|popen|exec\w*|spawn\w*|posix_spawn\w*|startfile)\b|\bsubprocess\b"
    r"|\bpty\.spawn|\bcommands\.\w+|create_subprocess_\w+|\bpexpect\b|\bplumbum\b",
    "js": r"\bchild_process\b|\bexeca\b|\b(exec|execSync|execFile\w*|spawn\w*|fork)\s*\("
    r"|\bBun\.(spawn\w*|\$)|\bDeno\.(run|Command)\b|\$`",
    "perl": r"\b(system|exec)\b|`|\bqx\s*\W|\bopen\s*\(?[^;]*['\"]\s*-?\||\bIPC::",
    "ruby": r"\b(system|exec|spawn)\b|`|%x\W|\bIO\.popen|\bOpen3\b|\bProcess\.spawn"
    r"|\bopen\s*\(\s*['\"]\|",
    "php": r"\b(exec|shell_exec|system|passthru|proc_open|popen|pcntl_exec)\s*\(|`",
    "lua": r"\b(os\.execute|io\.popen)\b",
    "awk": r"\bsystem\s*\(|\|\s*getline|\|\s*\"",
    "other": r"\b(system|popen|spawn\w*|exec\w*|shell)\b",
}
_DYNAMIC_ANY = (
    r"b64decode|base64\.decode|decode_base64|base64_decode|Base64\.decode|\batob\s*\("
    r"|Buffer\.from\s*\([^)]*['\"](base64|hex)|codecs\.(decode|encode)\s*\(|rot.?13"
    r"|zlib\.decompress|gzinflate|gzuncompress"
    r"|fromhex|hex2bin|\bunhexlify|\bchr\b|fromCharCode|\bpack\s*\(|\bunpack\b|marshal\.loads"
    r"|pickle\.loads|\[\s*::\s*-1\s*\]|\breversed\s*\(|\.reverse\b|\bstrrev\b"
    r"|string\.(reverse|char)"
)
# Code that runs code built at run time: it can start a process too, and the guard cannot read what
# it runs.
_EVAL = {
    "python": r"(?<![\w.])(eval|exec|compile)\s*\(|__import__\s*\(|import_module\s*\(\s*[^'\"\s)]"
    r"|getattr\s*\(\s*(os|subprocess|pty|commands|shutil)\b",
    "js": r"(?<![\w.])(eval|Function)\s*\(|new\s+Function|\bvm\.\w*[rR]un\w*"
    r"|require\s*\(\s*[^'\"`\s)]",
    "perl": r"\beval\s*[^\s{]|\beval\s*$",
    "ruby": r"\b(eval|instance_eval|class_eval|module_eval)\b"
    r"|\b(send|public_send|__send__)\s*\(?\s*[^:\s'\"]",
    "php": r"\beval\s*\(|create_function|call_user_func|\$\w+\s*\(",
    "lua": r"\bload(string)?\s*\(",
    "awk": r"(?!)",
    "other": r"\beval\b",
}
_PLACEHOLDER = re.compile(r"%[-+ #0-9.]*[sdrifx]|\{[^{}]*\}")
_GAP_CONCAT = re.compile(
    r"(?:\s|\\\n)*(?:\+|\.\.?)?(?:\s|\\\n)*"
)  # "a" "b", "a" + "b", 'a' . 'b', "a" .. "b"
_GAP_ITEM = re.compile(
    r"\s*,\s*[\[(]?\s*"
)  # ["git", "push"], system("git", "push"), execFile('git', ['push'])
_GAP_FORMAT = re.compile(
    r"\s*%\s*\(?\s*|\.format\(\s*"
)  # "git %s" % "push", "git {}".format("push")
_GAP_JOIN = re.compile(r"\.join\(\s*[\[(]\s*")  # " ".join(["git", "push"])


def _literal_text(raw: str, prefix: str) -> str:
    """A literal's value: escapes decoded; {x}, ${x}, #{x} filled in when x is a literal, else
    unreadable."""
    raw = raw.replace("\\\n", "")  # a backslash-newline continues the literal
    text = raw if "r" in prefix.lower() else _ANSI_ESCAPE.sub(_ansi_c, raw)

    def inner(m: re.Match) -> str:
        lit = re.fullmatch(r"\s*(['\"])(.*)\1\s*", m.group(1))
        return lit.group(2) if lit else UNKNOWN

    if "f" in prefix.lower():
        text = re.sub(r"(?<!\{)\{([^{}]*)\}(?!\})", inner, text)
    return re.sub(r"[$#]\{([^}]*)\}", inner, text)


def _segments(code: str) -> list[tuple[int, int, str, bool]]:
    """The text the code's string literals make once the language joins them: adjacent literals, + .
    .., % and .format with literal arguments, "sep".join([…]), and argv lists (as words), with where
    it starts and ends and whether it is an argv list. A part that is not a literal becomes
    UNKNOWN."""
    code = re.sub(
        r"\b(?:qx|%x)\s*(?:\{([^}]*)\}|\(([^)]*)\)|/([^/]*)/)",
        lambda m: "`" + "".join(g or "" for g in m.groups()) + "`",
        code,
    )  # perl qx{…}, ruby %x(…)
    segs, cur, mode, sep, last, end0, begin, argv = [], None, "", " ", "", 0, 0, False
    for start, end, prefix, raw in _literals(code):
        text, gap = _literal_text(raw, prefix), code[end0:start]
        if cur is None:
            cur, begin, argv = text, start, False
        elif _GAP_FORMAT.fullmatch(gap) or (
            mode == "fmt" and re.fullmatch(r"\s*,\s*", gap) and _PLACEHOLDER.search(cur)
        ):
            cur, mode = _PLACEHOLDER.sub(lambda _m, text=text: text, cur, count=1), "fmt"
        elif _GAP_JOIN.fullmatch(gap):
            cur, sep, mode = cur[: len(cur) - len(last)] + text, last, "join"
        elif mode == "join" and re.fullmatch(r"\s*,\s*", gap):
            cur += sep + text
        elif _GAP_CONCAT.fullmatch(gap):
            cur, mode = cur + text, ""
        elif _GAP_ITEM.fullmatch(gap):
            cur, mode, argv = cur + " " + text, "", True
        else:
            segs.append((begin, end0, _close_segment(cur, code, end0), argv))
            cur, mode, begin, argv = (
                (UNKNOWN if re.search(r"(\+|\.\.?)\s*$", gap) else "") + text,
                "",
                start,
                False,
            )
        last, end0 = text, end
    if cur is not None:
        segs.append((begin, end0, _close_segment(cur, code, end0), argv))
    return segs


def _close_segment(seg: str, code: str, end: int) -> str:
    """What follows a segment: a variable joined to it (+ x, % x, .format(x), , x in a list) is
    unreadable."""
    after = code[end : end + 80]
    if re.match(r"\s*%|\.format\(", after):
        seg = _PLACEHOLDER.sub(UNKNOWN, seg)
    if re.match(r"\s*(\+|\.\.?(?![\w(]))", after):
        seg += UNKNOWN  # "git push origin " + branch
    elif re.match(r"\s*[\])]\s*\+", after):
        seg += " " + UNKNOWN  # ["git", "commit"] + args: any number of words
    elif re.match(r"\s*,\s*(?![\w.]+\s*=(?!=))[^\s\])},'\"`]", after):
        seg += ' "' + UNKNOWN + '"'  # ["git", "push", "origin", branch]: one word
    return seg


# A literal that starts a command line: [sudo|env|…] [cd dir &&] git …, or a shell.
_COMMANDISH = re.compile(
    rf"[\s\"{UNKNOWN}]*(?:(?:sudo|env|exec|command|nohup|time)\s+|cd\s+\S+\s*(?:&&|;)\s*)*"
    r"(?:\S*/)?(?:git|git-[a-z-]+|hub|sh|bash|zsh|dash)\b"
)
_GIT_ARGS = re.compile(
    r"\s*(push|commit|merge|pull|rebase|am|cherry-pick|send-pack|config|switch|checkout)\b"
)


def _code(code: str, st: _State, lang: str = "other") -> str | None:
    """Code in another language.
    (c) Code that cannot start a process (and does not run code it builds) passes.
    (a) Code that can: its string literals are joined the way the language joins them
        (_segments), and each one that starts a command line (git …, cd x && git …, sh -c …) is
        checked like a shell command. Next to a git helper (run("git", *args)), literals that start
        with push, commit, … are checked as its arguments.
    (b) Code that runs code it builds (eval, exec, __import__, new Function, …), or that decodes,
        reverses or assembles from characters the text it passes to a process, is refused as
        unreadable."""
    code = code[:_MAX_SCRIPT]
    evals = re.search(_EVAL.get(lang, _EVAL["other"]), code)
    if not evals and not re.search(_SPAWN.get(lang, _SPAWN["other"]), code):
        return None
    code = _with_constants(code)
    segments = [(a, b, _PLACEHOLDER.sub(UNKNOWN, seg), argv) for a, b, seg, argv in _segments(code)]
    spans = _spawn_spans(code, lang)
    helpers = _git_helpers(code, segments)
    for a, b, seg, argv in segments:
        if _COMMANDISH.match(seg):
            reason = _script(seg, st.copy())
            if reason == REASON_UNREADABLE and (
                _unreadable(_git_sub_of(seg, st))
                or (not argv and not any(x < b and a < y for x, y in spans))
            ):
                reason = (
                    None  # run("git", *args) is the helper, and f"git push done in {x}" a message
                )
        elif (
            helpers
            and _GIT_ARGS.match(seg)
            and re.search(rf"\b({'|'.join(helpers)})\s*\(\s*$", code[max(0, a - 80) : a])
        ):
            reason = _script("git " + seg, st.copy())  # git("push", "origin", branch)
        else:
            continue
        if reason:
            return reason
    text = "\n".join(seg for _, _, seg, _ in segments).lower()
    if re.search(r"\bgit-(push|send-pack)\b|--exec-path", text):
        return REASON_UNREADABLE  # git's dashed programs, with arguments the guard did not see
    if "core.hookspath" in text and "git_config" in code.lower():
        return REASON_NO_VERIFY  # GIT_CONFIG_KEY_0=core.hooksPath in the environment it passes on
    if evals or re.search(_DYNAMIC_ANY, "\n".join(code[x:y] for x, y in spans)):
        return REASON_UNREADABLE
    return None


def _git_helpers(code: str, segments: list[tuple[int, int, str, bool]]) -> set[str]:
    """Functions that run git with the arguments they are given: def git(*a): run("git", *a)."""
    names = set()
    for a, _, seg, _ in segments:
        if re.match(rf"\s*(\S*/)?git\s+\"?{UNKNOWN}", seg):
            defs = re.findall(
                r"\bdef\s+(\w+)|\bfunction\s+(\w+)|\bsub\s+(\w+)|(\w+)\s*=\s*(?:async\s*)?"
                r"(?:\([^()]*\)|\w+)\s*=>",
                code[:a],
            )
            if defs:
                names.add(next(n for n in defs[-1] if n))
    return names


def _git_sub_of(seg: str, st: _State) -> str:
    """The git subcommand in a command line, "" when there is no git."""
    words = [a for t in _Lexer(seg).tokens() if isinstance(t, _Word) for a in _expand(t, st)]
    k = next((i for i, a in enumerate(words) if UNKNOWN not in a and _name(a) == "git"), None)
    return _git_subcommand(words[k + 1 :]) if k is not None else ""


def _with_constants(code: str) -> str:
    """Names bound once to a string literal (REVIEW_BRANCH = "docs/x") replaced by the literal,
    outside literals."""
    found: dict[str, list[str]] = {}
    for m in re.finditer(
        r"(?m)^\s*(?:const\s+|let\s+|var\s+)?([A-Z_][A-Z0-9_]*)\s*=\s*(['\"])([^'\"\\\n]*)\2\s*;?\s*$",
        code,
    ):
        found.setdefault(m.group(1), []).append(m.group(3))
    consts = {k: v[0] for k, v in found.items() if len(v) == 1}
    if not consts:
        return code
    name = re.compile(r"(?<![\w.$@'\"])\b(" + "|".join(map(re.escape, consts)) + r")\b(?!\s*=[^=])")
    out, end0 = [], 0
    for start, end, _, _ in _literals(code):
        out += [
            name.sub(lambda m: '"' + consts[m.group(1)] + '"', code[end0:start]),
            code[start:end],
        ]
        end0 = end
    return "".join(out) + name.sub(lambda m: '"' + consts[m.group(1)] + '"', code[end0:])


def _spawn_spans(code: str, lang: str) -> list[tuple[int, int]]:
    """Where the text that reaches a process is: the arguments of each call that can start one, and
    what the names in them were set to."""
    spans = []
    for m in re.finditer(_SPAWN.get(lang, _SPAWN["other"]), code):
        j, depth = m.end(), 0
        while j < len(code) and j - m.end() < 2000:
            c = code[j]
            depth += (c in "([{") - (c in ")]}")
            if depth < 0 or (c in ";\n" and depth <= 0):
                break
            j += 1
        spans.append((m.start(), j))
    names = set(re.findall(r"[A-Za-z_]\w*", "\n".join(code[a:b] for a, b in spans)))
    assignment = (
        r"(?m)(?:^|;)\s*(?:my\s+|let\s+|const\s+|var\s+|local\s+)?[$@]?([A-Za-z_]\w*)"
        r"\s*=\s*([^;\n]*)"
    )
    spans.extend(m.span(2) for m in re.finditer(assignment, code) if m.group(1) in names)
    return spans


# xargs options (GNU and BSD). Short: with a value (attached or the next word), with an optional
# attached value, and flags. Long (GNU, any unambiguous prefix): 1 = needs a value (=x or the next
# word), 2 = optional (=x only).
_XARGS_SHORT, _XARGS_SHORT_OPT, _XARGS_FLAGS = "adEIJLnPRSs", "eil", "0oprtx"
_XARGS_LONG = {
    "null": 0,
    "arg-file": 1,
    "delimiter": 1,
    "eof": 2,
    "replace": 2,
    "max-lines": 2,
    "max-args": 1,
    "max-procs": 1,
    "max-chars": 1,
    "process-slot-var": 1,
    "interactive": 0,
    "no-run-if-empty": 0,
    "show-limits": 0,
    "verbose": 0,
    "exit": 0,
    "open-tty": 0,
    "help": 0,
    "version": 0,
}
_XARGS_AS_SHORT = {
    "null": "0",
    "arg-file": "a",
    "delimiter": "d",
    "replace": "i",
    "max-lines": "l",
    "max-args": "n",
    "max-chars": "s",
}


def _xargs_options(rest: list[_Arg]) -> tuple[list[tuple[str, str | None]], int, bool]:
    """xargs options as (letter, value), where the command starts, and whether an option was not
    understood."""
    opts, i, doubt = [], 0, False
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        opt = rest[i]
        i += 1
        if opt == "--":
            break
        if opt.startswith("--"):
            key, eq, value = opt[2:].partition("=")
            hits = [k for k in _XARGS_LONG if k == key] or [
                k for k in _XARGS_LONG if k.startswith(key)
            ]
            if len(hits) != 1:
                doubt = True  # xargs refuses it, or the guard does not know it
                continue
            kind = _XARGS_LONG[hits[0]]
            if kind == 1 and not eq:
                value = rest[i] if i < len(rest) else ""
                i += 1
            opts.append((_XARGS_AS_SHORT.get(hits[0], hits[0]), value if eq or kind == 1 else None))
            continue
        for j in range(1, len(opt)):
            ch = opt[j]
            if ch in _XARGS_SHORT:
                value = opt[j + 1 :]
                if not value:
                    value = rest[i] if i < len(rest) else ""
                    i += 1
                opts.append((ch, value))
                break
            if ch in _XARGS_SHORT_OPT:
                opts.append((ch, opt[j + 1 :] or None))
                break
            doubt = doubt or ch not in _XARGS_FLAGS
            opts.append((ch, None))
    return opts, i, doubt


def _xargs_items(line: str, blanks: bool) -> list[str] | None:
    """The items xargs reads from one input line without -0/-d: blanks end an item (not with -I),
    '…' and "…" quote, a backslash escapes the next character. None for an unmatched quote (xargs
    stops) or a backslash at the end of the line (the item goes on to the next line)."""
    items: list[str] = []
    cur: list[str] = []
    started, quote, escaped = False, "", False
    for c in line:
        if escaped or (quote and c != quote):
            cur.append(c)
            escaped = False
        elif quote:
            quote = ""
        elif blanks and c in " \t":
            if started:
                items.append("".join(cur))
            cur, started = [], False
        else:
            started = True
            if c == "\\":
                escaped = True
            elif c in "'\"":
                quote = c
            else:
                cur.append(c)
    if quote or escaped:
        return None
    return [*items, "".join(cur)] if started else items


def _xargs(rest: list[_Arg], st: _State, stdin: str | None) -> str | None:
    """xargs runs its command once per batch of stdin words: all of them, -n or -L at a time, or one
    line per -I string. Batches it cannot work out (-s, -0, -d, -a, an option it does not know,
    input it cannot read) count as unreadable words; after an option it does not know, the command
    is taken to start at the first git word."""
    opts, i, doubt = _xargs_options(rest)
    repl, per, by_line, known = None, 0, False, stdin not in (None, UNKNOWN) and not doubt
    for key, value in opts:
        if key in ("I", "J"):
            repl = value
        elif key == "i":
            repl = value or "{}"
        elif key in ("n", "L", "l"):
            per = (
                int(value)
                if value and value.isdigit() and int(value) > 0
                else (1 if key == "l" and not value else -1)
            )
            by_line = key != "n"
        elif key in ("0", "a", "d", "s"):
            known = False
    if per < 0:
        known = False
    if doubt:
        i += next((k for k, a in enumerate(rest[i:]) if UNKNOWN not in a and _name(a) == "git"), 0)
    cmd = list(rest[i:]) or [_arg("echo")]
    batches: list = [None]  # None: words the guard cannot read
    rows = (
        [_xargs_items(line, not repl) for line in stdin.splitlines() if line.strip()]
        if known and per >= 0 and stdin is not None
        else [None]
    )
    if None not in rows:
        if repl:
            batches = ["".join(row).strip() for row in rows]
        elif by_line:
            batches = [
                [w for row in rows[k : k + (per or 1)] for w in row]
                for k in range(0, len(rows), per or 1)
            ]
        else:
            words = [w for row in rows for w in row]
            batches = [
                words[k : k + (per or len(words))]
                for k in range(0, len(words), per or len(words) or 1)
            ]
        batches = batches[:256] if len(batches) <= 256 else [None]
    for batch in batches or [[]]:
        if repl:
            argv = [
                _arg(
                    a.replace(repl, UNKNOWN if batch is None else batch), getattr(a, "multi", False)
                )
                for a in cmd
            ]
        else:
            argv = cmd + ([_arg(UNKNOWN, True)] if batch is None else [_arg(w) for w in batch])
        reason = _command(argv, st.copy(), None)[0]
        if reason:
            return reason
    return None


_PARALLEL_VALUE = "jPnNLSIdaECs"  # GNU parallel short options with a value
_PARALLEL_LONG = {
    "--jobs",
    "--max-args",
    "--max-replace-args",
    "--max-lines",
    "--sshlogin",
    "--colsep",
    "--delimiter",
    "--arg-file",
    "--eof",
    "--delay",
    "--timeout",
    "--joblog",
    "--results",
    "--tmpdir",
    "--workdir",
    "--wd",
    "--tagstring",
    "--retries",
    "--load",
    "--memfree",
    "--nice",
    "--basefile",
    "--return",
    "--env",
    "--replace",
    "--sshloginfile",
    "--limit",
    "--block",
    "--header",
}


def _parallel(rest: list[_Arg], st: _State, stdin: str | None) -> str | None:
    """GNU parallel runs its command line through a shell once per input: the words after :::, or
    stdin lines. With no command, each input is itself a command line."""
    i, repl, files = 0, "{}", False
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        opt = rest[i]
        i += 1
        if opt == "--":
            break
        key, eq, value = opt.partition("=")
        if opt.startswith("--"):
            if key in _PARALLEL_LONG and not eq:
                value = rest[i] if i < len(rest) else ""
                i += 1
        elif opt[1] in _PARALLEL_VALUE:
            key, value = opt[:2], opt[2:] or (rest[i] if i < len(rest) else "")
            i += 0 if opt[2:] else 1
        if key in ("-I", "--replace"):
            repl = value or repl
        files = files or key in ("-a", "--arg-file")
    sep = next((k for k in range(i, len(rest)) if rest[k].startswith(":::")), len(rest))
    template = " ".join(rest[i:sep])
    if files or any(a.startswith("::::") for a in rest[sep:]):
        inputs = None  # read from files
    elif sep < len(rest):
        inputs = [a for a in rest[sep:] if not a.startswith(":::")]
    else:
        inputs = (
            [line for line in stdin.splitlines() if line.strip()]
            if stdin not in (None, UNKNOWN)
            else None
        )
    if inputs is None or len(inputs) > 256:
        inputs = [UNKNOWN]
    import shlex

    for value in inputs:
        if not template:
            line = value
        elif repl in template or re.search(r"\{(\.|/|//|/\.|#|%|\d+[./]*)\}", template):
            line = re.sub(
                r"\{(\.|/|//|/\.|#|%|\d+[./]*)\}",
                UNKNOWN,
                template.replace(repl, shlex.quote(value)),
            )
        else:
            line = template + " " + shlex.quote(value)
        reason = _script(line, st.copy())
        if reason:
            return reason
    return None


def _watch(rest: list[_Arg], st: _State) -> str | None:
    """watch runs its arguments through `sh -c` (or directly with -x), again and again."""
    i, direct = 0, False
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        opt = rest[i]
        i += 1
        if opt == "--":
            break
        if opt in ("-n", "-q", "--interval", "--equexit"):
            i += 1
        direct = direct or opt == "--exec" or (not opt.startswith("--") and "x" in opt)
    if direct:
        return _command(list(rest[i:]), st.copy(), None)[0]
    return _script(" ".join(rest[i:]), st.copy())


def _find(rest: list[_Arg], st: _State) -> str | None:
    """find … -exec cmd {} ; runs cmd once per file."""
    for i, a in enumerate(rest):
        if a in ("-exec", "-execdir", "-ok", "-okdir"):
            end = next((j for j in range(i + 1, len(rest)) if rest[j] in (";", "+")), len(rest))
            sub = st.copy()
            if a.endswith("dir"):
                sub.cwd = UNKNOWN
            reason = _command(
                [_arg(UNKNOWN) if x == "{}" else x for x in rest[i + 1 : end]], sub, None
            )[0]
            if reason:
                return reason
    return None


_MAX_SCRIPT = (
    128 << 10
)  # a script larger than this counts as unreadable (reading it would be too slow)
_STDIN_PATHS = {"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}


def _key_path(st: _State, path: str) -> str:
    """A file as the key of st.files: absolute, or marked unknown when the directory is unknown."""
    full = _join(st.cwd, _expanduser(path))
    return os.path.normpath(
        full if full == UNKNOWN or Path(full).is_absolute() else Path.cwd() / full
    )


def _expanduser(path: str) -> str:
    """os.path.expanduser: `~` or `~user` at the start (left as it is when there is no such
    home)."""
    if not path.startswith("~"):
        return path
    head, sep, tail = path.partition("/")
    try:
        home = str(Path(head).expanduser()).rstrip("/")
    except (KeyError, RuntimeError):  # no home directory for it
        return path
    return home + sep + tail or "/"


def _is_file(path: str) -> bool:
    """os.path.isfile: False for any error and for a path ending in / or /. (Path drops those)."""
    try:
        return bool(path) and not path.endswith(("/", "/.")) and Path(path).is_file()
    except (OSError, ValueError):
        return False


def _is_dir(path: str) -> bool:
    """os.path.isdir: False for any error."""
    try:
        return bool(path) and Path(path).is_dir()
    except (OSError, ValueError):
        return False


def _file(st: _State, path: str) -> str | None:
    """The content of a file a command reads: what this script wrote, else the file on disk. UNKNOWN
    when the guard cannot tell (written by a step it cannot follow, too large, a name it cannot
    read); None when there is no such file or it is binary."""
    if UNKNOWN in path:
        return UNKNOWN
    key = _key_path(st, path)
    if key in st.files:
        return st.files[key]
    if key == UNKNOWN or not _is_file(key):
        return None
    try:
        with Path(key).open("rb") as fh:
            data = fh.read(_MAX_SCRIPT + 1)
    except OSError:
        return UNKNOWN
    if b"\0" in data[:4096]:
        return None  # a program, not a script
    return UNKNOWN if len(data) > _MAX_SCRIPT else data.decode("utf-8", "replace")


def _script_file(st: _State, path: str) -> str | None:
    """A script a shell, source or an interpreter is told to read: as _file, but a missing one
    counts as unknown once an earlier command may have written it (tar x …; bash extracted.sh)."""
    text = _file(st, path)
    return (
        UNKNOWN
        if text is None and st.cache.get("wrote") and path not in ("-", "/dev/stdin")
        else text
    )


def _run_script(
    text: str | None, st: _State, argv: list[_Arg], same_shell: bool = False
) -> str | None:
    """A shell reading a script: check it, with $0, $1, … set; refuse one the guard cannot read."""
    if text is None:
        return None
    if not text.replace(UNKNOWN, "").strip():
        return REASON_UNREADABLE if UNKNOWN in text else None
    sub = st if same_shell else st.copy()
    names = ["0", *map(str, range(1, max(10, len(argv))))]
    sub.vars.update({name: argv[k] if k < len(argv) else "" for k, name in enumerate(names)})
    sub.vars.update(
        {"#": str(max(0, len(argv) - 1)), "@": " ".join(argv[1:]), "*": " ".join(argv[1:])}
    )
    return _script(text, sub)


def _touch(args: list[_Arg], name: str, st: _State) -> None:
    """A command that may write the files it names: their content is unknown afterwards (cp x a.sh;
    bash a.sh)."""
    while args and _ASSIGN.match(args[0]):
        args = args[1:]
    if name in _READERS or (name == "git" and _git_subcommand(args[1:]) not in _GIT_WRITES):
        return
    st.cache["wrote"] = True  # a script missing now may be written by this command
    paths = [a for a in args[1:] if not a.startswith("-") and UNKNOWN not in a]
    copied = None
    if (
        name in ("cp", "mv") and len(paths) == 2 and len(paths) == len(args) - 1
    ):  # cp a.sh b.sh: b.sh is a.sh
        src, dst = paths
        if _is_dir(_key_path(st, dst)):
            dst = str(
                Path(dst) / src.rpartition("/")[2]
            )  # src's os.path.basename ("" after a trailing /)
        copied = (_key_path(st, dst), _file(st, src))
    for a in paths:
        st.files[_key_path(st, a)] = UNKNOWN
    if copied:
        st.files[copied[0]] = UNKNOWN if copied[1] is None else copied[1]


def _join(base: str | None, path: str) -> str:
    if UNKNOWN in path or (base == UNKNOWN and not Path(path).is_absolute()):
        return UNKNOWN
    return str(Path(base or ".") / path)


def _cd(name: str, rest: list[_Arg], st: _State) -> None:
    args = [a for a in rest if a == "-" or not a.startswith("-")]
    if name == "popd":
        new = st.dirs.pop() if st.dirs else UNKNOWN
    elif not args:
        new = _expanduser("~") if name == "cd" else UNKNOWN
    elif args[0] == "-":
        new = st.oldpwd
    else:
        new = UNKNOWN if args[0].startswith("+") else _join(st.cwd, args[0])
        if new != UNKNOWN and not _is_dir(new):
            new = UNKNOWN  # cd fails: the next command runs here (after ;) or not at all (after &&)
    if name == "pushd":
        st.dirs.append(st.cwd)
    st.oldpwd, st.cwd = st.cwd, new


def _key(name: str) -> str:
    """A config key as git compares it: section and variable names ignore case, a subsection does
    not."""
    parts = name.split(".")
    if len(parts) < 3:
        return name.lower()
    return f"{parts[0].lower()}.{'.'.join(parts[1:-1])}.{parts[-1].lower()}"


def _env_config(env: dict[str, str | None]) -> tuple[str | None, dict[str, str | None]]:
    """The settings GIT_CONFIG_KEY_<n>/_VALUE_<n> and GIT_CONFIG_PARAMETERS give git; refuse
    core.hooksPath."""
    config: dict[str, str | None] = {}
    for name, value in env.items():
        m = re.fullmatch(r"GIT_CONFIG_(KEY_\d+|PARAMETERS)", name)
        if not m:
            continue
        if value is None:
            return REASON_UNREADABLE, config
        if "core.hookspath" in value.lower():
            return REASON_NO_VERIFY, config
        if m[1] == "PARAMETERS":
            config.update((_key(k), v) for k, v in re.findall(r"'([^']*)'='([^']*)'", value))
        else:
            config[_key(value)] = env.get("GIT_CONFIG_VALUE_" + m[1][4:])
    return None, config


def _side_commands(env: dict[str, str | None], st: _State) -> str | None:
    """Variables that change what git runs: GIT_CONFIG_* settings, and GIT_EDITOR=…,
    GIT_SSH_COMMAND=…, …"""
    reason, config = _env_config(env)
    for key, value in [*config.items(), *env.items()]:
        reason = reason or _setting_command(key, value, st)
    return reason


def _setting_command(key: str, value: object, st: _State) -> str | None:
    """A setting whose value git runs (core.pager, core.sshCommand, credential.helper=!…,
    GIT_EDITOR, …)."""
    if not isinstance(value, str) or not (key in _COMMAND_SETTINGS or key.startswith("pager.")):
        return None
    return _script(value[1:] if value.startswith("!") else value, st.copy())


# --------------------------------------------------------------------------------------------------
# git itself.

# git options before the subcommand that take a separate value (`git -C dir`, `git -c k=v`, `git
# --git-dir dir`).
_GLOBAL_WITH_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--attr-source",
    "--exec-path",
    "--super-prefix",
    "--list-cmds",
}
# Builtins cannot be aliased; anything else is looked up as an alias.
_BUILTINS = {
    "add",
    "am",
    "apply",
    "archive",
    "bisect",
    "blame",
    "branch",
    "bundle",
    "cat-file",
    "check-ignore",
    "checkout",
    "cherry",
    "cherry-pick",
    "clean",
    "clone",
    "commit",
    "config",
    "describe",
    "diff",
    "diff-files",
    "diff-index",
    "diff-tree",
    "difftool",
    "fetch",
    "for-each-ref",
    "format-patch",
    "fsck",
    "gc",
    "grep",
    "help",
    "init",
    "log",
    "ls-files",
    "ls-remote",
    "ls-tree",
    "maintenance",
    "merge",
    "merge-base",
    "merge-file",
    "merge-tree",
    "mv",
    "name-rev",
    "notes",
    "pull",
    "push",
    "range-diff",
    "rebase",
    "reflog",
    "remote",
    "repack",
    "replace",
    "rerere",
    "reset",
    "restore",
    "rev-list",
    "rev-parse",
    "revert",
    "rm",
    "send-pack",
    "shortlog",
    "show",
    "show-branch",
    "show-ref",
    "sparse-checkout",
    "stash",
    "status",
    "switch",
    "symbolic-ref",
    "tag",
    "update-index",
    "update-ref",
    "var",
    "verify-commit",
    "verify-tag",
    "version",
    "whatchanged",
    "worktree",
    "write-tree",
}
_HOOKED = {"push", "commit", "merge", "pull", "rebase", "am", "cherry-pick"}
# Per subcommand: short options with a value (next word or attached), short ones with only an
# attached value, long options with a value, long flags (only needed to resolve abbreviations).
_OPTS = {
    "push": (
        "o",
        "",
        "repo recurse-submodules receive-pack exec push-option",
        "verbose quiet all branches mirror delete tags dry-run porcelain force force-with-lease "
        "force-if-includes thin set-upstream progress prune no-verify verify follow-tags signed "
        "atomic",
    ),
    "send-pack": (
        "",
        "",
        "receive-pack exec remote push-option",
        "verbose quiet all dry-run mirror force signed progress thin atomic stateless-rpc stdin "
        "helper-status force-with-lease force-if-includes",
    ),
    "commit": (
        "mFCctU",
        "uS",
        "file author date message reedit-message reuse-message fixup squash trailer "
        "template cleanup unified inter-hunk-context pathspec-from-file",
        "no-verify verify",
    ),
    "merge": (
        "sXmF",
        "S",
        "cleanup strategy strategy-option message file into-name",
        "no-verify verify",
    ),
    "pull": (
        "sXo",
        "rjS",
        "cleanup strategy strategy-option upload-pack depth shallow-since shallow-exclude "
        "deepen refmap server-option negotiation-tip",
        "no-verify verify",
    ),
    "rebase": (
        "CxsX",
        "rS",
        "onto trailer whitespace empty exec strategy strategy-option",
        "no-verify verify",
    ),
    "am": (
        "Cp",
        "S",
        "quoted-cr whitespace directory exclude include patch-format resolvemsg empty",
        "no-verify verify",
    ),
    "cherry-pick": ("mX", "S", "cleanup mainline strategy strategy-option empty", ""),
    "switch": ("cC", "", "create force-create orphan conflict", "detach track guess"),
    "checkout": (
        "bBU",
        "",
        "orphan conflict unified inter-hunk-context pathspec-from-file",
        "detach track patch",
    ),
    "config": (
        "f",
        "",
        "file blob type default comment value url",
        "global system local worktree get get-all get-regexp get-urlmatch get-color get-colorbool "
        "replace-all add unset unset-all rename-section remove-section list fixed-value edit",
    ),
}
_FORCE = {
    "force": REASON_FORCE,
    "force-with-lease": REASON_FORCE,
    "force-if-includes": REASON_FORCE,
}
_DANGEROUS = {  # long options that break the rule; a prefix of one counts as that option
    "push": {
        "no-verify": REASON_NO_VERIFY,
        **_FORCE,
        "all": REASON_MAIN,
        "branches": REASON_MAIN,
        "mirror": REASON_MAIN,
    },
    "send-pack": {**_FORCE, "all": REASON_MAIN, "mirror": REASON_MAIN},
    **{
        sub: {"no-verify": REASON_NO_VERIFY}
        for sub in ("commit", "merge", "pull", "rebase", "am", "cherry-pick")
    },
}
_BRANCH_QUERIES = {
    ("branch", "--show-current"),
    ("rev-parse", "--abbrev-ref", "HEAD"),
    ("symbolic-ref", "--short", "HEAD"),
    ("symbolic-ref", "--short", "-q", "HEAD"),
    ("symbolic-ref", "-q", "--short", "HEAD"),
}
_PUSH_SETTINGS = re.compile(r"push\.default|remote\..+\.(push|mirror)|branch\..+\.merge")


def _long(sub: str, name: str) -> str:
    """The long option `--name` stands for. git takes any unambiguous prefix; a prefix of a
    dangerous option counts as that option (if it is ambiguous, git refuses the command anyway)."""
    _, _, values, flags = _OPTS[sub]
    known = values.split() + flags.split()
    if name in known:
        return name
    hits = [d for d in _DANGEROUS.get(sub, ()) if d.startswith(name)]
    if hits:
        return hits[0]
    hits = [k for k in known if k.startswith(name)]
    return hits[0] if len(hits) == 1 else name


def _parse(
    sub: str, rest: list[_Arg]
) -> tuple[list[tuple[str, str | None]], list[tuple[_Arg, bool]], bool]:
    """Options as (name, value), positionals as (arg, after `--`), and whether an option name or
    value cannot be read."""
    short_val, short_att, long_val, _ = _OPTS[sub]
    opts, pos, bad, ended, i = [], [], False, False, 0
    while i < len(rest):
        a = rest[i]
        i += 1
        if ended or a == "-" or not a.startswith("-"):
            pos.append((a, ended))
        elif a == "--":
            ended = True
        elif a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            bad = bad or UNKNOWN in name or getattr(a, "multi", False)
            name = _long(sub, name)
            if name in long_val.split() and not eq:
                value = rest[i] if i < len(rest) else None
                bad = bad or getattr(value, "multi", False)
                i += 1
            opts.append(("--" + name, value if eq or value else None))
        else:
            bad = bad or getattr(a, "multi", False)
            for j in range(1, len(a)):
                ch = a[j]
                if ch == UNKNOWN:
                    bad = True
                    break
                if ch in short_val or ch in short_att:
                    value = a[j + 1 :] or None
                    if value is None and ch in short_val:
                        value = rest[i] if i < len(rest) else None
                        bad = bad or getattr(value, "multi", False)
                        i += 1
                    opts.append(("-" + ch, value))
                    break
                opts.append(("-" + ch, None))
    return opts, pos, bad


def _git(
    args: list[_Arg], st: _State, env: dict[str, str | None], depth: int = 0
) -> tuple[str | None, str | None]:
    where = st.cwd
    git_dir = env.get("GIT_DIR", st.vars.get("GIT_DIR"))
    unreadable_config, config = (
        False,
        _env_config({**st.vars, **env})[1],
    )  # settings for this command only
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "--":
            return None, None  # git refuses it before the subcommand: "unknown option: --"
        key, eq, value = args[i].partition("=") if args[i].startswith("--") else (args[i], "", "")
        i += 1
        if key in _GLOBAL_WITH_VALUE and not eq:
            if i >= len(args):
                return None, None  # `git -C` alone: git prints usage
            value = args[i]
            i += 1
        if key == "-C" and value:
            where = _join(where, value)
        elif key == "--git-dir":
            git_dir = value
        elif key in ("-c", "--config-env"):
            name, has_value, setting = value.partition("=")
            name = _key(name)
            if UNKNOWN in name:
                unreadable_config = True
                continue
            if name == "core.hookspath":
                return REASON_NO_VERIFY, None
            config[name] = (
                (setting if has_value else "true")
                if key == "-c" and UNKNOWN not in setting
                else None
            )
            reason = _setting_command(name, config[name], st)
            if reason:
                return reason, None
    if git_dir is not None:
        git_dir = _join(where, git_dir)
    return _git_sub(list(args[i:]), st, where, git_dir, config, unreadable_config, depth)


def _cached_git(st: _State, where: str | None, git_dir: str | None, query: str) -> str | None:
    if ("git", where, git_dir, query) not in st.cache:
        st.cache["git", where, git_dir, query] = (
            None if where == UNKNOWN else _git_out(where, git_dir, query)
        )
    return st.cache["git", where, git_dir, query]


def _aliases(st: _State, where: str | None, git_dir: str | None) -> dict[str, str]:
    """The git aliases in `where`, read in one query: for each key, what `git config --get <key>`
    prints (the last value; "" for a key without one)."""
    found = {}
    for record in (_cached_git(st, where, git_dir, "aliases") or "").split("\0"):
        key, _, value = record.partition("\n")
        if key:
            found[key] = value.rstrip("\n")
    return found


def _git_sub(
    args: list[_Arg],
    st: _State,
    where: str | None,
    git_dir: str | None,
    config: dict,
    unreadable_config: bool,
    depth: int,
) -> tuple[str | None, str | None]:
    while args and args[0].startswith("-"):  # options an alias may start with (--no-pager)
        args = args[1:]
    if not args:
        return None, None
    sub, rest = args[0], args[1:]
    if _unreadable(sub):
        return REASON_UNREADABLE, None  # could be push
    if sub not in _BUILTINS:
        key = "alias." + sub.lower()
        alias = config.get(key, st.config.get(key, _MISSING))
        if alias is _MISSING:
            alias = _aliases(st, where, git_dir).get(key, _MISSING)
        if alias is not _MISSING and alias is not _UNSET:
            if not isinstance(alias, str) or UNKNOWN in alias or depth >= _MAX_DEPTH:
                return REASON_UNREADABLE, None
            import shlex

            if alias.startswith("!"):  # a shell alias: the arguments follow the script
                sub_st = st.copy()
                sub_st.cwd = where
                return _script(
                    alias[1:] + " " + " ".join(shlex.quote(a) for a in rest), sub_st
                ), None
            try:
                expansion = shlex.split(alias)
            except ValueError:
                expansion = alias.split()
            return _git_sub(
                [_arg(a) for a in expansion] + rest,
                st,
                where,
                git_dir,
                config,
                unreadable_config,
                depth + 1,
            )
        if unreadable_config:
            return REASON_UNREADABLE, None
    if tuple(args) in _BRANCH_QUERIES:
        return None, _branch(st, where, git_dir) or None
    if tuple(args) == ("rev-parse", "--show-toplevel"):
        return None, _cached_git(st, where, git_dir, "toplevel")
    sub_st = st.copy()
    sub_st.cwd = where
    if sub in ("switch", "checkout"):
        target = _switch_target(sub, rest)
        if target is not _KEEP:
            st.switches.append((where, git_dir, target))
        return None, None
    if sub == "config":
        return _config(rest, st), None
    if sub == "submodule" and "foreach" in rest:  # runs a shell command line in each submodule
        cmd = list(rest[rest.index("foreach") + 1 :])
        while cmd[:1] in (["--recursive"], ["--quiet"], ["-q"]):
            cmd = cmd[1:]
        sub_st.cwd = UNKNOWN
        return _script(" ".join(cmd), sub_st), None
    if sub == "bisect" and rest[:1] == ["run"]:
        return _command(list(rest[1:]), sub_st, None)[0], None
    if sub not in _HOOKED and sub != "send-pack":
        return None, None
    if unreadable_config:
        return REASON_UNREADABLE, None
    if sub in ("push", "send-pack"):
        return _push(sub, rest, st, config, where, git_dir), None
    opts, pos, bad = _parse(sub, rest)
    names = {name for name, _ in opts}
    if "--no-verify" in names or (sub in ("commit", "am") and "-n" in names):
        return REASON_NO_VERIFY, None
    if bad or any(_unreadable(p) for p, ended in pos if not ended):
        return REASON_UNREADABLE, None
    for name, value in opts:
        if (
            sub == "rebase" and name in ("-x", "--exec") and value
        ):  # rebase runs it after each commit
            reason = _script(value, sub_st)
            if reason:
                return reason, None
    return None, None


def _dest(refspec: str) -> str:
    """The remote branch a refspec writes: `src:dst`, or `src` alone; refs/heads/ or heads/ dropped,
    @ is HEAD."""
    ref = refspec.lstrip("+")
    dest = ref.split(":", 1)[1] if ":" in ref else ref
    for prefix in ("refs/heads/", "heads/"):
        if dest.startswith(prefix):
            dest = dest[len(prefix) :]
            break
    return "HEAD" if dest == "@" else dest


def _hits_protected(dest: str) -> bool:
    if dest in PROTECTED or dest == "":  # "" is the matching refspec `:`, which pushes main too
        return True
    if "*" not in dest:
        return False
    import fnmatch

    return any(
        fnmatch.fnmatchcase(ref, dest)
        for p in PROTECTED
        for ref in (p, "heads/" + p, "refs/heads/" + p)
    )


def _refspecs(refspecs: list[str]) -> str | None:
    if any(r.startswith("+") for r in refspecs):
        return REASON_FORCE
    if any(_hits_protected(_dest(r)) for r in refspecs if not _unreadable(r)):
        return REASON_MAIN
    return None


def _push(
    sub: str, rest: list[_Arg], st: _State, config: dict, where: str | None, git_dir: str | None
) -> str | None:
    """git push and git send-pack: what they write on the remote."""
    opts, pos, bad = _parse(sub, rest)
    names = {name for name, _ in opts}
    if any(_DANGEROUS[sub].get(name[2:]) == REASON_NO_VERIFY for name in names):
        return REASON_NO_VERIFY
    if names & {"--force", "--force-with-lease", "--force-if-includes", "-f"}:
        return REASON_FORCE
    args = [p for p, _ in pos]
    remote, refspecs = (args[0] if args else None), args[1:]
    # git reads the first positional as the repository even with --repo; checking it as a refspec
    # too is safe
    reason = _refspecs(args if "--repo" in names else refspecs)
    if reason:
        return reason
    if names & {"--all", "--branches", "--mirror"}:
        return REASON_MAIN
    if bad or any(_unreadable(a) for a in args) or "--stdin" in names:
        return REASON_UNREADABLE
    head = "HEAD" in {_dest(r) for r in (args if "--repo" in names else refspecs)}
    bare = sub == "push" and not refspecs and "--tags" not in names
    if not head and not bare:
        return None  # named branches only, or only tags
    if bare:
        _ask_bare_push(st, where, git_dir)
    branch = _branch(st, where, git_dir)
    if branch is None:
        return REASON_UNREADABLE
    if branch in PROTECTED:
        return REASON_MAIN
    return _bare_push(st, config, where, git_dir, remote, branch) if bare else None


def _ask_bare_push(st: _State, where: str | None, git_dir: str | None) -> None:
    """A bare push needs the checkout's branch and its push settings: when both would come from git,
    ask for them at once and cache the answers for _branch and _bare_push."""
    if where == UNKNOWN or (git_dir and UNKNOWN in git_dir) or st.switches:
        return  # _branch answers without git, or from the script's switches
    keys = ("branch", where, git_dir), ("git", where, git_dir, "push settings")
    if any(key in st.cache for key in keys):
        return
    branch, settings = _git_at_once(where, git_dir, "branch", "push settings")
    if branch is not None:
        st.cache[keys[0]] = _branch_answer(branch, where)  # as current_branch reads it
    if settings is not None:
        st.cache[keys[1]] = (
            settings[1].rstrip("\n") if settings[0] == 0 else None
        )  # as _git_out reads it


def _bare_push(
    st: _State,
    config: dict,
    where: str | None,
    git_dir: str | None,
    remote: str | None,
    branch: str,
) -> str | None:
    """`git push [remote]` with no refspec from a branch that is not protected: remote.<name>.push
    and remote.<name>.mirror, else push.default, decide what it writes (matching: every branch;
    upstream: the branch it tracks)."""
    settings: dict[str, list] = {}
    for line in (_cached_git(st, where, git_dir, "push settings") or "").splitlines():
        key, _, value = line.partition(" ")
        settings.setdefault(key, []).append(value)
    for source in (st.config, config):  # the script's `git config` writes, then -c and GIT_CONFIG_*
        settings.update(
            (k, [] if v is _UNSET else [v])
            for k, v in source.items()
            if _PUSH_SETTINGS.fullmatch(k)
        )

    def remote_keys(suffix: str) -> list:
        return [
            v
            for k, vs in settings.items()
            if k.startswith("remote.")
            and k.endswith(suffix)
            and (remote is None or k[7 : -len(suffix)] == remote)
            for v in vs
        ]

    if any(v is None or v.lower() in ("true", "yes", "on", "1") for v in remote_keys(".mirror")):
        return REASON_MAIN
    pushes = remote_keys(".push")
    if pushes:
        return REASON_UNREADABLE if None in pushes else _refspecs(pushes)
    mode = (settings.get("push.default") or ["simple"])[-1]
    if mode is None:
        return REASON_UNREADABLE
    if mode.lower() == "matching":
        return REASON_MAIN
    if mode.lower() in ("upstream", "tracking"):
        merge = (settings.get(f"branch.{branch}.merge") or [""])[-1]
        return (
            REASON_UNREADABLE
            if merge is None
            else REASON_MAIN
            if _dest(merge) in PROTECTED
            else None
        )
    return None


def _switch_target(sub: str, rest: list[_Arg]) -> object:
    """Where `git switch`/`checkout` leaves HEAD: a branch, "" when detached, None when unreadable,
    "-" for the previous branch, ("checkout", name) when name may be a path, or _KEEP when HEAD does
    not move."""
    opts, pos, _ = _parse(sub, rest)
    for name, value in opts:
        if name in ("-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan"):
            return _KEEP if value is None else (None if _unreadable(value) else value)
    names = {name for name, _ in opts}
    before = [p for p, ended in pos if not ended]
    if names & {"-d", "--detach"}:
        return ""
    if not before or (sub == "checkout" and (len(pos) != 1 or names & {"-p", "--patch"})):
        return _KEEP  # restores files
    target = before[0]
    if _unreadable(target):
        return None
    if names & {"-t", "--track"}:
        return target.split("/", 1)[-1]
    if sub == "switch" or target in PROTECTED or target == "-":
        return str(target)
    return ("checkout", str(target))


def _branch(st: _State, where: str | None, git_dir: str | None) -> str | None:
    """The branch a bare push or HEAD uses in `where`: the script's last switch in that checkout,
    else the checkout's own. None when the guard cannot tell."""
    if where == UNKNOWN or (git_dir and UNKNOWN in git_dir):
        return None
    if st.switches:
        # The same (directory, git dir) is the same checkout without asking git for its git dir.
        events = [
            (w, g, t)
            for w, g, t in st.switches
            if (w, g) == (where, git_dir) or _repo_key(st, w, g) == _repo_key(st, where, git_dir)
        ]
        for n in range(len(events) - 1, -1, -1):
            w, g, target = events[n]
            if target is None or (isinstance(target, str) and target != "-"):
                return target
            if target == "-":
                if n:
                    return None  # back to a branch this script left: not followed
                prev = _git_out(w, g, "previous branch") or ""
                if prev.startswith("refs/heads/"):
                    return prev[len("refs/heads/") :]
            elif _is_branch(w, g, target[1]):
                return target[1]
    if ("branch", where, git_dir) not in st.cache:
        st.cache["branch", where, git_dir] = current_branch(where, git_dir)
    return st.cache["branch", where, git_dir]


def _repo_key(st: _State, where: str | None, git_dir: str | None) -> str:
    """The git dir of a checkout (each worktree has its own HEAD), or the path when it is not
    one."""
    found = _cached_git(st, where, git_dir, "git dir")
    return found or os.path.normpath(
        Path.cwd() / (where or ".") / (git_dir or "")
    )  # os.path.abspath


def _is_branch(where: str | None, git_dir: str | None, name: str) -> bool:
    """`git checkout name` switches branch: a local branch, or a remote one it would create."""
    refs = (_git_out(where, git_dir, "refs") or "").split()
    return f"refs/heads/{name}" in refs or any(
        r.startswith("refs/remotes/") and r.split("/", 3)[-1] == name for r in refs
    )


def _config(rest: list[_Arg], st: _State) -> str | None:
    """`git config`: refuse writes that point core.hooksPath away; remember the other writes
    (aliases, push settings) and check settings whose value is a command."""
    opts, pos, _ = _parse("config", rest)
    names = {name for name, _ in opts}
    args = [p for p, _ in pos]
    if args[:1] and args[0] in ("get", "list", "edit"):
        return None
    unset = bool(names & {"--unset", "--unset-all"}) or args[:1] == ["unset"]
    write = unset or bool(
        names & {"--add", "--replace-all", "--rename-section", "--remove-section"}
    )
    if args[:1] and args[0] in ("set", "unset", "rename-section", "remove-section"):
        write, args = True, args[1:]
    read = any(n.startswith("--get") or n in ("-l", "--list", "-e", "--edit") for n in names)
    if not args or not (write or (len(args) > 1 and not read)):
        return None
    if _unreadable(args[0]):
        return REASON_UNREADABLE  # the key could be core.hooksPath
    key = _key(args[0])
    if key == "core.hookspath" or (
        key == "core" and names & {"--rename-section", "--remove-section"}
    ):
        return REASON_NO_VERIFY
    value = _UNSET if unset else args[1] if len(args) > 1 else None
    st.config[key] = None if isinstance(value, str) and UNKNOWN in value else value
    return _setting_command(key, st.config[key], st)


# --------------------------------------------------------------------------------------------------


def check(command: str, cwd: str | None = None) -> str | None:
    """Return the reason the command is blocked, or None."""
    try:
        return _script(command, _State(cwd))
    except RecursionError:
        return REASON_UNREADABLE


def pre_push(lines: list[str]) -> str | None:
    """git pre-push input: `<local ref> <local sha> <remote ref> <remote sha>` per line."""
    for line in lines:
        parts = line.split()
        ref = parts[2] if len(parts) == 4 else ""
        if ref.startswith("refs/heads/"):  # not str.removeprefix: the hook runs on any python3
            ref = ref[len("refs/heads/") :]
        if ref in PROTECTED:
            return REASON_MAIN
    return None


def _say(text: str) -> None:
    """Write a line as print(text, file=sys.stderr) does (which falls back to stdout when there is
    no stderr)."""
    out = sys.stderr if sys.stderr is not None else sys.stdout
    if out is not None:
        out.write(text + "\n")


def _report(command: str, cwd: str | None, code: int) -> int:
    try:
        reason = check(command, cwd)
    except Exception as e:  # fail closed: a command the guard cannot read is not run
        reason = REASON_ERROR.format(type(e).__name__)
    if reason:
        _say(reason)
        return code
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        return _report(" ".join(argv[1:]), None, 1)
    if argv[:1] == ["--pre-push"]:
        reason = pre_push(sys.stdin.read().splitlines())
        if reason:
            _say(reason)
            return 1
        return 0
    import json

    raw = (sys.stdin.buffer.read().decode("utf-8", "replace") if sys.stdin else "") or "{}"
    try:
        event = json.loads(raw)
    except ValueError:
        return 0  # not JSON: there is no command to check
    tool_input = event.get("tool_input") if isinstance(event, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if command is None:
        return 0  # not a Bash call, or one without a command
    if isinstance(command, list) and all(isinstance(a, str) for a in command):
        import shlex

        command = shlex.join(command)  # an argv list
    if not isinstance(command, str):
        _say(REASON_BAD_INPUT)
        return 2
    cwd = event.get("cwd")
    return _report(command, cwd if isinstance(cwd, str) else None, 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
