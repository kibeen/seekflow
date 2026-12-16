"""Unit tests for the feature merge table (no network, no gh).

  python -m unittest discover -s tests
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "pr-merge-loop" / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


w = _load("pr_merge_watch")
t = _load("feature_table")

LOST = "확인 필요 (#1 의 머지 커밋을 찾지 못함)"
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def body(*features, track=None):
    lines = ["## 변경 요약", "- 요약: `code`", "", "## 기능과 머지할 브랜치"]
    lines += ["- %s: %s" % (name, ", ".join("`%s`" % b for b in branches)) for name, branches in features]
    if track:
        lines += ["", "함께 추적할 PR: " + ", ".join("#%d" % n for n in track)]
    return "\n".join(lines + ["", "## 진행 상태", "- [ ] CI 통과: `x`"])


def pr(number, head, base, text="", merged=None, state=None, **over):
    p = {
        "number": number, "title": "PR %d" % number, "state": state or ("MERGED" if merged else "OPEN"),
        "headRefName": head, "baseRefName": base, "headRefOid": "head%d" % number, "body": text,
        "mergedAt": merged, "mergeCommit": {"oid": "c%d" % number} if merged else None,
        "isCrossRepository": False,
    }
    p.update(over)
    return p


class FakeGitHub:
    """Answers the questions the table asks; `contains` maps a ref to the commits in it."""

    def __init__(self, prs, contains=None, default="main"):
        self.prs, self.contains, self.default, self.calls = prs, contains or {}, default, []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["repo", "view"]:
            return self.default + "\n"
        if args[:2] == ["pr", "view"]:
            for p in self.prs:
                if str(p["number"]) == args[2]:
                    return json.dumps(p)
            raise w.GhError("no pull request %s" % args[2])
        if args[:2] == ["pr", "list"]:
            head = args[args.index("--head") + 1]
            return json.dumps([p for p in self.prs if p["headRefName"] == head])
        if args[0] == "api" and "/branches/" in args[1]:
            name = unquote(args[1].split("/branches/")[1])
            return name + "\n" if name in self.contains else '{"message":"Branch not found","status":"404"}'
        if args[0] == "api":
            ref, commit = unquote(args[1].split("/compare/")[1]).split("...")
            if ref not in self.contains:
                return '{"message":"Not Found","status":"404"}'
            return "behind\n" if commit in self.contains[ref] else "diverged\n"
        raise AssertionError("unexpected gh call: %s" % args)


def table(prs, numbers, contains=None, labels=None, default="main"):
    return t.render("acme/engine", numbers, labels or {}, FakeGitHub(prs, contains, default), now=NOW, tz=timezone.utc)


def rows(text):
    return [[c.strip() for c in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]


class ReportedLayoutTest(unittest.TestCase):
    """The layout the user settled on: one row per feature, one column per branch."""

    def setUp(self):
        next_only = ["feat/next"]
        self.prs = [
            pr(41, "feat/files", "feat/next",
               body(("중복 파일 합치기", next_only), ("업로드 이어받기", next_only), track=[42, 43])),
            pr(42, "feat/retry", "feat/files", body(("업로드 재시도", next_only)),
               merged="2026-12-15T14:06:02Z"),
            pr(43, "fix/session", "feat/next", body(("로그인 만료 처리", ["feat/next", "main"])),
               merged="2026-12-15T06:53:12Z"),
        ]
        self.contains = {"feat/next": ["c43"], "main": [], "feat/files": ["c42", "c43"], "head41": ["c42", "c43"]}

    def test_the_whole_table(self):
        self.assertEqual(
            table(self.prs, [41], self.contains, {"feat/next": "Next 메인"}),
            "|  | 기능 | PR | Next 메인 | main |\n"
            "|---|---|---|---|---|\n"
            "| 1 | 중복 파일 합치기 | #41 | 머지 전 | 대상 아님 |\n"
            "| 2 | 업로드 이어받기 | #41 | 머지 전 | 대상 아님 |\n"
            "| 3 | 업로드 재시도 | #42 | 머지 전 (#41 브랜치에는 머지됨) | 대상 아님 |\n"
            "| 4 | 로그인 만료 처리 | #43 | **머지됨** (12-15) | 머지 전 (main용 PR 없음) |\n",
        )

    def test_the_same_rows_whichever_pr_starts_the_table(self):
        self.prs[1]["body"] = body(("업로드 재시도", ["feat/next"]), track=[41])
        self.assertEqual(
            sorted(r[1] for r in rows(table(self.prs, [42], self.contains))[2:]),
            sorted(r[1] for r in rows(table(self.prs, [41], self.contains))[2:]),
        )

    def test_the_default_branch_is_the_last_column(self):
        self.prs[0]["body"] = body(("파일", ["main", "feat/next"]), track=[43])
        self.assertEqual(rows(table(self.prs, [41], self.contains))[0][3:], ["feat/next", "main"])

    def test_a_branch_nobody_targets_has_no_column(self):
        self.prs[0]["body"] = body(("파일", ["feat/next"]))
        self.assertEqual(rows(table(self.prs, [41], self.contains))[0][3:], ["feat/next"])


class CellTest(unittest.TestCase):
    def cell(self, prs, branch="feat/next", contains=None, number=1):
        return rows(table(prs, [number], contains or {"feat/next": [], "main": []}))[2][-1]

    def test_waiting_for_the_pr_it_is_stacked_on(self):
        text = table([
            pr(1, "a", "sync", body(("가", ["feat/next"]))), pr(9, "sync", "feat/next"),
        ], [1], {"feat/next": []})
        self.assertEqual(rows(text)[2][-1], "머지 전")
        self.assertIn("\n#1: #9 브랜치 위에 있다. feat/next까지 #9 도 머지돼야 한다.\n", text)

    def test_merged_into_a_pr_that_is_itself_stacked(self):
        text = table([
            pr(1, "a", "b", body(("가", ["feat/next"])), merged="2026-12-10T00:00:00Z"),
            pr(2, "b", "sync"), pr(9, "sync", "feat/next"),
        ], [1], {"feat/next": [], "head2": ["c1"]})
        self.assertEqual(rows(text)[2][-1], "머지 전 (#2 브랜치에는 머지됨)")
        self.assertIn("\n#2: #9 브랜치 위에 있다. feat/next까지 #9 도 머지돼야 한다.\n", text)

    def test_a_feature_carried_in_by_the_pr_it_was_merged_into(self):
        """The carrier was squashed, so the feature's own merge commit never reaches the branch."""
        prs = [
            pr(1, "a", "carrier", body(("가", ["feat/next"])), merged="2026-12-10T00:00:00Z"),
            pr(2, "carrier", "feat/next", merged="2026-12-18T00:00:00Z"),
        ]
        self.assertEqual(
            self.cell(prs, contains={"feat/next": ["c2"], "head2": ["c1"]}), "**머지됨** (12-18)")

    def test_merged_into_the_carrier_after_the_carrier_had_merged(self):
        prs = [
            pr(1, "a", "carrier", body(("가", ["feat/next"])), merged="2026-12-19T00:00:00Z"),
            pr(2, "carrier", "feat/next", merged="2026-12-18T00:00:00Z"),
        ]
        self.assertEqual(
            self.cell(prs, contains={"feat/next": ["c2"], "head2": []}), "머지 전 (feat/next용 PR 없음)")

    def test_arrived_without_a_pr_of_its_own(self):
        """Someone merged the integration branch into main by hand."""
        prs = [pr(1, "a", "feat/next", body(("가", ["main"])), merged="2026-12-10T00:00:00Z")]
        self.assertEqual(self.cell(prs, contains={"feat/next": ["c1"], "main": ["c1"]}), "**머지됨**")

    def test_a_merge_the_branch_no_longer_contains_is_not_called_merged(self):
        prs = [pr(1, "a", "feat/next", body(("가", ["feat/next"])), merged="2026-12-10T00:00:00Z")]
        self.assertEqual(self.cell(prs), LOST)

    def test_a_carrier_that_was_force_pushed_is_not_called_unmerged(self):
        """The feature may well be in the branch under another commit, so neither answer is safe."""
        a = pr(1, "a", "carrier", body(("가", ["feat/next"])), merged="2026-12-10T00:00:00Z")
        for carrier in (pr(2, "carrier", "feat/next", merged="2026-12-18T00:00:00Z"),
                        pr(2, "carrier", "feat/next")):
            self.assertEqual(
                self.cell([a, carrier], contains={"feat/next": ["c2"], "head2": []}), LOST, carrier["state"])

    def test_an_open_pr_left_on_the_branch_of_a_merged_one(self):
        """It needs another base, not another PR."""
        text = table([
            pr(1, "a", "main", merged="2026-12-10T00:00:00Z"), pr(2, "b", "a", body(("가", ["main"]))),
        ], [2], {"main": ["c1"]})
        self.assertEqual(rows(text)[2][-1], "머지 전")
        self.assertIn("\n#2: base 가 이미 머지된 #1 브랜치다. main까지 가는 PR 이 없다.", text)

    def test_a_long_lived_base_released_before_is_not_a_stale_base(self):
        text = table([
            pr(1, "a", "feat/next", body(("가", ["feat/next", "main"]))),
            pr(2, "feat/next", "main", merged="2026-11-01T00:00:00Z"),
        ], [1], {"feat/next": [], "main": ["c2"]})
        self.assertEqual(rows(text)[2][3:], ["머지 전", "머지 전 (main용 PR 없음)"])

    def test_the_first_release_that_carried_the_feature_gives_the_date(self):
        prs = [
            pr(1, "a", "feat/next", body(("가", ["main"])), merged="2026-11-05T00:00:00Z"),
            pr(2, "feat/next", "main", merged="2026-11-01T00:00:00Z"),
            pr(4, "feat/next", "main", merged="2026-12-12T00:00:00Z"),
            pr(3, "feat/next", "main", merged="2026-11-20T00:00:00Z"),
        ]
        self.assertEqual(
            self.cell(prs, contains={"feat/next": ["c1"], "main": ["c2", "c3", "c4"], "head2": [],
                                     "head3": ["c1"], "head4": ["c1"]}), "**머지됨** (11-20)")

    def test_a_pr_closed_without_merging(self):
        prs = [pr(1, "a", "feat/next", body(("가", ["feat/next"])), state="CLOSED")]
        self.assertEqual(self.cell(prs), "머지 전 (#1 닫힘)")

    def test_the_year_is_shown_when_it_is_not_this_year(self):
        prs = [pr(1, "a", "feat/next", body(("가", ["feat/next"])), merged="2025-12-10T00:00:00Z")]
        self.assertEqual(self.cell(prs, contains={"feat/next": ["c1"]}), "**머지됨** (2025-12-10)")

    def test_a_fork_branch_of_the_same_name_is_not_the_pr_it_is_stacked_on(self):
        prs = [pr(1, "a", "feat/next", body(("가", ["main"])), merged="2026-12-10T00:00:00Z"),
               pr(2, "feat/next", "main", isCrossRepository=True)]
        self.assertEqual(
            self.cell(prs, contains={"feat/next": ["c1"], "main": []}), "머지 전 (main용 PR 없음)")

    def test_one_feature_with_a_pr_for_each_branch_is_one_row(self):
        prs = [
            pr(1, "a", "feat/next", body(("가", ["feat/next", "main"]), track=[2]), merged="2026-12-10T00:00:00Z"),
            pr(2, "a-main", "main", body(("가", ["feat/next", "main"]))),
        ]
        got = rows(table(prs, [1], {"feat/next": ["c1"], "main": []}))
        self.assertEqual(got[2:], [["1", "가", "#1, #2", "**머지됨** (12-10)", "머지 전"]])

    def test_a_feature_split_over_two_prs_is_merged_when_both_are(self):
        done = dict(merged="2026-12-10T00:00:00Z")
        first = pr(1, "a", "main", body(("가", ["main"]), track=[2]), **done)
        for base in ("main", "a"):
            got = self.cell([first, pr(2, "b", base, body(("가", ["main"])))], contains={"main": ["c1"]})
            self.assertEqual(got, "머지 전 (#1 머지됨, #2 남음)", base)
        both = [first, pr(2, "b", "main", body(("가", ["main"])), merged="2026-12-12T00:00:00Z")]
        self.assertEqual(self.cell(both, contains={"main": ["c1", "c2"]}), "**머지됨** (12-12)")

    def test_a_release_between_two_prs_of_one_feature_carried_only_the_first(self):
        text = body(("가", ["feat/next", "main"]), track=[2])
        release = pr(3, "feat/next", "main", merged="2026-12-11T00:00:00Z")
        first = pr(1, "a", "feat/next", text, merged="2026-12-10T00:00:00Z")
        for second, there in ((pr(2, "b", "feat/next", text), "머지 전 (#1 머지됨, #2 남음)"),
                              (pr(2, "b", "feat/next", text, merged="2026-12-12T00:00:00Z"), "**머지됨** (12-12)")):
            got = rows(table([first, second, release], [1], {
                "feat/next": ["c1", "c2"], "main": ["c3"], "head3": ["c1"]}))
            self.assertEqual(got[2][3:], [there, "머지 전 (#1 머지됨, #2 남음)"], second["state"])

    def test_a_split_feature_is_ported_part_by_part(self):
        """Each part has its own name, as pr-review-loop asks: only then does the missing port show."""
        both, done = ["feat/next", "main"], dict(merged="2026-12-10T00:00:00Z")
        got = rows(table([
            pr(1, "a", "feat/next", body(("가: 서버", both), track=[2, 3]), **done),
            pr(2, "b", "feat/next", body(("가: 화면", both)), **done),
            pr(3, "a-main", "main", body(("가: 서버", both)), **done),
        ], [1], {"feat/next": ["c1", "c2"], "main": ["c3"]}))
        self.assertEqual(got[2:], [
            ["1", "가: 서버", "#1, #3", "**머지됨** (12-10)", "**머지됨** (12-10)"],
            ["2", "가: 화면", "#2", "**머지됨** (12-10)", "머지 전 (main용 PR 없음)"],
        ])

    def test_a_second_pr_that_leads_nowhere_keeps_the_feature_unmerged(self):
        prs = [pr(1, "a", "main", body(("가", ["main"]), track=[2]), merged="2026-12-10T00:00:00Z"),
               pr(2, "b", "wip", body(("가", ["main"])))]
        self.assertEqual(self.cell(prs, contains={"main": ["c1"]}), "머지 전 (#1 머지됨, #2 남음)")

    def test_the_pr_for_one_branch_does_not_hold_back_the_other(self):
        """main is synced into feat/next by an open PR, but the feature has its own PR there."""
        prs = [
            pr(1, "a", "feat/next", body(("가", ["feat/next", "main"]), track=[2]), merged="2026-12-10T00:00:00Z"),
            pr(2, "a-main", "main", body(("가", ["feat/next", "main"]))),
            pr(3, "main", "feat/next"),
        ]
        got = rows(table(prs, [1], {"feat/next": ["c1"], "main": []}))
        self.assertEqual(got[2][3:], ["**머지됨** (12-10)", "머지 전"])

    def test_branches_that_point_at_each_other_do_not_loop(self):
        prs = [pr(1, "a", "b", body(("가", ["main"]))), pr(2, "b", "a")]
        self.assertEqual(self.cell(prs), "머지 전 (main용 PR 없음)")

    def test_a_pipe_in_a_feature_name_does_not_split_the_row(self):
        prs = [pr(1, "a", "main", body(("a|b", ["main"])))]
        self.assertIn(r"| a\|b |", table(prs, [1], {"main": []}))


