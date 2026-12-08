"""Tests for scripts/compute_next_version.py. Run: python3 -m unittest discover -s tests"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compute_next_version.py"
_spec = importlib.util.spec_from_file_location("compute_next_version", SCRIPT)
assert _spec is not None and _spec.loader is not None
cnv = importlib.util.module_from_spec(_spec)
sys.modules["compute_next_version"] = cnv
_spec.loader.exec_module(cnv)

MERGE_RELEASE_PR = "Merge pull request #41 from UnternAI/dev\n\nRelease: feat!: drop the v0 API\n\nBREAKING CHANGE: gone"
MERGE_SYNC = "Merge branch 'main' into dev"


def plan(commits, *, tags=("v0.3.1", "v0.2.0"), head_tags=(), base="0.3.1", bump="auto"):
    return cnv.resolve_next_version(
        base_version=base, head_tags=list(head_tags), all_tags=list(tags), commits=list(commits), bump=bump
    )


def log_records(*commits: tuple) -> str:
    """git log --format='%H%x1f%h%x1f%s%x1f%b%x00' output for (sha, subject, body) tuples."""
    return "".join(f"{sha}\x1f{sha[:7]}\x1f{subject}\x1f{body}\x00" for sha, subject, body in commits)


class BumpTest(unittest.TestCase):
    def test_breaking_bang_on_0x_bumps_minor(self):
        result = plan(["fix: typo", "feat(api)!: rename the parse endpoint"])
        self.assertEqual((result.version, result.tag, result.reason), ("0.4.0", "v0.4.0", "minor"))

    def test_breaking_footer_on_0x_bumps_minor(self):
        result = plan(["refactor: split module\n\nBREAKING CHANGE: `parse()` now returns a list"])
        self.assertEqual(result.version, "0.4.0")

    def test_breaking_hyphen_footer_after_1_0_bumps_major(self):
        result = plan(["fix: handle empty pages\n\nBREAKING-CHANGE: errors are raised"], tags=["v1.4.2"], base="1.4.2")
        self.assertEqual((result.version, result.reason), ("2.0.0", "major"))

    def test_breaking_bang_after_1_0_bumps_major(self):
        self.assertEqual(plan(["feat!: new config format"], tags=["v1.0.0"], base="1.0.0").version, "2.0.0")

    def test_footer_needs_text_after_the_colon(self):
        self.assertEqual(plan(["docs: explain\n\nBREAKING CHANGE:"]).version, "0.3.2")

    def test_feat_bumps_minor(self):
        result = plan(["fix: a", "feat(cli): add --json", "docs: b"])
        self.assertEqual((result.version, result.previous_tag), ("0.4.0", "v0.3.1"))

    def test_feat_type_is_case_insensitive(self):
        self.assertEqual(plan(["Feat: thêm trang tổng quan"]).version, "0.4.0")

    def test_fix_bumps_patch(self):
        self.assertEqual(plan(["fix(parser): keep 請求書 line items"]).version, "0.3.2")

    def test_any_other_releasable_commit_bumps_patch(self):
        self.assertEqual(plan(["docs: update README", "Update ci.yml"]).reason, "patch")

    def test_forced_bump_overrides_commits(self):
        self.assertEqual(plan(["fix: a"], bump="major").version, "1.0.0")

    def test_manifest_version_is_a_floor(self):
        self.assertEqual(plan(["fix: a"], base="1.0.0").version, "1.0.0")

    def test_existing_tag_is_never_reused_for_a_new_release(self):
        self.assertEqual(plan(["fix: a"], tags=["v0.3.1", "v0.3.2"], base="0.3.2").version, "0.3.3")

    def test_non_release_tags_are_ignored(self):
        result = plan(["fix: a"], tags=["v0.3.1", "v0.4.0-rc.1", "latest", "untern-ui@1.0.0"])
        self.assertEqual((result.version, result.previous_tag), ("0.3.2", "v0.3.1"))


class NothingToReleaseTest(unittest.TestCase):
    def test_no_commits(self):
        result = plan([])
        self.assertFalse(result.release)
        self.assertEqual((result.tag, result.version, result.reason), ("", "", "nothing_to_release"))
        self.assertEqual(result.previous_tag, "v0.3.1")

    def test_only_release_and_merge_commits(self):
        result = plan(["chore(release): v0.3.1", MERGE_SYNC, MERGE_RELEASE_PR, "  "])
        self.assertFalse(result.release)
        self.assertEqual(result.tag, "")

    def test_forced_bump_releases_without_commits(self):
        result = plan([], bump="patch")
        self.assertTrue(result.release)
        self.assertEqual(result.tag, "v0.3.2")


class FirstReleaseTest(unittest.TestCase):
    def test_first_release_is_the_manifest_version(self):
        result = plan(["feat!: everything", "chore: bootstrap"], tags=[], base="0.1.0")
        self.assertEqual((result.tag, result.previous_tag, result.reason), ("v0.1.0", "", "initial"))
        self.assertFalse(result.already_tagged)

    def test_first_release_with_forced_bump(self):
        self.assertEqual(plan(["chore: bootstrap"], tags=[], base="0.1.0", bump="minor").tag, "v0.2.0")

    def test_invalid_manifest_version_fails(self):
        with self.assertRaises(ValueError):
            plan(["fix: a"], tags=[], base="0.1")


class MergeCommitTest(unittest.TestCase):
    def test_merge_commit_body_does_not_count_as_breaking(self):
        self.assertEqual(plan([MERGE_RELEASE_PR, "fix: a"]).version, "0.3.2")

    def test_merge_subjects(self):
        merges = [
            "Merge pull request #12 from UnternAI/dev",
            "Merge branch 'main' into dev",
            "Merge remote-tracking branch 'origin/dev'",
            "Merge tag 'v0.3.1'",
        ]
        for subject in merges:
            with self.subTest(subject=subject):
                self.assertFalse(cnv.is_releasable(subject))
        self.assertTrue(cnv.is_releasable("Merged the two loaders (#7)"))
        self.assertTrue(cnv.is_releasable("fix: merge branch names in the report"))

    def test_merge_commits_are_left_out_of_the_changelog(self):
        records = [
            cnv.CommitRecord("a" * 40, "aaaaaaa", "Merge pull request #41 from UnternAI/dev", "feat: x"),
            cnv.CommitRecord("b" * 40, "bbbbbbb", "feat(ui): add dark mode (#40)", ""),
            cnv.CommitRecord("c" * 40, "ccccccc", "chore(release): v0.3.1", ""),
        ]
        section = cnv.render_changelog_section(
            version="0.4.0", previous_tag="v0.3.1", records=records, repo_slug="UnternAI/untern-ui", release_date="2026-12-02"
        )
        self.assertNotIn("Merge pull request", section)
        self.assertNotIn("chore(release)", section)
        self.assertIn(
            "* **ui:** add dark mode ([#40](https://github.com/UnternAI/untern-ui/pull/40))"
            " ([bbbbbbb](https://github.com/UnternAI/untern-ui/commit/" + "b" * 40 + "))",
            section,
        )


class AlreadyTaggedTest(unittest.TestCase):
    def test_head_tag_is_reused(self):
        result = plan([], tags=["v0.2.0", "v0.3.1", "v0.3.0"], head_tags=["v0.3.1"])
        self.assertTrue(result.release)
        self.assertTrue(result.already_tagged)
        self.assertEqual((result.tag, result.previous_tag), ("v0.3.1", "v0.3.0"))


class ChangelogTest(unittest.TestCase):
    def test_sections_in_order_with_compare_link(self):
        records = [
            cnv.CommitRecord("1" * 40, "1111111", "docs: thêm hướng dẫn", ""),
            cnv.CommitRecord("2" * 40, "2222222", "fix: 日本語の日付を修正", ""),
            cnv.CommitRecord("3" * 40, "3333333", "feat!: new API", ""),
            cnv.CommitRecord("4" * 40, "4444444", "perf: faster OCR", ""),
            cnv.CommitRecord("5" * 40, "5555555", "feat: export CSV", ""),
        ]
        section = cnv.render_changelog_section(
            version="0.4.0", previous_tag="v0.3.1", records=records, repo_slug="UnternAI/x", release_date="2026-12-02"
        )
        self.assertTrue(section.startswith("## [0.4.0](https://github.com/UnternAI/x/compare/v0.3.1...v0.4.0) (2026-12-02)\n"))
        order = [section.index(f"### {name}") for name in cnv.SECTION_ORDER]
        self.assertEqual(order, sorted(order))
        self.assertIn("* new API", section.split("### Features")[0])
        self.assertIn("日本語の日付を修正", section)

    def test_first_release_links_the_tag(self):
        section = cnv.render_changelog_section(
            version="0.1.0", previous_tag="", records=[], repo_slug="UnternAI/x", release_date="2026-12-02"
        )
        self.assertIn("(https://github.com/UnternAI/x/releases/tag/v0.1.0)", section)
        self.assertIn("* Release `v0.1.0`.", section)

    def test_prepend_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CHANGELOG.md"
            path.write_text("# Changelog\n\nIntro.\n\n## [0.3.1](u) (2026-11-01)\n\n* old\n", encoding="utf-8")
            self.assertTrue(cnv.update_changelog_file(path, "## [0.4.0](u) (2026-12-02)\n\n* new\n", version="0.4.0", repo_name="x"))
            self.assertFalse(cnv.update_changelog_file(path, "## [0.4.0](u) (2026-12-02)\n\n* other\n", version="0.4.0", repo_name="x"))
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.count("## [0.4.0]"), 1)
            self.assertLess(text.index("## [0.4.0]"), text.index("## [0.3.1]"))
            self.assertTrue(text.startswith("# Changelog\n\nIntro.\n\n## [0.4.0]"))
            self.assertEqual(cnv.extract_existing_changelog_section(path, "0.4.0"), "## [0.4.0](u) (2026-12-02)\n\n* new\n")

    def test_missing_changelog_gets_a_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CHANGELOG.md"
            cnv.update_changelog_file(path, "## [0.1.0](u) (2026-12-02)\n", version="0.1.0", repo_name="untern-x")
            self.assertTrue(path.read_text(encoding="utf-8").startswith("# Changelog\n\nAll notable changes to `untern-x`"))


class PackageJsonTest(unittest.TestCase):
    def test_bumps_only_the_top_level_version_and_keeps_formatting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.json"
            path.write_text('{\n  "name": "@unternai/ui",\n  "version": "0.5.0",\n  "dependencies": {"x": "1.0.0"}\n}\n', encoding="utf-8")
            self.assertTrue(cnv.update_package_json_version(path, "0.6.0"))
            self.assertEqual(path.read_text(encoding="utf-8"), '{\n  "name": "@unternai/ui",\n  "version": "0.6.0",\n  "dependencies": {"x": "1.0.0"}\n}\n')
            self.assertFalse(cnv.update_package_json_version(path, "0.6.0"))

    def test_nested_version_before_the_top_level_one_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.json"
            path.write_text('{"engines": {"version": "1"}, "version": "0.1.0"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                cnv.update_package_json_version(path, "0.2.0")

    def test_missing_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.json"
            path.write_text('{"name": "x"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                cnv.read_package_json_version(path)


class CliTest(unittest.TestCase):
    def run_cli(self, tmp: Path, *, tags: str, log: str, manifest: list) -> dict:
        (tmp / "tags.txt").write_text(tags, encoding="utf-8")
        (tmp / "head.txt").write_text("", encoding="utf-8")
        (tmp / "log.bin").write_text(log, encoding="utf-8")
        out = tmp / "out.txt"
        code = cnv.main(
            [
                *manifest,
                "--all-tags-file", str(tmp / "tags.txt"),
                "--head-tags-file", str(tmp / "head.txt"),
                "--log-records-file", str(tmp / "log.bin"),
                "--repo-slug", "UnternAI/untern-linear",
                "--release-date", "2026-12-02",
                "--changelog-file", str(tmp / "CHANGELOG.md"),
                "--release-notes-file", str(tmp / "notes.md"),
                "--github-output", str(out),
                "--summary-file", str(tmp / "summary.md"),
            ]
        )
        self.assertEqual(code, 0)
        return dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())

    def test_version_file_release(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            log = log_records(("d" * 40, "feat: add triage", "Body."), ("e" * 40, "Merge branch 'main' into dev", ""))
            outputs = self.run_cli(tmp, tags="v0.1.0\nv0.2.0\n", log=log, manifest=["--version-file", str(tmp / "VERSION")])
            self.assertEqual(
                {k: outputs[k] for k in ("release", "version", "tag", "previous_tag", "reason", "changelog_updated")},
                {"release": "true", "version": "0.3.0", "tag": "v0.3.0", "previous_tag": "v0.2.0", "reason": "minor", "changelog_updated": "true"},
            )
            self.assertEqual((tmp / "VERSION").read_text(encoding="utf-8"), "0.3.0\n")
            notes = (tmp / "notes.md").read_text(encoding="utf-8")
            self.assertIn("### Features", notes)
            self.assertNotIn("Merge branch", notes)
            self.assertIn(notes.strip(), (tmp / "CHANGELOG.md").read_text(encoding="utf-8"))

    def test_package_json_release(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "package.json").write_text(json.dumps({"name": "@unternai/ui", "version": "0.5.0"}, indent=2) + "\n", encoding="utf-8")
            outputs = self.run_cli(
                tmp, tags="v0.5.0\n", log=log_records(("f" * 40, "fix: focus ring", "")), manifest=["--package-json", str(tmp / "package.json")]
            )
            self.assertEqual(outputs["tag"], "v0.5.1")
            self.assertEqual(json.loads((tmp / "package.json").read_text(encoding="utf-8"))["version"], "0.5.1")

    def test_nothing_to_release_touches_no_file(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            log = log_records(("a" * 40, "Merge pull request #9 from UnternAI/dev", "feat: x"))
            outputs = self.run_cli(tmp, tags="v0.2.0\n", log=log, manifest=["--version-file", str(tmp / "VERSION")])
            self.assertEqual((outputs["release"], outputs["tag"], outputs["version"]), ("false", "", ""))
            self.assertEqual((tmp / "VERSION").read_text(encoding="utf-8"), "0.2.0\n")
            self.assertFalse((tmp / "CHANGELOG.md").exists())
            self.assertFalse((tmp / "notes.md").exists())
            self.assertIn("Nothing to release", (tmp / "summary.md").read_text(encoding="utf-8"))

    def test_latest_from_file(self):
        with tempfile.TemporaryDirectory() as raw:
            tags = Path(raw) / "tags.txt"
            tags.write_text("v0.9.0\nv0.10.0\nv0.10.0-rc.1\nnightly\n", encoding="utf-8")
            from contextlib import redirect_stdout
            from io import StringIO

            buffer = StringIO()
            with redirect_stdout(buffer):
                cnv.main(["--latest-from-file", str(tags)])
            self.assertEqual(buffer.getvalue(), "v0.10.0\n")


class LogRecordsTest(unittest.TestCase):
    def test_parses_subject_and_multiline_body(self):
        records = cnv.parse_log_records(log_records(("a" * 40, "feat: x", "line 1\n\nBREAKING CHANGE: y")))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].short_sha, "aaaaaaa")
        self.assertTrue(cnv.is_breaking(records[0].full_message))


if __name__ == "__main__":
    unittest.main()
