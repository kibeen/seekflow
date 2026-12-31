"""The work-issue skill and the places that hand over to it.

  python -m unittest discover -s tests
"""
from __future__ import annotations

import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "skills"


def skill(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


class WorkIssueTest(unittest.TestCase):
    def test_the_sections_the_other_skills_point_at_exist(self):
        text = skill("work-issue")
        for heading in ("## 1. 작업을 시작할 때", "## 2. 실험 결과가 나왔을 때", "## 3. 작업이 끝났을 때"):
            self.assertIn(heading, text)

    def test_every_skill_of_the_flow_hands_over_to_it(self):
        for name, pointers in {
            "prior-art-research": ("스킬 `work-issue` 로",),
            "pr-review-loop": ("스킬 `work-issue` 의 1", "스킬 `work-issue` 의 2", "스킬 `work-issue` 의 3"),
            "pr-merge-loop": ("스킬 `work-issue` 의 3",),
        }.items():
            for pointer in pointers:
                self.assertIn(pointer, skill(name), name)

    def test_a_taken_over_pr_is_checked_for_missing_results_whatever_its_state(self):
        """pr-review-loop sends an open or held PR to pr-merge-loop, so the check has to
        come before that split and exist on the other side too."""
        section = "빠진 결과 채우기"
        self.assertIn("### " + section, skill("work-issue"))
        review = skill("pr-review-loop")
        self.assertLess(review.index(section), review.index("`step=open` 이 있으면"))
        self.assertIn(section, skill("pr-merge-loop"))

    def test_the_pr_body_line_is_spelled_the_same_everywhere(self):
        for name in ("work-issue", "pr-review-loop", "pr-merge-loop"):
            self.assertIn("작업 이슈:", skill(name), name)

    def test_a_result_is_a_new_comment_and_never_an_edit(self):
        text = skill("work-issue")
        self.assertIn("<!-- work-issue step=result ", text)
        self.assertIn("이전 결과 코멘트와 이슈 본문은 그대로 두고", text)


if __name__ == "__main__":
    unittest.main()