class BodyTest(unittest.TestCase):
    """A feature that cannot be read stops the table: a shorter table would look complete."""

    def refused(self, text, needle):
        with self.assertRaises(t.TableError) as e:
            table([pr(1, "a", "main", text)], [1], {"main": []})
        self.assertIn(needle, str(e.exception))

    def test_no_section(self):
        self.refused("## 변경 요약\n- 가: `main`", "#1")

    def test_no_features_in_the_section(self):
        self.refused("## 기능과 머지할 브랜치\n\n## 진행 상태\n- 가: `main`", "#1")

    def test_a_feature_without_a_branch(self):
        self.refused("## 기능과 머지할 브랜치\n- 가: `main`\n- 나", "- 나")

    def test_any_line_that_is_not_read_stops_the_table(self):
        for line in ("1. 나: `main`", "+ 나: `main`", "나: `main`", "**함께 추적할 PR**: #2",
                     "함께 추적할 PR: https://github.com/acme/engine/pull/2", "함께 추적할 PR: other/repo#2",
                     "함께 추적할 PR: #2,\n#3", "함께 추적할 PR:", "### 나중에\n- 나: `main`"):
            self.refused("## 기능과 머지할 브랜치\n- 가: `main`\n" + line, line.split("\n")[-1 if "#3" in line else 0])

    def test_a_branch_written_twice_is_one_column(self):
        text = body(("가", ["main", "main"]))
        self.assertEqual(rows(table([pr(1, "a", "main", text)], [1], {"main": []}))[0], ["", "기능", "PR", "main"])

    def test_an_api_error_is_not_read_as_a_missing_branch(self):
        fake = FakeGitHub([pr(1, "a", "main", body(("가", ["main"])))], {"main": []})

        def limited(args):
            if args[0] == "api":
                return '{"message":"API rate limit exceeded","status":"403"}'
            return fake(args)

        with self.assertRaises(t.TableError) as e:
            t.render("acme/engine", [1], {}, limited, now=NOW, tz=timezone.utc)
        self.assertIn("rate limit", str(e.exception))
        self.assertNotIn("본문을 고친", str(e.exception))

    def test_the_heading_level_and_crlf_do_not_matter(self):
        text = "### 기능과 머지할 브랜치\r\n* 가: 나: `main`\r\n### 테스트\r\n- 없음\r\n"
        self.assertEqual(rows(table([pr(1, "a", "main", text)], [1], {"main": []}))[2][1], "가: 나")

    def test_the_template_in_an_html_comment_is_not_a_feature(self):
        text = "## 기능과 머지할 브랜치\n<!--\n- <기능>: `<브랜치>`\n-->\n- 가: `main`"
        self.assertEqual(len(rows(table([pr(1, "a", "main", text)], [1], {"main": []}))), 3)

    def test_a_branch_that_does_not_exist_is_an_error(self):
        with self.assertRaises(t.TableError) as e:
            table([pr(1, "a", "main", body(("가", ["mian"])))], [1], {"main": []})
        self.assertIn("#1: `mian`", str(e.exception))


