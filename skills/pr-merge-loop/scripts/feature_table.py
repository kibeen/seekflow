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
from typing import NamedTuple
from urllib.parse import quote

SECTION = "기능과 머지할 브랜치"
TRACK = "함께 추적할 PR"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_FEATURE_RE = re.compile(r"^[-*]\s+(.+?)\s*:\s*(`[^`]+`(?:\s*,\s*`[^`]+`)*)$")
_TRACK_RE = re.compile(r"^(?:[-*]\s+)?%s\s*:\s*(#\d+(?:\s*,\s*#\d+)*)$" % TRACK)
_PR_FIELDS = (
    "number,title,state,body,baseRefName,headRefName,headRefOid,mergedAt,mergeCommit,isCrossRepository"
)


class TableError(Exception):
    """The table cannot be trusted as it stands; the message says what to fix."""


def parse_body(text):
    """The features of a PR body as ([(name, [branch, ...]), ...], [tracked PR number, ...]).

    Every line of the section has to be one of the two forms. Whatever is not read is an
    error, because a feature or a tracked PR that drops out here is missing from the table.
    """
    text = re.sub(r"<!--.*?-->", "", (text or "").replace("\r\n", "\n"), flags=re.S)
    level, found, features, track, unread = 0, False, [], [], []
    for line in (raw.strip() for raw in text.split("\n")):
        heading = _HEADING_RE.match(line)
        if heading and not (level and len(heading.group(1)) > level):
            level = len(heading.group(1)) if heading.group(2) == SECTION else 0
            found = found or bool(level)
            continue
        if not level or not line:
            continue
        tracked, feature = _TRACK_RE.match(line), _FEATURE_RE.match(line)
        if tracked:
            track += [int(n) for n in re.findall(r"#(\d+)", tracked.group(1))]
        elif feature:
            branches = re.findall(r"`([^`]+)`", feature.group(2))
            features.append((feature.group(1), list(dict.fromkeys(branches))))
        else:
            unread.append(line)
    if not found:
        raise TableError("본문에 `## %s` 절이 없다" % SECTION)
    if unread:
        raise TableError(
            "`## %s` 절에는 `- 기능: `브랜치`, `브랜치`` 줄과 `%s: #번호, #번호` 줄만 쓴다. 읽지 못한 줄: %s"
            % (SECTION, TRACK, " / ".join(unread)))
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

    def has_branch(self, branch):
        path = "repos/%s/branches/%s" % (self.repo, quote(branch, safe=""))
        answer = self._gh(["api", path, "--jq", ".name"]).strip()
        if answer == branch or not answer.startswith("{"):
            return answer == branch  # another name: GitHub redirects a renamed branch
        if str(json.loads(answer).get("status")) == "404":
            return False
        raise TableError("`%s` 브랜치가 있는지 확인하지 못했다: %s" % (branch, answer[:200]))

    def default_branch(self):
        return self._gh([
            "repo", "view", self.repo, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name",
        ]).strip()


class Trace(NamedTuple):
    """How far one PR got towards one branch."""

    kind: str  # landed, pending, stale, lost
    at: str | None = None  # landed: when; None when no PR says so
    route: tuple = ()  # pending: the open PRs still to merge, in order; stale: the open PR, the merged one
    through: tuple = ()  # the branches passed on the way


def trace(repo, pull, branch, targets, seen=()):
    """Follow `pull` from its base to `branch`; None when no PR leads there.

    A carrier that was squashed leaves no trace of the feature's own commit in the branch,
    so the commit is looked up in the carrier's head and the carrier is followed instead.
    """
    if pull["state"] == "CLOSED" or pull["number"] in seen:
        return None
    base, is_open = pull["baseRefName"], pull["state"] == "OPEN"
    commit = None if is_open else pull["mergeCommit"]["oid"]
    if base == branch:
        if is_open:
            return Trace("pending", route=(pull,))
        return Trace("landed", at=pull["mergedAt"]) if repo.contains(branch, commit) else Trace("lost")
    found = []
    for carrier in repo.pulls_from(base):
        onward = trace(repo, carrier, branch, targets, tuple(seen) + (pull["number"],))
        if onward is None:
            continue
        onward = onward._replace(through=(base,) + onward.through)
        carrier_open = carrier["state"] == "OPEN"
        if not is_open:
            if repo.contains(carrier["headRefOid"], commit):
                found.append(onward)
            elif carrier_open or pull["mergedAt"] <= carrier["mergedAt"]:
                # It was merged into this branch while the carrier was open, yet it is not there:
                # the branch was rewritten, and the feature may be in it under another commit.
                found.append(Trace("lost", through=onward.through))
        elif carrier_open:
            found.append(onward._replace(route=(pull,) + onward.route) if onward.kind == "pending" else onward)
        elif base not in targets:
            # A long-lived branch was merged before and will be again; any other is finished.
            found.append(Trace("stale", route=(pull, carrier), through=onward.through))
    landed = [t for t in found if t.kind == "landed"]
    if landed:
        return min(landed, key=lambda t: t.at or "~")
    if not is_open and repo.contains(branch, commit):
        return Trace("landed", through=(base,))
    order = ("pending", "lost", "stale")
    return min(found, key=lambda t: order.index(t.kind), default=None)


