#!/usr/bin/env python3
"""Picks the issue Claude fixes next, marks it as taken, and tells the workflow its number.

An issue is picked only if triage labelled it `claude:ready` and nothing has set it aside since. With
WANTED set (the triage workflow passes the issue it just read) only that issue is considered.
Writes `number=<n>` to GITHUB_OUTPUT, or `number=` when there is nothing to do.

Before picking, and when called as `pick_issue.py tidy`, it closes the issues whose fix has merged. Then,
and when called as `pick_issue.py sweep`, it hands the fixes that are stuck to the maintainer.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys

READY = "claude:ready"
TAKEN = "claude:working"
BLOCKERS = (TAKEN, "needs-maintainer", "needs-info", "duplicate", "out-of-scope", "hold")
HANDED = ("needs-maintainer", "hold")     # a pull request with one of these is the maintainer's already
BRANCH = re.compile(r"claude/issue-[1-9][0-9]{0,8}")
SHA = re.compile(r"[0-9a-f]{40}")
MAX_OPEN = 3        # fixes waiting to merge; no new one starts beyond this
MAX_PER_DAY = 6     # fixes opened in the last 24 hours
STUCK_AFTER_HOURS = 3   # a healthy fix merges within about an hour of being opened
HANDED_OVER = "This does not merge by itself. The maintainer decides."
LATER = "A fix for this starts later: only a few fixes are worked on at a time."


def _labels(issue: dict) -> set[str]:
    return {l.get("name") for l in issue.get("labels") or [] if isinstance(l, dict)}


def eligible(issue: dict) -> bool:
    labels = _labels(issue)
    return READY in labels and not labels.intersection(BLOCKERS)


def choose(issues: list[dict], wanted: int | None) -> int | None:
    """The number of the issue to fix: the wanted one if it is eligible, otherwise the oldest eligible one."""
    ok = [i for i in issues if isinstance(i.get("number"), int) and eligible(i)]
    if wanted is not None:
        return wanted if any(i["number"] == wanted for i in ok) else None
    ok.sort(key=lambda i: (str(i.get("createdAt") or ""), i["number"]))
    return ok[0]["number"] if ok else None


def count_fixes(prs: list[dict]) -> int:
    """How many of these pull requests are Claude's own fixes: a claude/issue-N branch in this repository.

    A pull request from a fork can name its branch anything, so those never count.
    """
    return sum(1 for p in prs if p.get("isCrossRepository") is False
               and isinstance(p.get("headRefName"), str) and BRANCH.fullmatch(p["headRefName"]))


def may_start(open_fixes: int, fixes_today: int) -> bool:
    return open_fixes < MAX_OPEN and fixes_today < MAX_PER_DAY


def _own_fix(pr: dict) -> bool:
    """Whether a pull request is one of Claude's own fixes: opened by the workflows' bot from the branch
    claude/issue-N in this repository, into main. Anyone can name a branch in a fork."""
    author = pr.get("author") or {}
    return (pr.get("isCrossRepository") is False and pr.get("baseRefName") == "main"
            and author.get("is_bot") is True and author.get("login") == "app/github-actions"
            and isinstance(pr.get("headRefName"), str) and bool(BRANCH.fullmatch(pr["headRefName"]))
            and isinstance(pr.get("number"), int))


def fixed(issues: list[dict], merged: list[dict]) -> list[tuple[int, int]]:
    """(issue, pull request) for every issue Claude was working on whose fix has merged.

    Only Claude's own fix counts, merged into main.
    """
    by_branch = {p["headRefName"]: p["number"] for p in merged if _own_fix(p)}
    done = []
    for i in issues:
        number = i.get("number")
        if isinstance(number, int) and TAKEN in _labels(i) and f"claude/issue-{number}" in by_branch:
            done.append((number, by_branch[f"claude/issue-{number}"]))
    return sorted(done)


def _opened(pr: dict) -> datetime.datetime | None:
    try:
        return datetime.datetime.strptime(str(pr.get("createdAt")), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def stuck(prs: list[dict], tests: dict[int, str | None], now: datetime.datetime) -> list[tuple[int, str]]:
    """(pull request, reason) for every one of Claude's open fixes that will not merge by itself.

    `tests` holds the state of the newest `tests` status on each one's head commit. A fix is stuck when
    its tests failed, or when it is still open long after a healthy fix would have merged. One labelled
    for the maintainer or held is the maintainer's already and is left alone.
    """
    found = []
    for p in prs:
        if not _own_fix(p) or _labels(p).intersection(HANDED):
            continue
        opened = _opened(p)
        if tests.get(p["number"]) in ("failure", "error"):
            found.append((p["number"], "The tests failed."))
        elif opened is not None and now - opened > datetime.timedelta(hours=STUCK_AFTER_HOURS):
            found.append((p["number"], "It has not merged three hours after it was opened."))
    return sorted(found)


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def tidy() -> list[tuple[int, int]]:
    """Close the issues whose fix has merged. GitHub does not do it for a pull request a workflow opened."""
    issues = json.loads(_gh("issue", "list", "--state", "open", "--label", TAKEN, "--limit", "100",
                            "--json", "number,labels"))
    if not issues:
        return []
    prs = json.loads(_gh("pr", "list", "--state", "merged", "--limit", "100",
                         "--json", "number,headRefName,isCrossRepository,baseRefName,author"))
    done = fixed(issues, prs)
    for issue, pull in done:
        _gh("issue", "close", str(issue), "--comment", f"Fixed by pull request #{pull}, which has been merged.")
        _gh("issue", "edit", str(issue), "--remove-label", TAKEN)
        print(f"Closed issue #{issue}: fixed by pull request #{pull}.")
    return done


def _tests(sha: object) -> str | None:
    """The state of the newest `tests` status on a commit, or None while it has none."""
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        return None
    combined = json.loads(_gh("api", f"repos/{os.environ['GH_REPO']}/commits/{sha}/status"))
    states = [s.get("state") for s in combined.get("statuses") or []
              if isinstance(s, dict) and s.get("context") == "tests"]
    return states[0] if states else None


def sweep() -> list[tuple[int, str]]:
    """Hand Claude's fixes that are stuck to the maintainer: auto-merge taken back, labelled, told why once."""
    prs = json.loads(_gh("pr", "list", "--state", "open", "--limit", "100", "--json",
                         "number,headRefName,headRefOid,isCrossRepository,baseRefName,author,labels,createdAt"))
    tests = {p["number"]: _tests(p.get("headRefOid")) for p in prs if _own_fix(p)}
    handed = []
    for number, reason in stuck(prs, tests, datetime.datetime.now(datetime.timezone.utc)):
        try:
            _gh("pr", "merge", str(number), "--disable-auto")
        except subprocess.CalledProcessError as error:      # the label and the comment still say it
            print(f"Could not take auto-merge back on pull request #{number}: {error.stderr.strip() or error}")
        try:
            _gh("pr", "edit", str(number), "--add-label", "needs-maintainer")
        except subprocess.CalledProcessError as error:      # the label is what keeps the comment to one
            print(f"Could not label pull request #{number}: {error.stderr.strip() or error}")
            continue
        _gh("pr", "comment", str(number), "--body", f"{HANDED_OVER}\n\n- {reason}")
        print(f"Handed pull request #{number} to the maintainer: {reason}")
        handed.append((number, reason))
    return handed


