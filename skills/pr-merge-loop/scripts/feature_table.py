"""feature_table: which features reached which branches, as the table the skills report.

Run through the watcher, which supplies `gh` and the interpreter floor:

  python pr_merge_watch.py table <PR>... [--repo owner/name] [--label <branch>=<name>]...

One row per feature, one column per branch some feature has to reach. A PR that says
MERGED is not enough for "머지됨": it may have been merged into another PR's branch, so
the merge commit is looked up in the branch itself.

The PR body says which features it holds, which branches they have to reach and which other
PRs belong to the same work (`parse_body`), so any session can print the same table. A body
that cannot be read stops the table instead of leaving a row out: a shorter table looks complete.

Read-only. Standard library only.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import quote

SECTION = "기능과 머지할 브랜치"
TRACK = "함께 추적할 PR"

_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
_FEATURE_RE = re.compile(r"^[-*]\s+(.+?)\s*:\s*(`[^`]+`(?:\s*,\s*`[^`]+`)*)$")
_TRACK_RE = re.compile(r"^(?:[-*]\s+)?%s\s*:(.*)$" % TRACK)
_PR_FIELDS = (
    "number,title,state,body,baseRefName,headRefName,headRefOid,mergedAt,mergeCommit,isCrossRepository"
)


class TableError(Exception):
    """The table cannot be trusted as it stands; the message says what to fix."""


def parse_body(text):
    """The features of a PR body as ([(name, [branch, ...]), ...], [tracked PR number, ...])."""
    text = re.sub(r"<!--.*?-->", "", (text or "").replace("\r\n", "\n"), flags=re.S)
    inside, found, features, track, unread = False, False, [], [], []
    for line in (raw.strip() for raw in text.split("\n")):
        heading = _HEADING_RE.match(line)
        if heading:
            inside = heading.group(1) == SECTION
            found = found or inside
            continue
        if not inside or not line:
            continue
        tracked, feature = _TRACK_RE.match(line), _FEATURE_RE.match(line)
        if tracked:
            track += [int(n) for n in re.findall(r"#(\d+)", tracked.group(1))]
        elif feature:
            features.append((feature.group(1), re.findall(r"`([^`]+)`", feature.group(2))))
        elif re.match(r"^[-*]\s", line):
            unread.append(line)
    if not found:
        raise TableError("본문에 `## %s` 절이 없다" % SECTION)
    if unread:
        raise TableError("`- <기능>: `<브랜치>`` 형식이 아닌 줄이 있다: %s" % " / ".join(unread))
    if not features:
        raise TableError("`## %s` 절에 기능이 없다" % SECTION)
    return features, track


class Repository:
    """The few questions the table asks GitHub, each asked once."""

    def __init__(self, repo, gh):
        self.repo, self._gh = repo, gh
        self._heads, self._contains = {}, {}

    def pull(self, number):
        return json.loads(self._gh(["pr", "view", str(number), "--repo", self.repo, "--json", _PR_FIELDS]))

    def pulls_from(self, branch):
        """The PRs that carry this branch somewhere else. A fork's branch of the same name is another branch."""
        if branch not in self._heads:
            found = json.loads(self._gh([
                "pr", "list", "--repo", self.repo, "--head", branch, "--state", "all",
                "--limit", "100", "--json", _PR_FIELDS,
            ]))
            self._heads[branch] = [p for p in found if not p["isCrossRepository"]]
        return self._heads[branch]

    def contains(self, ref, commit):
        key = (ref, commit)
        if key not in self._contains:
            path = "repos/%s/compare/%s...%s" % (self.repo, quote(ref, safe=""), commit)
            status = self._gh(["api", path, "--jq", ".status"]).strip()
            if status not in ("identical", "behind", "ahead", "diverged"):
                raise TableError("`%s` 에 커밋 %s 가 있는지 확인하지 못했다: %s" % (ref, commit, status[:200]))
            self._contains[key] = status in ("identical", "behind")
        return self._contains[key]

    def default_branch(self):
        return self._gh([
            "repo", "view", self.repo, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name",
        ]).strip()


def landing(repo, pull, branch, seen=()):
    """The PR whose merge brought `pull` into `branch`, or None.

    A carrier that was squashed leaves no trace of the feature's own commit in the branch,
    so the commit is looked up in the carrier's head instead and the carrier is followed.
    """
    if pull["state"] != "MERGED" or pull["number"] in seen:
        return None
    commit = pull["mergeCommit"]["oid"]
    if pull["baseRefName"] == branch:
        return pull if repo.contains(branch, commit) else None
    for carrier in repo.pulls_from(pull["baseRefName"]):
        if carrier["state"] == "MERGED" and repo.contains(carrier["headRefOid"], commit):
            found = landing(repo, carrier, branch, tuple(seen) + (pull["number"],))
            if found:
                return found
    return None


