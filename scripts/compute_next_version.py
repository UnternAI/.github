#!/usr/bin/env python3
"""Next SemVer from Conventional Commits, and the CHANGELOG.md section for it.

The one copy used by `.github/workflows/release.yml` in UnternAI/.github. It replaces the per-repo copies of
`scripts/compute_next_version.py`. Based on the untern-ui copy (package.json and VERSION manifests, reuse of
an existing CHANGELOG section), with case-insensitive commit types (untern-skills), merge commits ignored,
and no release when nothing releasable landed since the last tag.

Rules:
- A commit is releasable unless it is a merge commit or a `chore(release): vX.Y.Z` commit.
- Breaking (`type!:` or a `BREAKING CHANGE:` footer) bumps major, or minor while on 0.x (org rule, section 4).
- `feat` bumps minor. Any other releasable commit bumps patch.
- No tag yet: the first release is the manifest version. The manifest version is also a floor, so setting it
  to `1.0.0` by hand makes the next release `1.0.0`.
- HEAD already tagged: reuse that tag (a re-run finishes the GitHub Release).
- Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

BumpKind = Literal["patch", "minor", "major"]
BumpMode = Literal["auto", "patch", "minor", "major"]

_SEMVER_RE = re.compile(r"^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_CONVENTIONAL_RE = re.compile(r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)\r\n]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$")
_BREAKING_HEADER_RE = re.compile(r"^[a-zA-Z]+(?:\([^)\r\n]+\))?!:")
_BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:\s*\S+", re.MULTILINE)
_FEAT_HEADER_RE = re.compile(r"^feat(?:\([^)\r\n]+\))?:", re.IGNORECASE)
_RELEASE_CHORE_RE = re.compile(r"^chore\(release\):\s*v?\d+\.\d+\.\d+", re.IGNORECASE)
# Subjects git and GitHub write for merge commits: `Merge pull request #12 from UnternAI/dev`,
# `Merge branch 'main' into dev`, `Merge remote-tracking branch 'origin/dev'`, `Merge tag 'v1.0.0'`.
_MERGE_SUBJECT_RE = re.compile(r"^Merge (?:pull request #\d+|branch |remote-tracking branch |tag |commit )")
_PR_REF_RE = re.compile(r"\(#(\d+)\)")
_PKG_VERSION_RE = re.compile(r'("version"\s*:\s*)"([^"]*)"')

SECTION_ORDER = (
    "Breaking Changes",
    "Features",
    "Bug Fixes",
    "Performance & Refactoring",
    "Documentation & Maintenance",
)


@dataclass(frozen=True, order=True)
class SemVer:
    """Strict ``MAJOR.MINOR.PATCH``."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, raw: str) -> Optional[SemVer]:
        """Parse ``X.Y.Z`` or ``vX.Y.Z``; ``None`` for anything else (pre-releases included)."""
        match = _SEMVER_RE.match(raw.strip())
        if match is None:
            return None
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    def bump(self, kind: BumpKind) -> SemVer:
        if kind == "major":
            return SemVer(self.major + 1, 0, 0)
        if kind == "minor":
            return SemVer(self.major, self.minor + 1, 0)
        return SemVer(self.major, self.minor, self.patch + 1)

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True)
class CommitRecord:
    """One commit from ``git log --format='%H%x1f%h%x1f%s%x1f%b%x00'``."""

    sha: str
    short_sha: str
    subject: str
    body: str = ""

    @property
    def full_message(self) -> str:
        return f"{self.subject}\n{self.body}".strip() if self.body else self.subject.strip()


@dataclass(frozen=True)
class ReleasePlan:
    """The release to cut. ``release`` is False (and ``tag`` empty) when there is nothing to release."""

    release: bool
    version: str
    tag: str
    already_tagged: bool
    previous_tag: str
    reason: str


def is_release_chore(subject: str) -> bool:
    return bool(_RELEASE_CHORE_RE.match(subject.strip()))


def is_merge_commit(subject: str) -> bool:
    return bool(_MERGE_SUBJECT_RE.match(subject.strip()))


def is_releasable(message: str) -> bool:
    """True unless the commit is empty, a merge commit or an automated ``chore(release)`` commit."""
    cleaned = message.strip()
    if not cleaned:
        return False
    subject = cleaned.splitlines()[0].strip()
    return not (is_release_chore(subject) or is_merge_commit(subject))