def tell_later(number: int) -> bool:
    """Tell a ready issue, once, that its fix waits for the limit. True if it was told now.

    Triage starts the fix again for every new comment on a ready issue, so an earlier word is looked for.
    """
    issue = json.loads(_gh("issue", "view", str(number), "--json", "number,labels,comments"))
    told = any(isinstance(c, dict) and str(c.get("body") or "").strip() == LATER
               for c in issue.get("comments") or [])
    if told or not eligible(issue):
        return False
    _gh("issue", "comment", str(number), "--body", LATER)
    return True


def main() -> int:
    if sys.argv[1:] == ["tidy"]:
        tidy()
        return 0
    if sys.argv[1:] == ["sweep"]:
        sweep()
        return 0
    try:
        tidy()
    except subprocess.CalledProcessError as error:      # tidying up must not stop the next fix
        print(f"Could not close fixed issues: {error.stderr.strip() or error}")
    try:
        sweep()
    except subprocess.CalledProcessError as error:      # nor must handing stuck fixes over
        print(f"Could not hand stuck fixes to the maintainer: {error.stderr.strip() or error}")
    wanted = os.environ.get("WANTED", "").strip()
    wanted_number = int(wanted) if wanted.isdigit() else None
    fields = "headRefName,isCrossRepository"
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    open_fixes = count_fixes(json.loads(_gh("pr", "list", "--state", "open", "--limit", "100", "--json", fields)))
    today = count_fixes(json.loads(_gh("pr", "list", "--state", "all", "--limit", "100", "--json", fields,
                                       "--search", f"created:>={since}")))
    number = None
    if not may_start(open_fixes, today):
        print(f"{open_fixes} fixes are waiting to merge and {today} were opened today; not starting another.")
        if wanted_number is not None and tell_later(wanted_number):
            print(f"Told issue #{wanted_number} that its fix starts later.")
    else:
        issues = json.loads(_gh("issue", "list", "--state", "open", "--label", READY, "--limit", "100",
                                "--json", "number,labels,createdAt"))
        number = choose(issues, wanted_number)
        if number is None:
            print("No issue is ready for a fix.")
        else:
            _gh("issue", "edit", str(number), "--add-label", TAKEN)
            print(f"Picked issue #{number}.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"number={number if number is not None else ''}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