def _day(stamp, now, tz):
    at = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(tz)
    return at.strftime("%m-%d" if at.year == now.astimezone(tz).year else "%Y-%m-%d")


def _note(trace_, label):
    """A line for an open PR whose own merge does not bring the feature to the branch."""
    route = trace_.route
    if trace_.kind == "stale":
        return (
            "#%d: base 가 이미 머지된 #%d 브랜치다. %s까지 가는 PR 이 없다. base 를 바꾸거나, "
            "계속 쓰는 브랜치면 PR 본문의 `%s` 절에 그 브랜치도 적는다."
        ) % (route[0]["number"], route[1]["number"], label, SECTION)
    if len(route) < 2:
        return None
    rest = ", ".join("#%d" % p["number"] for p in route[1:])
    return "#%d: #%d 브랜치 위에 있다. %s까지 %s 도 머지돼야 한다." % (
        route[0]["number"], route[1]["number"], label, rest)


def _numbers(pulls):
    return ", ".join("#%d" % n for n in dict.fromkeys(p["number"] for p in pulls))


def cell(repo, pulls, branch, targets, label, now, tz):
    """(text, notes): what the table says about one feature in one branch it has to reach.

    The feature is merged when every PR that holds it is. Once a PR was made for this very
    branch, the ones made for its other branches do not count here. Without such a PR all of
    them do: they get here by way of the other branch, and a release may have carried only some.

    The PR bodies do not say which part of a feature a PR holds. When a feature is split over
    PRs and also ported, each part needs a name of its own (pr-review-loop says so): under one
    name, a port of one part reads as a port of the whole feature.

    While a PR made for this branch is open the feature counts as unmerged, even if its
    content already came in another way.
    """
    traces = [(p, trace(repo, p, branch, targets)) for p in pulls]
    others = set(targets) - {branch}
    live = [(p, t) for p, t in traces if t]
    direct = [(p, t) for p, t in live if not others & set(t.through)]
    live = direct or live
    landed = [(p, t) for p, t in live if t.kind == "landed"]
    lost = [p for p, t in live if t.kind == "lost"]
    left = [(p, t) for p, t in live if t.kind in ("pending", "stale")]
    nowhere = [
        p for p, t in traces if t is None and p["state"] != "CLOSED"
        and not (direct and any(trace(repo, p, o, targets) for o in others))
    ]
    notes = [n for n in (_note(t, label) for _, t in left) if n]
    if landed and (left or nowhere):
        return "머지 전 (%s 머지됨, %s 남음)" % (
            _numbers(p for p, _ in landed), _numbers([p for p, _ in left] + nowhere)), notes
    if left:
        if all(p["state"] == "MERGED" for p, _ in left):
            return "머지 전 (%s 브랜치에는 머지됨)" % _numbers(t.route[0] for _, t in left), notes
        return "머지 전", notes
    if lost:
        return "확인 필요 (%s 의 머지 커밋을 찾지 못함)" % _numbers(lost), []
    if landed:
        days = [t.at for _, t in landed]
        return "**머지됨**" + ("" if None in days else " (%s)" % _day(max(days), now, tz)), []
    closed = [
        p for p in pulls
        if p["state"] == "CLOSED" and trace(repo, dict(p, state="OPEN"), branch, targets)
    ]
    if closed:
        return "머지 전 (%s 닫힘)" % _numbers(closed), []
    return "머지 전 (%s용 PR 없음)" % label, []


def collect(repo, numbers):
    """Every feature of the given PRs and of the PRs they track: {name: (branches, pulls)}."""
    features, queue, seen, broken, known = {}, list(numbers), set(), [], {}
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
        for branch in dict.fromkeys(b for _, branches in found for b in branches):
            if branch not in known:
                known[branch] = repo.has_branch(branch)
            if not known[branch]:
                broken.append("#%d: `%s` 브랜치가 저장소에 없다" % (number, branch))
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
            text, more = cell(repo, pulls, branch, branches, labels.get(branch, branch), now, tz)
            row.append(escape(text))
            notes += [n for n in more if n not in notes]
        out += line(row)
    return out + "".join("\n" + n + "\n" for n in notes)