def is_breaking(message: str) -> bool:
    cleaned = message.strip()
    subject = cleaned.splitlines()[0].strip() if cleaned else ""
    return bool(_BREAKING_HEADER_RE.match(subject) or _BREAKING_FOOTER_RE.search(cleaned))


def parse_tag_lines(lines: List[str]) -> List[SemVer]:
    """Sorted unique release versions from ``git tag --list`` output; other tags are ignored."""
    return sorted({ver for line in lines if (ver := SemVer.parse(line)) is not None})


def detect_commit_bump(commits: List[str], *, current_major: int) -> BumpKind:
    """Bump level from the releasable commits since the last release tag."""
    has_feat = False
    for message in commits:
        if not is_releasable(message):
            continue
        if is_breaking(message):
            return "minor" if current_major == 0 else "major"
        if _FEAT_HEADER_RE.match(message.strip().splitlines()[0].strip()):
            has_feat = True
    return "minor" if has_feat else "patch"


def resolve_next_version(
    *,
    base_version: str,
    head_tags: List[str],
    all_tags: List[str],
    commits: List[str],
    bump: BumpMode = "auto",
) -> ReleasePlan:
    """Compute the next release from the manifest version, the tags and the commits since the last tag."""
    floor_ver = SemVer.parse(base_version)
    if floor_ver is None:
        raise ValueError(f"Invalid manifest version: {base_version!r} (expected X.Y.Z)")

    parsed_all = parse_tag_lines(all_tags)
    parsed_head = parse_tag_lines(head_tags)

    if parsed_head:
        current = parsed_head[-1]
        lower = [v for v in parsed_all if v < current]
        return ReleasePlan(
            release=True,
            version=str(current),
            tag=f"v{current}",
            already_tagged=True,
            previous_tag=f"v{lower[-1]}" if lower else "",
            reason="head_already_tagged",
        )

    latest_tag = f"v{parsed_all[-1]}" if parsed_all else ""
    if bump == "auto" and not any(is_releasable(message) for message in commits):
        return ReleasePlan(
            release=False,
            version="",
            tag="",
            already_tagged=False,
            previous_tag=latest_tag,
            reason="nothing_to_release",
        )

    if not parsed_all:
        initial = floor_ver if bump == "auto" else floor_ver.bump(bump)
        return ReleasePlan(
            release=True,
            version=str(initial),
            tag=f"v{initial}",
            already_tagged=False,
            previous_tag="",
            reason="initial" if bump == "auto" else f"initial_{bump}",
        )

    latest = parsed_all[-1]
    effective: BumpKind = detect_commit_bump(commits, current_major=latest.major) if bump == "auto" else bump
    candidate = max(latest.bump(effective), floor_ver)
    if candidate in parsed_all:
        candidate = latest.bump("patch")
    return ReleasePlan(
        release=True,
        version=str(candidate),
        tag=f"v{candidate}",
        already_tagged=False,
        previous_tag=latest_tag,
        reason=effective,
    )


def _format_commit_bullet(record: CommitRecord, repo_url: str) -> Optional[Tuple[str, str]]:
    """``(section, markdown bullet)`` for one commit, or ``None`` when it does not belong in the changelog."""
    subject = record.subject.strip()
    if not is_releasable(subject):
        return None

    match = _CONVENTIONAL_RE.match(subject)
    if match is not None:
        ctype = match.group("type").lower()
        scope = (match.group("scope") or "").strip()
        desc = match.group("desc").strip()
    else:
        ctype, scope, desc = "other", "", subject

    linked_desc = _PR_REF_RE.sub(rf"([#\1]({repo_url}/pull/\1))", desc)
    prefix = f"**{scope}:** " if scope else ""
    commit_link = (
        f" ([{record.short_sha}]({repo_url}/commit/{record.sha}))" if record.sha and record.short_sha else ""
    )
    bullet = f"* {prefix}{linked_desc}{commit_link}"

    if is_breaking(record.full_message):
        return ("Breaking Changes", bullet)
    if ctype == "feat":
        return ("Features", bullet)
    if ctype == "fix":
        return ("Bug Fixes", bullet)
    if ctype in ("perf", "refactor"):
        return ("Performance & Refactoring", bullet)
    return ("Documentation & Maintenance", bullet)