class CommandTest(unittest.TestCase):
    def run_command(self, argv, fake):
        real, w.gh = w.gh, fake
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = w.main(argv)
        finally:
            w.gh = real
        return code, out.getvalue()

    def test_the_watch_script_prints_the_table(self):
        fake = FakeGitHub([pr(1, "a", "main", body(("가", ["main"])))], {"main": []})
        code, out = self.run_command(
            ["table", "https://github.com/acme/engine/pull/1", "--label", "main=메인"], fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(rows(out)[0], ["", "기능", "PR", "메인"])

    def test_a_body_without_the_section_is_reported_as_an_error_event(self):
        fake = FakeGitHub([pr(1, "a", "main", "")], {"main": []})
        code, out = self.run_command(["table", "1", "--repo", "acme/engine"], fake)
        self.assertEqual(code, 1)
        self.assertIn("기능과 머지할 브랜치", json.loads(out)["hint"])

    def test_usage_errors(self):
        for argv in (["table"], ["table", "x", "--repo", "a/b"], ["table", "1", "--repo", "a/b", "--label", "main"],
                     ["table", "1", "--repo", "a/b", "--nope"],
                     ["table", "https://github.com/a/b/pull/1", "https://github.com/a/c/pull/2"]):
            code, out = self.run_command(argv, FakeGitHub([]))
            self.assertEqual((code, json.loads(out)["event"]), (2, "error"), argv)


class SkillTextTest(unittest.TestCase):
    def test_the_skill_template_is_what_the_script_reads(self):
        skill = (ROOT / "skills" / "pr-review-loop" / "SKILL.md").read_text(encoding="utf-8")
        block = re.search(r"```markdown\n(## %s\n.*?)```" % t.SECTION, skill, re.S)
        self.assertIsNotNone(block, "pr-review-loop shows no template for the section")
        features, track = t.parse_body(block.group(1))
        self.assertTrue(features)
        self.assertTrue(all(branches for _, branches in features))
        self.assertTrue(track)

    def test_both_skills_call_the_table_command(self):
        for name in ("pr-review-loop", "pr-merge-loop"):
            skill = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("pr_merge_watch.py\" table", skill, name)

    def test_only_the_standard_library(self):
        source = (SCRIPTS / "feature_table.py").read_text(encoding="utf-8")
        imports = set(re.findall(r"^(?:from|import)\s+([A-Za-z_][\w.]*)", source, re.M))
        self.assertEqual(imports - {"__future__", "datetime", "json", "re", "typing", "urllib.parse"}, set())


if __name__ == "__main__":
    unittest.main()