def carriers(repo, pull, branch, seen=()):
    """The open PRs `pull` still has to travel through to reach `branch`; None when no PR leads there."""
    if pull["baseRefName"] == branch:
        return []
    if pull["number"] in seen:
        return None
    for carrier in repo.pulls_from(pull["baseRefName"]):
        if carrier["state"] != "OPEN":
            continue
        rest = carriers(repo, carrier, branch, tuple(seen) + (pull["number"],))
        if rest is not None:
            return [carrier] + rest
    return None


def _day(stamp, now, tz):
    at = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(tz)
    return at.strftime("%m-%d" if at.year == now.astimezone(tz).year else "%Y-%m-%d")


def _stacked(route, label):
    """A line for an open PR whose own merge does not reach the branch yet."""
    if len(route) < 2:
        return None
    rest = ", ".join("#%d" % p["number"] for p in route[1:])
    return "#%d: #%d 브랜치 위에 있다. %s까지 %s 도 머지돼야 한다." % (
        route[0]["number"], route[1]["number"], label, rest)


def cell(repo, pulls, branch, label, now, tz):
    """(text, note): what the table says about one feature in one branch it has to reach."""
    for pull in pulls:
        found = landing(repo, pull, branch)
        if found:
            return "**머지됨** (%s)" % _day(found["mergedAt"], now, tz), None
    merged = [p for p in pulls if p["state"] == "MERGED"]
    for pull in merged:
        if pull["baseRefName"] == branch:
            return "확인 필요 (#%d 의 머지 커밋이 이 브랜치에 없음)" % pull["number"], None
    if any(repo.contains(branch, p["mergeCommit"]["oid"]) for p in merged):
        return "**머지됨**", None
    for pull in pulls:
        route = carriers(repo, pull, branch) if pull["state"] != "CLOSED" else None
        if route is None:
            continue
        if pull["state"] == "MERGED":
            return "머지 전 (#%d 브랜치에는 머지됨)" % route[0]["number"], _stacked(route, label)
        return "머지 전", _stacked([pull] + route, label)
    for pull in pulls:
        if pull["state"] == "CLOSED" and carriers(repo, pull, branch) is not None:
            return "머지 전 (#%d 닫힘)" % pull["number"], None
    return "머지 전 (%s용 PR 없음)" % label, None


def collect(repo, numbers):
    """Every feature of the given PRs and of the PRs they track: {name: (branches, pulls)}."""
    features, queue, seen, broken = {}, list(numbers), set(), []
    while queue:
        number = queue.pop(0)
        if number in seen:
            continue
        seen.add(number)
        pull = repo.pull(number)
        try:
            found, track = parse_body(pull["body"])
        except TableError as e:
            broken.append("#%d: %s" % (number, e))
            continue
        for name, branches in found:
            wanted, pulls = features.setdefault(name, ([], []))
            wanted += [b for b in branches if b not in wanted]
            if pull not in pulls:
                pulls.append(pull)
        queue += track
    if broken:
        raise TableError("PR 본문을 고친 뒤 다시 실행한다. " + "; ".join(broken))
    return features


def render(repo_name, numbers, labels, gh, now=None, tz=None):
    """The markdown table, and under it the open PRs that need another PR merged as well."""
    now = now or datetime.now().astimezone()
    repo = Repository(repo_name, gh)
    features = collect(repo, numbers)
    columns = []
    for branches, _ in features.values():
        columns += [b for b in branches if b not in columns]
    if len(columns) > 1:
        default = repo.default_branch()
        columns.sort(key=lambda b: b == default)  # stable: the rest keep the order they were written in

    def escape(text):
        return text.replace("|", "\\|")

    def line(cells):
        return "| " + " | ".join(cells) + " |\n"

    out = line(["", "기능", "PR"] + [escape(labels.get(b, b)) for b in columns])
    out += "|" + "---|" * (3 + len(columns)) + "\n"
    notes = []
    for index, (name, (branches, pulls)) in enumerate(features.items(), 1):
        row = [str(index), escape(name), ", ".join("#%d" % p["number"] for p in pulls)]
        for branch in columns:
            if branch not in branches:
                row.append("대상 아님")
                continue
            text, note = cell(repo, pulls, branch, labels.get(branch, branch), now, tz)
            row.append(escape(text))
            if note and note not in notes:
                notes.append(note)
        out += line(row)
    return out + "".join("\n" + n + "\n" for n in notes)