def render_changelog_section(
    *,
    version: str,
    previous_tag: str,
    records: List[CommitRecord],
    repo_slug: str,
    release_date: Optional[str] = None,
) -> str:
    """Markdown section for ``version`` (release-please layout)."""
    date_str = release_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    repo_url = f"https://github.com/{repo_slug.strip('/')}"
    tag = f"v{version}"
    title_url = f"{repo_url}/compare/{previous_tag}...{tag}" if previous_tag else f"{repo_url}/releases/tag/{tag}"

    grouped: Dict[str, List[str]] = {name: [] for name in SECTION_ORDER}
    for record in records:
        classified = _format_commit_bullet(record, repo_url)
        if classified is not None:
            grouped[classified[0]].append(classified[1])

    lines = [f"## [{version}]({title_url}) ({date_str})"]
    for name in SECTION_ORDER:
        if grouped[name]:
            lines.extend(["", f"### {name}", "", *grouped[name]])
    if len(lines) == 1:
        lines.extend(["", "### Documentation & Maintenance", "", f"* Release `{tag}`."])
    return "\n".join(lines).rstrip() + "\n"


def default_changelog_header(repo_name: str) -> str:
    return (
        "# Changelog\n\n"
        f"All notable changes to `{repo_name}` are documented in this file.\n"
        "Versions follow [Semantic Versioning](https://semver.org/) and are cut automatically "
        "by the release workflow on `main`.\n"
    )


def extract_existing_changelog_section(changelog_path: Path, version: str) -> Optional[str]:
    """The section already written for ``version``, so a re-run publishes the same notes."""
    if not changelog_path.is_file():
        return None
    pattern = re.compile(rf"(^## \[{re.escape(version)}\][^\n]*\n.*?)(?=^## \[|\Z)", flags=re.MULTILINE | re.DOTALL)
    match = pattern.search(changelog_path.read_text(encoding="utf-8"))
    return match.group(1).rstrip() + "\n" if match else None


def update_changelog_file(changelog_path: Path, section_markdown: str, *, version: str, repo_name: str) -> bool:
    """Prepend ``section_markdown`` above the newest section. False when ``version`` is already there."""
    existing = (
        changelog_path.read_text(encoding="utf-8") if changelog_path.is_file() else default_changelog_header(repo_name)
    )
    if re.search(rf"^## \[{re.escape(version)}\]", existing, flags=re.MULTILINE):
        return False

    section = section_markdown.strip()
    first = re.search(r"^## \[", existing, flags=re.MULTILINE)
    if first is not None:
        updated = f"{existing[: first.start()].rstrip()}\n\n{section}\n\n{existing[first.start() :].lstrip()}"
    else:
        updated = f"{existing.rstrip()}\n\n{section}\n"
    changelog_path.write_text(updated, encoding="utf-8")
    return True


def read_package_json_version(package_json_path: Path) -> str:
    version = json.loads(package_json_path.read_text(encoding="utf-8")).get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f'{package_json_path} has no top-level "version" field')
    return version.strip()


def update_package_json_version(package_json_path: Path, version: str) -> bool:
    """Set the top-level ``version`` in place, keeping the file's formatting. False when already set."""
    raw = package_json_path.read_text(encoding="utf-8")
    if json.loads(raw).get("version") == version:
        return False
    updated, count = _PKG_VERSION_RE.subn(rf'\g<1>"{version}"', raw, count=1)
    if count == 0 or json.loads(updated).get("version") != version:
        raise ValueError(f'Could not set the top-level "version" field in {package_json_path}')
    package_json_path.write_text(updated, encoding="utf-8")
    return True


def _read_lines(path: Optional[Path]) -> List[str]:
    if path is None or not path.is_file():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def parse_log_records(raw: str) -> List[CommitRecord]:
    """Parse ``git log --format='%H%x1f%h%x1f%s%x1f%b%x00'`` output."""
    records: List[CommitRecord] = []
    for entry in raw.split("\x00"):
        if not entry.strip():
            continue
        parts = entry.split("\x1f", 3)
        if len(parts) == 4:
            sha, short_sha, subject, body = (part.strip() for part in parts)
            records.append(CommitRecord(sha=sha, short_sha=short_sha, subject=subject, body=body))
        else:
            first, *rest = entry.strip().splitlines()
            records.append(CommitRecord(sha="", short_sha="", subject=first.strip(), body="\n".join(rest).strip()))
    return records


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--latest-from-file", type=Path, help="Print the highest vX.Y.Z tag listed in this file, then exit.")
    parser.add_argument("--base-version", default="0.1.0", help="Manifest version (pyproject.toml via `uv version --short`).")
    parser.add_argument("--package-json", type=Path, help="Read and bump the top-level version in this package.json.")
    parser.add_argument("--version-file", type=Path, help="Read and bump this plain VERSION file.")
    parser.add_argument("--all-tags-file", type=Path, help="`git tag --list 'v*'` output.")
    parser.add_argument("--head-tags-file", type=Path, help="`git tag --points-at HEAD --list 'v*'` output.")
    parser.add_argument("--log-records-file", type=Path, help="git log records since the last tag (see parse_log_records).")
    parser.add_argument("--repo-slug", default="", help="owner/repo, for links in the changelog.")
    parser.add_argument("--release-date", help="YYYY-MM-DD; default today (UTC).")
    parser.add_argument("--changelog-file", type=Path, help="CHANGELOG.md to prepend the section to.")
    parser.add_argument("--release-notes-file", type=Path, help="Write the section here (GitHub Release body).")
    parser.add_argument("--bump", choices=("auto", "patch", "minor", "major"), default="auto")
    parser.add_argument("--github-output", type=Path, help="Append outputs here ($GITHUB_OUTPUT).")
    parser.add_argument("--summary-file", type=Path, help="Append a Markdown summary here ($GITHUB_STEP_SUMMARY).")
    args = parser.parse_args(argv)

    if args.latest_from_file is not None:
        tags = parse_tag_lines(_read_lines(args.latest_from_file))
        if tags:
            sys.stdout.write(f"v{tags[-1]}\n")
        return 0

    base_version = args.base_version
    if args.package_json is not None:
        base_version = read_package_json_version(args.package_json)
    elif args.version_file is not None and args.version_file.is_file():
        base_version = args.version_file.read_text(encoding="utf-8").strip() or base_version

    records = (
        parse_log_records(args.log_records_file.read_text(encoding="utf-8"))
        if args.log_records_file is not None and args.log_records_file.is_file()
        else []
    )
    plan = resolve_next_version(
        base_version=base_version,
        head_tags=_read_lines(args.head_tags_file),
        all_tags=_read_lines(args.all_tags_file),
        commits=[record.full_message for record in records],
        bump=args.bump,
    )

    changelog_updated = False
    if plan.release:
        repo_name = args.repo_slug.rstrip("/").split("/")[-1] or "this repository"
        existing = (
            extract_existing_changelog_section(args.changelog_file, plan.version) if args.changelog_file else None
        )
        section = existing or render_changelog_section(
            version=plan.version,
            previous_tag=plan.previous_tag,
            records=records,
            repo_slug=args.repo_slug,
            release_date=args.release_date,
        )
        if args.release_notes_file is not None:
            args.release_notes_file.write_text(section, encoding="utf-8")
        if not plan.already_tagged:
            if args.changelog_file is not None:
                changelog_updated = update_changelog_file(
                    args.changelog_file, section, version=plan.version, repo_name=repo_name
                )
            if args.package_json is not None:
                update_package_json_version(args.package_json, plan.version)
            if args.version_file is not None:
                args.version_file.write_text(f"{plan.version}\n", encoding="utf-8")

    sys.stderr.write(
        f"release={plan.release} tag={plan.tag or '-'} previous={plan.previous_tag or '-'} "
        f"reason={plan.reason} already_tagged={plan.already_tagged} changelog_updated={changelog_updated}\n"
    )

    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.write(
                f"release={'true' if plan.release else 'false'}\n"
                f"version={plan.version}\n"
                f"tag={plan.tag}\n"
                f"already_tagged={'true' if plan.already_tagged else 'false'}\n"
                f"previous_tag={plan.previous_tag}\n"
                f"reason={plan.reason}\n"
                f"changelog_updated={'true' if changelog_updated else 'false'}\n"
            )

    if args.summary_file is not None:
        with args.summary_file.open("a", encoding="utf-8") as out:
            if plan.release:
                previous = f"`{plan.previous_tag}` -> " if plan.previous_tag else ""
                out.write(
                    f"### Release `{plan.tag}`\n"
                    f"- Transition: {previous}`{plan.tag}` (`{plan.reason}`)\n"
                    f"- Existing HEAD tag reused: `{plan.already_tagged}`\n"
                    f"- CHANGELOG.md updated: `{changelog_updated}`\n"
                )
            else:
                latest = plan.previous_tag or "none"
                out.write(f"### Nothing to release\nNo releasable commit since `{latest}`.\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
