"""The repository's own automation: what Claude may label, which issue it picks up, what merges by itself.

These rules are plain scripts (.github/scripts) so that they can be tested here and cannot be talked out
of their decision by the text of an issue or a pull request.
"""
import datetime
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = load("merge_gate")
issue_action = load("issue_action")
pick = load("pick_issue")
rel = load("release_plan")


# ---------------------------------------------------------------- what merges by itself
def pr(**over):
    base = {"author": "github-actions[bot]", "author_type": "Bot", "head_ref": "claude/issue-7",
            "head_sha": "a" * 40, "base_ref": "main", "same_repo": True, "draft": False, "state": "open",
            "merged": False, "labels": [],
            "issue": {"number": 7, "state": "open", "labels": ["bug", "claude:working"]},
            "files": [{"path": "src/jewelcase/core/plan.py", "status": "modified", "additions": 12, "deletions": 3},
                      {"path": "tests/test_plan.py", "status": "modified", "additions": 20, "deletions": 0}]}
    base.update(over)
    return base


def files(*paths):
    return [{"path": p, "status": "modified", "additions": 3, "deletions": 1} for p in paths]


APPROVE = {"verdict": "approve", "reasons": []}


def test_a_small_reviewed_fix_from_claude_merges_by_itself():
    assert gate.decide(pr(), APPROVE) == {"automated": True, "ok": True, "merge": True, "reasons": []}


def test_a_persons_pull_request_is_never_merged_by_the_gate_and_never_blocked_by_it():
    for who in (pr(author="someone", author_type="User", head_ref="fix-typo"),
                pr(author="someone", author_type="User"),
                pr(same_repo=False),
                pr(author="dependabot[bot]"),
                pr(author="github-actions[bot]", author_type="User"),        # a person named like the bot
                pr(head_ref="claude/something-else"),                        # not a fix for an issue
                pr(head_ref="xclaude/issue-7"), pr(head_ref="claude/issue-7/x")):
        d = gate.decide(who, APPROVE)
        assert d["automated"] is False and d["ok"] is True and d["merge"] is False


@pytest.mark.parametrize("path", [
    "src/jewelcase/core/plan.py", "src/jewelcase/ui/window.py", "tests/test_plan.py", "tests/ui/test_window.py",
    "src/jewelcase/core/__init__.py", "README.md"])
def test_a_fix_may_change_code_tests_and_the_readme(path):
    assert gate.allowed(path)


@pytest.mark.parametrize("path", [
    ".github/workflows/gate.yml", ".github/scripts/merge_gate.py", ".claude/settings.json", "CLAUDE.md",
    "src/jewelcase/CLAUDE.md", "tests/AGENTS.md", "LICENSE", "pyproject.toml", "uv.lock", "pytest.ini", "tox.ini",
    "setup.cfg", "conftest.py", "tests/conftest.py", "tests/ui/uihelpers.py", "packaging/build-appimage.sh",
    "SECURITY.md", "CONTRIBUTING.md", "docs/how-this-was-built.md", "tests/test_automation.py",
    "src/jewelcase/data/emulators.toml", "src/jewelcase/data/jewelcase.svg", ".gitattributes", ".python-version",
    "notes.txt", "src/other/thing.py", "src/jewelcase/../../x.py", "tests/test_x.py/..", "", "README.md/x",
    "src/jewelcase/__init__.py"])                       # it states the version, which decides on releases
def test_anything_else_waits_for_the_maintainer(path):
    assert not gate.allowed(path)
    d = gate.decide(pr(files=pr()["files"] + files(path)), APPROVE)
    assert d["automated"] is True and d["ok"] is False and d["merge"] is False


def test_the_reason_names_the_file():
    d = gate.decide(pr(files=pr()["files"] + files("pyproject.toml")), APPROVE)
    assert "pyproject.toml" in " ".join(d["reasons"])


def test_moving_a_file_counts_as_touching_both_places():
    moved = [{"path": "src/jewelcase/core/x.py", "previous_path": ".github/workflows/gate.yml", "status": "renamed",
              "additions": 0, "deletions": 0}]
    assert gate.decide(pr(files=pr()["files"] + moved), APPROVE)["merge"] is False


def test_a_fix_may_not_delete_move_or_hollow_out_a_test():
    gone = [{"path": "tests/test_plan.py", "status": "removed", "additions": 0, "deletions": 200}]
    moved = [{"path": "tests/test_plan2.py", "previous_path": "tests/test_plan.py", "status": "renamed",
              "additions": 0, "deletions": 0}]
    hollow = [{"path": "src/jewelcase/core/plan.py", "status": "modified", "additions": 5, "deletions": 0},
              {"path": "tests/test_plan.py", "status": "modified", "additions": 4, "deletions": 300}]
    for change in (gone, moved, hollow):
        assert gate.decide(pr(files=change), APPROVE)["merge"] is False


def test_a_fix_that_changes_code_must_come_with_a_test():
    assert gate.decide(pr(files=files("src/jewelcase/core/plan.py")), APPROVE)["merge"] is False
    assert gate.decide(pr(files=files("README.md")), APPROVE)["merge"] is True


def test_a_large_change_waits_for_the_maintainer():
    big = [{"path": "src/jewelcase/core/plan.py", "status": "modified", "additions": gate.MAX_LINES, "deletions": 1},
           {"path": "tests/test_plan.py", "status": "modified", "additions": 1, "deletions": 0}]
    many = [{"path": f"tests/test_{i}.py", "status": "added", "additions": 1, "deletions": 0}
            for i in range(gate.MAX_FILES + 1)]
    assert gate.decide(pr(files=big), APPROVE)["merge"] is False
    assert gate.decide(pr(files=many), APPROVE)["merge"] is False
    assert gate.decide(pr(files=[]), APPROVE)["merge"] is False


def test_the_fix_must_belong_to_an_open_issue_that_claude_was_given():
    for issue in (None, {}, {"number": 8, "state": "open", "labels": ["claude:working"]},
                  {"number": 7, "state": "closed", "labels": ["claude:working"]},
                  {"number": 7, "state": "open", "labels": ["bug"]},
                  {"number": 7, "state": "open", "labels": ["claude:working", "hold"]},
                  {"number": 7, "state": "open", "labels": ["claude:working", "needs-maintainer"]},
                  {"number": 7, "state": "open", "labels": None}):
        d = gate.decide(pr(issue=issue), APPROVE)
        assert d["automated"] is True and d["merge"] is False, issue


def test_only_a_pull_request_into_main_merges():
    assert gate.decide(pr(base_ref="release"), APPROVE)["merge"] is False


@pytest.mark.parametrize("review", [None, {}, {"verdict": "reject", "reasons": ["adds a network call"]},
                                    {"verdict": "APPROVE!"}, {"reasons": []}, "approve", {"verdict": ["approve"]}])
def test_without_a_clear_approval_from_the_reviewer_nothing_merges(review):
    d = gate.decide(pr(), review)
    assert d["ok"] is False and d["merge"] is False


def test_the_reviewers_reasons_are_passed_on():
    d = gate.decide(pr(), {"verdict": "reject", "reasons": ["adds a network call", 5]})
    assert "adds a network call" in " ".join(d["reasons"])


def test_the_rules_can_be_checked_before_the_review_is_paid_for():
    assert gate.decide(pr(), None, rules_only=True) == {"automated": True, "ok": True, "merge": False, "reasons": []}
    assert gate.decide(pr(labels=["hold"]), None, rules_only=True)["ok"] is False


def test_a_draft_or_a_held_pull_request_does_not_merge():
    assert gate.decide(pr(draft=True), APPROVE)["merge"] is False
    for label in ("needs-maintainer", "hold"):
        assert gate.decide(pr(labels=[label]), APPROVE)["merge"] is False


def test_facts_that_are_missing_or_odd_mean_no_merge():
    for odd in (pr(files=None), pr(files=[{"path": 5}]), pr(labels=None), pr(draft=None), pr(base_ref=None),
                pr(files=[{"path": "tests/test_a.py", "status": "modified", "additions": "many", "deletions": 0}])):
        d = gate.decide(odd, APPROVE)
        assert d["automated"] is True and d["ok"] is False and d["merge"] is False
    for nothing in (None, {}, "x", {"author": "github-actions[bot]"}):
        assert gate.decide(nothing, APPROVE)["merge"] is False


def test_the_facts_are_read_from_what_github_reports():
    """The shape GitHub's API gives (pulls/N, pulls/N/files, issues/N), cut down to the fields that are used."""
    api_pr = {"user": {"login": "github-actions[bot]", "type": "Bot"}, "draft": False, "state": "open",
              "merged": False, "labels": [{"name": "bug"}],
              "head": {"ref": "claude/issue-7", "sha": "b" * 40, "repo": {"full_name": "me/jewelcase"}},
              "base": {"ref": "main", "repo": {"full_name": "me/jewelcase"}}}
    api_files = [{"filename": "src/jewelcase/core/plan.py", "status": "modified", "additions": 2, "deletions": 1},
                 {"filename": "tests/test_b.py", "previous_filename": "tests/test_a.py", "status": "renamed",
                  "additions": 0, "deletions": 0}]
    api_issue = {"number": 7, "state": "open", "labels": [{"name": "claude:working"}]}
    f = gate.facts(api_pr, api_files, api_issue)
    assert f["author"] == "github-actions[bot]" and f["author_type"] == "Bot" and f["same_repo"] is True
    assert f["head_ref"] == "claude/issue-7" and f["head_sha"] == "b" * 40 and f["base_ref"] == "main"
    assert f["labels"] == ["bug"] and f["issue"] == {"number": 7, "state": "open", "labels": ["claude:working"]}
    assert f["files"][1] == {"path": "tests/test_b.py", "previous_path": "tests/test_a.py", "status": "renamed",
                             "additions": 0, "deletions": 0}
    assert gate.decide(f, APPROVE)["merge"] is False                 # the renamed test
    assert gate.issue_number(f["head_ref"]) == 7 and gate.issue_number("claude/issue-x") is None
    fork = dict(api_pr, head={"ref": "claude/issue-7", "sha": "c" * 40, "repo": None})        # a deleted fork
    assert gate.facts(fork, [], None)["same_repo"] is False


def test_the_command_reads_the_facts_file_and_the_review(tmp_path, monkeypatch, capsys):
    path = tmp_path / "facts.json"
    path.write_text(json.dumps(pr()))
    monkeypatch.setenv("REVIEW", json.dumps(APPROVE))
    assert gate.main(["decide", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["merge"] is True
    monkeypatch.setenv("REVIEW", "not json")
    gate.main(["decide", str(path)])
    assert json.loads(capsys.readouterr().out)["merge"] is False
    gate.main(["decide", str(tmp_path / "missing.json")])
    assert json.loads(capsys.readouterr().out)["merge"] is False
    monkeypatch.delenv("REVIEW")
    gate.main(["decide", str(path), "--rules-only"])
    assert json.loads(capsys.readouterr().out) == {"automated": True, "ok": True, "merge": False, "reasons": []}


# ---------------------------------------------------------------- what triage may do to an issue
def test_triage_may_only_use_its_own_labels():
    assert issue_action.label_args("12", ["bug", "claude:ready"], ["needs-info"]) == [
        "gh", "issue", "edit", "12", "--add-label", "bug,claude:ready", "--remove-label", "needs-info"]
    for label in ("claude:working", "hold", "wontfix", "bug,hold", "", " bug"):
        with pytest.raises(ValueError):
            issue_action.label_args("12", [label], [])


def test_triage_can_take_away_only_its_own_question_never_a_hold():
    for label in ("needs-maintainer", "hold", "claude:working", "bug", "out-of-scope", ""):
        with pytest.raises(ValueError):
            issue_action.label_args("12", [], [label])


def test_triage_cannot_hand_an_issue_to_claude_and_to_the_maintainer_at_once():
    with pytest.raises(ValueError):
        issue_action.label_args("12", ["claude:ready", "needs-maintainer"], [])


def test_triage_acts_on_the_issue_it_was_started_for_and_no_other():
    for number in ("", "12 13", "12;rm", "-1", "abc", None):
        with pytest.raises(ValueError):
            issue_action.label_args(number, ["bug"], [])
        with pytest.raises(ValueError):
            issue_action.comment_args(number, "hello")


def test_a_comment_is_plain_text_of_a_sensible_length():
    assert issue_action.comment_args("12", "Thanks. Which emulator? See #4.") == [
        "gh", "issue", "comment", "12", "--body", "Thanks. Which emulator? See #4."]
    for body in ("", "   ", "x" * (issue_action.MAX_COMMENT + 1)):
        with pytest.raises(ValueError):
            issue_action.comment_args("12", body)


@pytest.mark.parametrize("body", [
    "see https://example.com/thing", "go to http://x.y", "ask @someone about it", "token sk-ant-oat01-abcdef",
    "ghs_abcdefghijklmnopqrstuvwxyz0123456789", "github_pat_11ABCDEFG0123456789_abcdefghij", "ghp_" + "a" * 36])
def test_a_comment_carries_no_link_no_mention_and_nothing_shaped_like_a_credential(body):
    assert not issue_action.publishable(body)
    with pytest.raises(ValueError):
        issue_action.comment_args("12", body)


def test_a_comment_never_repeats_a_secret_from_its_own_environment(monkeypatch):
    monkeypatch.setenv("SOME_API_TOKEN", "s3cr3t-value-that-is-long-enough")
    assert not issue_action.publishable("the value is s3cr3t-value-that-is-long-enough ok")
    assert issue_action.publishable("ordinary text with an email-like a.b and a path ~/.local/share/jewelcase")


def test_the_issue_number_comes_from_the_workflow_not_from_the_command(monkeypatch):
    ran = []
    monkeypatch.setenv("ISSUE_NUMBER", "12")
    assert issue_action.main(["label", "--add", "bug"], run=lambda cmd: ran.append(cmd) or 0) == 0
    assert ran == [["gh", "issue", "edit", "12", "--add-label", "bug"]]
    assert issue_action.main(["label", "--add", "wontfix"], run=lambda cmd: ran.append(cmd) or 0) != 0
    assert len(ran) == 1
    monkeypatch.delenv("ISSUE_NUMBER")
    assert issue_action.main(["label", "--add", "bug"], run=lambda cmd: ran.append(cmd) or 0) != 0
    assert len(ran) == 1


def test_text_for_a_pull_request_is_checked_the_same_way(tmp_path):
    good, bad = tmp_path / "good.md", tmp_path / "bad.md"
    good.write_text("Fixes the sort order. `plan.py` compared names without folding case.")
    bad.write_text("here: sk-ant-oat01-abcdefghijklmnop")
    assert issue_action.main(["check", str(good)]) == 0
    assert issue_action.main(["check", str(bad)]) != 0
    assert issue_action.main(["check", str(tmp_path / "missing.md")]) != 0


# ---------------------------------------------------------------- which issue the fixer picks up
def issue(number, *labels, created="2026-11-27T10:00:00Z"):
    return {"number": number, "createdAt": created, "labels": [{"name": n} for n in labels]}


def test_the_oldest_ready_issue_is_picked():
    issues = [issue(9, "bug", "claude:ready", created="2026-11-27T12:00:00Z"),
              issue(4, "bug", "claude:ready", created="2026-11-26T12:00:00Z"),
              issue(2, "bug")]
    assert pick.choose(issues, None) == 4


@pytest.mark.parametrize("blocker", ["claude:working", "needs-maintainer", "needs-info", "duplicate",
                                     "out-of-scope", "hold"])
def test_an_issue_that_is_taken_or_set_aside_is_not_picked(blocker):
    assert pick.choose([issue(4, "claude:ready", blocker)], None) is None
    assert pick.choose([issue(4, "claude:ready", blocker)], 4) is None


def test_a_named_issue_is_picked_only_if_it_is_ready():
    issues = [issue(4, "bug", "claude:ready"), issue(5, "bug")]
    assert pick.choose(issues, 4) == 4
    assert pick.choose(issues, 5) is None
    assert pick.choose(issues, 99) is None


def test_only_claudes_own_fixes_count_as_waiting_not_a_strangers_look_alike_branch():
    prs = [{"headRefName": "claude/issue-4", "isCrossRepository": False},
           {"headRefName": "claude/issue-5", "isCrossRepository": True},          # from a fork
           {"headRefName": "claude/whatever", "isCrossRepository": False},
           {"headRefName": "fix-typo", "isCrossRepository": False}, {}]
    assert pick.count_fixes(prs) == 1


def test_no_new_fix_starts_while_enough_are_waiting_or_enough_were_made_today():
    assert pick.may_start(0, 0) and pick.may_start(pick.MAX_OPEN - 1, pick.MAX_PER_DAY - 1)
    assert not pick.may_start(pick.MAX_OPEN, 0)
    assert not pick.may_start(0, pick.MAX_PER_DAY)


def merged(number, branch, **over):
    base = {"number": number, "headRefName": branch, "isCrossRepository": False, "baseRefName": "main",
            "author": {"login": "app/github-actions", "is_bot": True}}
    return {**base, **over}


def test_an_issue_whose_fix_has_merged_is_done():
    """GitHub does not close the issue when a pull request opened by a workflow merges, so this does."""
    issues = [issue(4, "bug", "claude:working"), issue(5, "bug", "claude:working"), issue(6, "bug")]
    prs = [merged(10, "claude/issue-4"), merged(11, "claude/issue-6"), merged(12, "something-else")]
    assert pick.fixed(issues, prs) == [(4, 10)]         # 5 has no merged fix; nobody was working on 6


def test_only_claudes_own_merged_fix_closes_an_issue_not_a_look_alike():
    issues = [issue(4, "claude:working")]
    for odd in (merged(10, "claude/issue-4", isCrossRepository=True),                       # from a fork
                merged(10, "claude/issue-4", baseRefName="some-branch"),                    # not into main
                merged(10, "claude/issue-4", author={"login": "somebody", "is_bot": False}),
                merged(10, "claude/issue-44"), merged(10, "x/claude/issue-4"), {}):
        assert pick.fixed(issues, [odd]) == []


def test_a_fixed_issue_is_closed_with_a_word_and_no_longer_marked_as_taken(monkeypatch):
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("issue", "list"):
            return json.dumps([issue(4, "bug", "claude:working"), issue(5, "claude:working")])
        if args[:2] == ("pr", "list"):
            return json.dumps([merged(10, "claude/issue-4")])
        return ""

    monkeypatch.setattr(pick, "_gh", gh)
    assert pick.tidy() == [(4, 10)]
    changes = [c for c in calls if c[1] in ("close", "edit")]
    assert changes == [("issue", "close", "4", "--comment", "Fixed by pull request #10, which has been merged."),
                       ("issue", "edit", "4", "--remove-label", "claude:working")]


NOW = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
SHA = "c" * 40


def opened(number, hours_ago, *labels, now=NOW, **over):
    """One of Claude's fixes, open, as `gh pr list` reports it."""
    created = (now - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {**merged(number, f"claude/issue-{number - 100}"), "headRefOid": SHA, "createdAt": created,
            "labels": [{"name": n} for n in labels], **over}


def test_a_fix_whose_tests_failed_is_stuck():
    for state in ("failure", "error"):
        assert pick.stuck([opened(104, 0.5)], {104: state}, NOW) == [(104, "The tests failed.")]


def test_a_fix_still_open_three_hours_after_it_was_opened_is_stuck_and_one_opened_an_hour_ago_is_not():
    prs = [opened(104, 3.5), opened(105, 1)]
    assert pick.stuck(prs, {104: "pending", 105: "pending"}, NOW) == [
        (104, "It has not merged three hours after it was opened.")]
    assert pick.stuck([opened(105, 1)], {}, NOW) == []          # no tests reported yet


@pytest.mark.parametrize("label", ["needs-maintainer", "hold"])
def test_a_fix_that_already_waits_for_the_maintainer_or_is_held_is_not_stuck(label):
    assert pick.stuck([opened(104, 5, label)], {104: "failure"}, NOW) == []


def test_a_strangers_look_alike_pull_request_is_never_stuck():
    for odd in (opened(104, 5, isCrossRepository=True),                                     # from a fork
                opened(104, 5, baseRefName="some-branch"),                                  # not into main
                opened(104, 5, author={"login": "somebody", "is_bot": False}),
                opened(104, 5, headRefName="fix-typo"), {}):
        assert pick.stuck([odd], {104: "failure"}, NOW) == []


def sweeping(monkeypatch, prs, tests="failure", fail=()):
    """Sweep with a stand-in for gh. Returns what was handed over and what it asked gh to change."""
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] in fail:
            raise subprocess.CalledProcessError(1, ["gh", *args], stderr="not allowed")
        if args[:2] == ("pr", "list"):
            return json.dumps(prs)
        if args[0] == "api":
            assert args[1] == f"repos/someone/jewelcase/commits/{SHA}/status"
            return json.dumps({"statuses": [{"context": "other", "state": "failure"},
                                            {"context": "tests", "state": tests}]})
        return ""

    monkeypatch.setenv("GH_REPO", "someone/jewelcase")
    monkeypatch.setattr(pick, "_gh", gh)
    handed = pick.sweep()
    return handed, [c for c in calls if c[:2] in (("pr", "merge"), ("pr", "edit"), ("pr", "comment"))]


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def test_an_approved_fix_whose_tests_failed_is_handed_to_the_maintainer_with_a_word(monkeypatch):
    handed, changes = sweeping(monkeypatch, [opened(104, 0.5, now=now())])
    assert handed == [(104, "The tests failed.")]
    assert changes == [("pr", "merge", "104", "--disable-auto"),
                       ("pr", "edit", "104", "--add-label", "needs-maintainer"),
                       ("pr", "comment", "104", "--body",
                        "This does not merge by itself. The maintainer decides.\n\n- The tests failed.")]


def test_a_fix_still_open_three_hours_after_it_was_opened_is_handed_over_and_a_young_one_is_left_alone(
        monkeypatch):
    handed, changes = sweeping(monkeypatch, [opened(104, 4, now=now()), opened(105, 1, now=now())],
                               tests="pending")
    assert handed == [(104, "It has not merged three hours after it was opened.")]
    assert [c[2] for c in changes] == ["104", "104", "104"]
    assert changes[-1][-1].endswith("\n\n- It has not merged three hours after it was opened.")


def test_a_fix_that_already_waits_for_the_maintainer_or_is_held_is_not_touched_again(monkeypatch):
    prs = [opened(104, 5, "needs-maintainer", now=now()), opened(105, 5, "hold", now=now())]
    assert sweeping(monkeypatch, prs) == ([], [])


def test_a_strangers_look_alike_pull_request_is_never_swept(monkeypatch):
    prs = [opened(104, 5, isCrossRepository=True, now=now()), opened(105, 5, baseRefName="dev", now=now()),
           opened(106, 5, author={"login": "somebody", "is_bot": False}, now=now())]
    assert sweeping(monkeypatch, prs) == ([], [])


def test_if_the_label_cannot_be_set_no_comment_is_posted(monkeypatch):
    handed, changes = sweeping(monkeypatch, [opened(104, 0.5, now=now())], fail={("pr", "edit")})
    assert handed == []
    assert [c[1] for c in changes] == ["merge", "edit"]


def test_if_auto_merge_cannot_be_taken_back_the_fix_is_still_labelled_and_told(monkeypatch):
    handed, changes = sweeping(monkeypatch, [opened(104, 0.5, now=now())], fail={("pr", "merge")})
    assert handed == [(104, "The tests failed.")]
    assert [c[1] for c in changes] == ["merge", "edit", "comment"]


LATER = "A fix for this starts later: only a few fixes are worked on at a time."


def picking(monkeypatch, tmp_path, wanted="", waiting=0, sweep_fails=False, comments=()):
    """Run the picker with a stand-in for gh. Returns the number it wrote out and every call to gh."""
    calls = []
    own = [{"headRefName": f"claude/issue-{n}", "isCrossRepository": False} for n in range(1, waiting + 1)]

    def gh(*args):
        calls.append(args)
        if args[:2] == ("issue", "list") and pick.TAKEN in args:      # tidying up finds nothing to close
            return "[]"
        if args[:2] == ("pr", "list") and "createdAt" in args[-1]:        # the sweep's own list
            if sweep_fails:
                raise subprocess.CalledProcessError(1, ["gh", *args], stderr="not allowed")
            return "[]"
        if args[:2] == ("pr", "list"):
            return json.dumps(own)
        if args[:2] == ("issue", "list"):
            return json.dumps([issue(4, "bug", "claude:ready"), issue(5, "bug")])
        if args[:2] == ("issue", "view"):
            ready = issue(int(args[2]), "bug", "claude:ready") if args[2] == "4" else issue(int(args[2]), "bug")
            return json.dumps({**ready, "comments": [{"body": b} for b in comments]})
        return ""

    out = tmp_path / "out"
    out.unlink(missing_ok=True)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("WANTED", wanted)
    monkeypatch.setenv("GH_REPO", "someone/jewelcase")
    monkeypatch.setattr(pick, "_gh", gh)
    monkeypatch.setattr(pick.sys, "argv", ["pick_issue.py"])
    assert pick.main() == 0
    return out.read_text(), calls


def test_sweeping_must_not_stop_the_next_fix(monkeypatch, tmp_path):
    out, calls = picking(monkeypatch, tmp_path, sweep_fails=True)
    assert any(c[:2] == ("pr", "list") and "createdAt" in c[-1] for c in calls)      # it did try
    assert out == "number=4\n"
    assert ("issue", "edit", "4", "--add-label", "claude:working") in calls


def test_when_the_limit_stops_a_fix_that_triage_asked_for_that_issue_is_told_once_and_a_run_on_the_clock_says_nothing(
        monkeypatch, tmp_path):
    out, calls = picking(monkeypatch, tmp_path, wanted="4", waiting=pick.MAX_OPEN)
    assert out == "number=\n"
    assert [c for c in calls if c[:2] == ("issue", "comment")] == [("issue", "comment", "4", "--body", LATER)]
    out, calls = picking(monkeypatch, tmp_path, wanted="4", waiting=pick.MAX_OPEN, comments=["Thanks.", LATER])
    assert [c for c in calls if c[:2] == ("issue", "comment")] == []        # it was told already
    for wanted in ("", "5"):                                                # on the clock; not ready
        out, calls = picking(monkeypatch, tmp_path, wanted=wanted, waiting=pick.MAX_OPEN)
        assert out == "number=\n"
        assert [c for c in calls if c[1] in ("comment", "edit")] == []


# ---------------------------------------------------------------- when a release is made
PYPROJECT = '[project]\nname = "jewelcase"\nversion = "0.2.0"\n\n[tool.other]\nversion = "9"\n'
INIT = '"""Jewelcase."""\n__version__ = "0.2.0"\n'
HEAD = "b" * 40


def release(**over):
    base = {"version": "0.2.0", "init": "0.2.0", "released": ["v0.1.0"], "tag_sha": None, "head_sha": HEAD,
            "ref": "refs/heads/main", "before": None}
    return rel.plan(**{**base, **over})


def test_a_version_on_main_that_was_never_released_is_released():
    assert release()["do"] == "release"
    assert release(released=[])["do"] == "release"                  # the very first one
    assert release(released=["v0.1.0", "nightly", "v0.1.10"], version="0.1.11", init="0.1.11")["do"] == "release"


def test_a_version_that_is_released_already_is_left_alone():
    """Most changes to pyproject.toml, and every fix that merges by itself, leave the version as it is."""
    assert release(released=["v0.1.0", "v0.2.0"])["do"] == "nothing"


def test_a_change_to_pyproject_that_leaves_the_version_alone_releases_nothing():
    """Also before the first release: adding a dependency must not publish whatever version stands there."""
    assert release(before="0.2.0", released=[])["do"] == "nothing"
    assert release(before="0.1.0", released=[])["do"] == "release"      # the push raised it
    assert release(before="", released=[])["do"] == "release"           # the file stated none before
    assert release(before=None, released=[])["do"] == "release"         # the maintainer started it by hand


def test_a_push_that_lowered_the_version_is_refused():
    assert release(before="0.3.0", released=[])["do"] == "refuse"
    assert release(before="0.10.0", version="0.9.0", init="0.9.0", released=[])["do"] == "refuse"


def test_no_release_while_the_two_places_that_state_the_version_disagree():
    decision = release(init="0.1.0")
    assert decision["do"] == "refuse" and "0.1.0" in decision["why"] and "0.2.0" in decision["why"]


@pytest.mark.parametrize("version", ["", "1.2", "1.2.3rc1", "v1.2.3", "01.2.3", "1.2.3 && echo", "1.2.3\n", None])
def test_a_version_that_is_not_three_plain_numbers_is_never_released(version):
    assert release(version=version, init=version)["do"] == "refuse"


def test_a_version_lower_than_one_already_released_is_refused():
    assert release(released=["v0.3.0"])["do"] == "refuse"
    assert release(released=["v0.10.0"], version="0.9.0", init="0.9.0")["do"] == "refuse"   # 10 is more than 9


def test_a_release_is_made_from_main_only():
    assert release(ref="refs/heads/some-branch")["do"] == "refuse"
    assert release(ref="refs/tags/v0.2.0")["do"] == "refuse"


def test_a_tag_that_marks_another_commit_stops_the_release():
    assert release(tag_sha="c" * 40)["do"] == "refuse"
    assert release(tag_sha=HEAD)["do"] == "release"                 # a second try after a failed one


def test_raising_the_version_changes_the_two_places_and_nothing_else():
    pyproject, init = rel.bumped(PYPROJECT, INIT, "0.3.0")
    assert rel.project_version(pyproject) == "0.3.0" and rel.init_version(init) == "0.3.0"
    assert pyproject == PYPROJECT.replace('version = "0.2.0"', 'version = "0.3.0"')
    assert init == INIT.replace("0.2.0", "0.3.0")


@pytest.mark.parametrize("new", ["0.2.0", "0.1.9", "1.0", "next", "0.3.0 && echo", "", "v0.3.0"])
def test_the_version_only_goes_up_and_only_to_three_plain_numbers(new):
    with pytest.raises(ValueError):
        rel.bumped(PYPROJECT, INIT, new)


def test_the_projects_own_files_state_one_version():
    version = rel.project_version((ROOT / "pyproject.toml").read_text())
    assert rel.VERSION.fullmatch(version)
    assert rel.init_version((ROOT / "src" / "jewelcase" / "__init__.py").read_text()) == version


def not_found():
    return subprocess.CalledProcessError(1, "gh", stderr="gh: Not Found (HTTP 404)")


def test_a_tag_is_read_whether_it_marks_the_commit_directly_or_through_a_tag_with_a_message(monkeypatch):
    answers = {"repos/o/r/git/ref/tags/v1.0.0": {"object": {"type": "commit", "sha": "c" * 40}},
               "repos/o/r/git/ref/tags/v2.0.0": {"object": {"type": "tag", "sha": "d" * 40}},
               f"repos/o/r/git/tags/{'d' * 40}": {"object": {"type": "commit", "sha": "e" * 40}}}

    def gh(*args):
        if args[1] in answers:
            return json.dumps(answers[args[1]])
        raise not_found()

    monkeypatch.setattr(rel, "_gh", gh)
    assert rel._tag_commit("o/r", "v1.0.0") == "c" * 40
    assert rel._tag_commit("o/r", "v2.0.0") == "e" * 40
    assert rel._tag_commit("o/r", "v3.0.0") is None


def test_a_tag_that_cannot_be_read_is_not_taken_for_a_tag_that_is_not_there(monkeypatch):
    def gh(*args):
        raise subprocess.CalledProcessError(1, "gh", stderr="gh: Bad Gateway (HTTP 502)")

    monkeypatch.setattr(rel, "_gh", gh)
    with pytest.raises(subprocess.CalledProcessError):
        rel._tag_commit("o/r", "v1.0.0")


def planned(tmp_path, monkeypatch, publish, released=(), before=None):
    """Run the plan command in a made-up checkout. Returns what it told the workflow.

    `before` is the version on main before the push that started the run; None for a run started by hand.
    """
    (tmp_path / "src" / "jewelcase").mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "src" / "jewelcase" / "__init__.py").write_text(INIT)
    out = tmp_path / "out.txt"
    monkeypatch.chdir(tmp_path)
    for name, value in {"GITHUB_OUTPUT": str(out), "GITHUB_SHA": HEAD, "GITHUB_REF": "refs/heads/main",
                        "GH_REPO": "someone/jewelcase", "PUBLISH": publish}.items():
        monkeypatch.setenv(name, value)

    monkeypatch.setenv("BEFORE", "a" * 40 if before is not None else "")

    def gh(*args):
        if args[:2] == ("release", "list"):
            return json.dumps([{"tagName": tag, "isDraft": False} for tag in released])
        if args[0] == "api" and f"contents/pyproject.toml?ref={'a' * 40}" in args[1]:
            return PYPROJECT.replace("0.2.0", before)
        raise not_found()                                                       # no such tag

    monkeypatch.setattr(rel, "_gh", gh)
    code = rel.main(["plan"])
    return code, dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_the_plan_command_tells_the_workflow_what_to_do(tmp_path, monkeypatch):
    assert planned(tmp_path, monkeypatch, "true") == (0, {"do": "release", "version": "0.2.0"})


def test_a_push_releases_only_if_it_raised_the_version(tmp_path, monkeypatch):
    assert planned(tmp_path, monkeypatch, "true", before="0.1.0") == (0, {"do": "release", "version": "0.2.0"})


def test_a_push_that_left_the_version_alone_releases_nothing(tmp_path, monkeypatch):
    assert planned(tmp_path, monkeypatch, "true", before="0.2.0") == (0, {"do": "nothing", "version": "0.2.0"})


def test_a_trial_builds_and_publishes_nothing_whatever_the_plan(tmp_path, monkeypatch):
    assert planned(tmp_path, monkeypatch, "false") == (0, {"do": "trial", "version": "0.2.0"})


def test_a_refused_release_fails_the_run_so_that_it_is_seen(tmp_path, monkeypatch):
    code, told = planned(tmp_path, monkeypatch, "true", released=["v0.5.0"])
    assert code == 1 and told["do"] == "refuse"


# ---------------------------------------------------------------- the workflow files
def workflow(name):
    doc = yaml.safe_load((WORKFLOWS / name).read_text())
    doc["on"] = doc.pop(True, doc.get("on"))            # YAML reads the key `on` as the boolean true
    return doc


def all_jobs():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = workflow(path.name)
        for name, job in doc["jobs"].items():
            yield path.name, name, job, doc


def steps(job):
    return job.get("steps", [])


def claude_steps(job):
    return [s for s in steps(job) if "claude-code-action" in s.get("uses", "")]


def allowed_tools(step):
    return re.search(r'--allowedTools "([^"]*)"', step["with"]["claude_args"]).group(1).split(",")


def disallowed_tools(step):
    return re.search(r'--disallowedTools "([^"]*)"', step["with"]["claude_args"]).group(1).split(",")


def test_every_workflow_starts_with_no_permissions_and_grants_them_per_job():
    for file, name, job, doc in all_jobs():
        assert doc.get("permissions") == {}, f"{file} must start from `permissions: {{}}`"
        assert "permissions" in job, f"{file}: job {name} states no permissions"
        assert "env" not in doc, f"{file}: values are handed to jobs, not to the whole workflow"


def test_every_action_is_pinned_to_an_exact_commit():
    for file, name, job, _ in all_jobs():
        for step in steps(job):
            if "uses" in step:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), f"{file}: {step['uses']}"


def test_text_other_people_wrote_is_never_pasted_into_a_step():
    """Titles, bodies, comments, branch names and Claude's own answers reach a step only through its
    environment, through a file, or through gh: never as part of a script, a prompt or an argument."""
    risky = re.compile(r"\$\{\{[^}]*(\.title|\.body|\.message|head_ref|head\.ref|head\.label|head_branch"
                       r"|\.name\b|\.email|structured_output|outputs\.review)[^}]*\}\}")
    for file, name, job, _ in all_jobs():
        for step in steps(job):
            texts = [step.get("run", "")] + [str(v) for v in (step.get("with") or {}).values()]
            for text in texts:
                assert not risky.search(text), f"{file}: job {name} pastes outside text into a step"


def test_claudes_token_is_only_handed_to_jobs_in_the_environment_tied_to_main():
    """A workflow pushed on another branch must not be able to read the token; the environment refuses it."""
    for file, name, job, _ in all_jobs():
        uses_token = "CLAUDE_CODE_OAUTH_TOKEN" in yaml.safe_dump(job)
        assert (job.get("environment") == "claude") == uses_token, f"{file}: job {name}"
        assert bool(claude_steps(job)) == uses_token, f"{file}: job {name}"


def test_every_job_with_claudes_token_starts_from_an_event_that_runs_on_main():
    """Review events run the workflow file as the pull request has it; those must never get the token."""
    on_main = {"issues", "issue_comment", "pull_request_target", "workflow_dispatch", "schedule"}
    for file, name, job, doc in all_jobs():
        if job.get("environment") == "claude":
            assert set(doc["on"]) <= on_main, f"{file} listens to {sorted(set(doc['on']) - on_main)}"


def test_a_job_where_claude_reads_strangers_text_can_write_nothing_but_issue_labels_and_comments_unless_only_the_owner_starts_it():
    """Triage, the fix writer and the reviewer all read text anyone can write. The maintainer's @claude
    writes more, and the issue it reads may be a stranger's too, but only the owner starts it (the
    claude.yml tests further down)."""
    for file, name in (("triage.yml", "triage"), ("fix.yml", "write"), ("gate.yml", "review")):
        job = workflow(file)["jobs"][name]
        writes = {k for k, v in job["permissions"].items() if v == "write"}
        assert writes <= ({"issues"} if name == "triage" else set()), f"{file}:{name} may write {writes}"
        step, = claude_steps(job)
        assert step["with"]["github_token"] == "${{ secrets.GITHUB_TOKEN }}"
        assert "--permission-mode" in step["with"]["claude_args"]
        assert "Read(//proc/**)" in step["with"]["claude_args"]
        # this is what keeps tokens away from the programs Claude starts
        assert step["with"].get("allowed_non_write_users") == "*", f"{file}:{name}"
        for s in steps(job):
            if "actions/checkout" in s.get("uses", ""):
                assert (s.get("with") or {}).get("persist-credentials") is False, f"{file}:{name}"


def test_triage_can_only_look_and_use_its_one_script():
    step, = claude_steps(workflow("triage.yml")["jobs"]["triage"])
    assert all(t in ("Read", "Grep", "Glob") or t.startswith(("Bash(gh issue view:", "Bash(gh issue list:",
                                                              "Bash(python3 .github/scripts/issue_action.py "))
               for t in allowed_tools(step)), allowed_tools(step)
    assert step["with"]["allowed_non_write_users"] == "*"


def test_the_fix_writer_cannot_push_or_post_and_the_job_that_does_runs_no_claude():
    jobs = workflow("fix.yml")["jobs"]
    step, = claude_steps(jobs["write"])
    tools = allowed_tools(step)
    assert not any(t.startswith(("Bash(git push", "Bash(gh pr", "Bash(gh issue comment", "Bash(gh issue edit",
                                 "Bash(gh api", "Bash(gh workflow", "Bash(curl", "Bash(bash", "Bash(python"))
                   for t in tools), tools
    assert step["with"]["allowed_non_write_users"] == "*"           # this is what switches the sandbox on
    assert jobs["open"]["permissions"]["contents"] == "write" and not claude_steps(jobs["open"])
    assert jobs["open"]["needs"] == ["pick", "write"]


def git_env(tmp_path):
    """Git with a made-up identity and none of this machine's configuration, as on GitHub's runner."""
    empty = tmp_path / "gitconfig"
    empty.touch()
    who = {f"GIT_{role}_{part}": value for role in ("AUTHOR", "COMMITTER")
           for part, value in (("NAME", "A Writer"), ("EMAIL", "writer@example.invalid"))}
    return {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_GLOBAL": str(empty),
            "GIT_CONFIG_SYSTEM": str(empty), **who}


def git(env, *args):
    return subprocess.run(["git", *args], env=env, check=True, capture_output=True, text=True).stdout.strip()


def checked_out(tmp_path):
    """The work tree as the fix writer's checkout leaves it: a clone of main. Returns it, git's env and the commit."""
    env = git_env(tmp_path)
    upstream = tmp_path / "upstream"
    git(env, "init", "-q", "-b", "main", str(upstream))
    (upstream / "README.md").write_text("base\n")
    git(env, "-C", str(upstream), "add", "README.md")
    git(env, "-C", str(upstream), "commit", "-q", "-m", "base")
    work = tmp_path / "work"
    git(env, "clone", "-q", str(upstream), str(work))
    return work, env, git(env, "-C", str(work), "rev-parse", "HEAD")


def commit(env, work, name):
    (work / name).write_text(f"{name}\n")
    git(env, "-C", str(work), "add", name)
    git(env, "-C", str(work), "commit", "-q", "-m", f"Add {name}")
    return git(env, "-C", str(work), "rev-parse", "HEAD")


GITHUB_BASH = "bash --noprofile --norc -eo pipefail {0}"        # what GitHub starts for `shell: bash`


def run_like_github(file, job_name, step, env, cwd):
    """Run a step's script the way GitHub does: written to a file in RUNNER_TEMP and started with the shell
    the step, its job or its workflow declares, the file in place of {0}."""
    doc = workflow(file)
    job = doc["jobs"][job_name]
    shell = (step.get("shell") or job.get("defaults", {}).get("run", {}).get("shell")
             or doc.get("defaults", {}).get("run", {}).get("shell"))
    shell = GITHUB_BASH if shell == "bash" else shell
    script = Path(env["RUNNER_TEMP"]) / "step.sh"
    script.write_text(step["run"])
    command = [word.replace("{0}", str(script)) for word in shlex.split(shell)]
    return subprocess.run(command, env=env, cwd=cwd, capture_output=True, text=True)


def run_pack(work, env, base):
    """Run the step that packs the fix writer's work, as the job does. Returns how it ended and the folder
    it fills."""
    step = next(s for s in steps(workflow("fix.yml")["jobs"]["write"]) if s.get("name") == "Pack what Claude made")
    runner = work.parent / "runner"
    runner.mkdir(exist_ok=True)               # a test may have put something there first
    env = {**env, "RUNNER_TEMP": str(runner), "GITHUB_WORKSPACE": str(work), "GITHUB_SHA": base}
    return run_like_github("fix.yml", "write", step, env, work), runner / "out"


def pack(work, env, base):
    """Run the packing step, which must succeed. Returns the folder it fills."""
    done, out = run_pack(work, env, base)
    assert done.returncode == 0, done.stderr
    return out


def bundle_verifies(tmp_path, bundle):
    """Whether a clone of main accepts the bundle as one it can fetch from."""
    env = git_env(tmp_path)
    check = tmp_path / "check"
    if not check.exists():
        git(env, "clone", "-q", str(tmp_path / "upstream"), str(check))
    return subprocess.run(["git", "-C", str(check), "bundle", "verify", "-q", str(bundle)], env=env,
                          capture_output=True).returncode == 0


def test_packing_the_fix_runs_nothing_the_session_left_in_the_repository(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    for name, path in (("hook", work / ".git" / "hooks" / "reference-transaction"), ("monitor", tmp_path / "monitor")):
        path.write_text(f'#!/bin/sh\ntouch "{tmp_path}/{name}-ran"\n')
        path.chmod(0o755)
    git(env, "-C", str(work), "config", "core.fsmonitor", str(tmp_path / "monitor"))
    assert (pack(work, env, base) / "fix.bundle").exists()
    assert not (tmp_path / "hook-ran").exists() and not (tmp_path / "monitor-ran").exists()
    # both are live: git run inside the work tree starts them
    git(env, "-C", str(work), "status")
    git(env, "-C", str(work), "branch", "probe")
    assert (tmp_path / "hook-ran").exists() and (tmp_path / "monitor-ran").exists()


def test_the_packed_fix_holds_exactly_the_commits_made_on_top_of_the_commit_that_was_checked_out(tmp_path):
    work, env, base = checked_out(tmp_path)
    first = commit(env, work, "a.py")
    tip = commit(env, work, "b.py")
    git(env, "-C", str(work), "update-ref", "refs/remotes/origin/main", tip)     # whatever the work tree's refs say
    bundle = pack(work, env, base) / "fix.bundle"
    check = tmp_path / "check"
    git(env, "clone", "-q", str(tmp_path / "upstream"), str(check))
    git(env, "-C", str(check), "bundle", "verify", "-q", str(bundle))
    assert git(env, "-C", str(check), "bundle", "list-heads", str(bundle)) == f"{tip} refs/heads/fix"
    git(env, "-C", str(check), "fetch", "-q", str(bundle), "fix")
    assert git(env, "-C", str(check), "rev-list", f"{base}..FETCH_HEAD").split() == [tip, first]


def test_nothing_is_packed_when_claude_committed_nothing(tmp_path):
    work, env, base = checked_out(tmp_path)
    assert not (pack(work, env, base) / "fix.bundle").exists()


def test_nothing_is_packed_when_the_work_does_not_descend_from_the_commit_that_was_checked_out(tmp_path):
    work, env, base = checked_out(tmp_path)
    git(env, "-C", str(work), "checkout", "-q", "--orphan", "elsewhere")
    commit(env, work, "fix.py")
    assert not (pack(work, env, base) / "fix.bundle").exists()


def test_nothing_is_packed_and_the_step_still_succeeds_when_the_work_cannot_be_read(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    git(env, "-C", str(work), "symbolic-ref", "HEAD", "refs/heads/nowhere")
    assert not (pack(work, env, base) / "fix.bundle").exists()


def test_the_texts_for_the_pull_request_are_copied_and_a_link_in_their_place_is_not_followed(tmp_path):
    work, env, base = checked_out(tmp_path)
    (work / ".fix").mkdir()
    (work / ".fix" / "title.txt").write_text("Fix the thing\n")
    (work / ".fix" / "body.md").write_text("What was wrong.\n")
    (tmp_path / "private").write_text("not for the pull request\n")
    (work / ".fix" / "note.md").symlink_to(tmp_path / "private")
    out = pack(work, env, base)
    assert (out / "title.txt").read_text() == "Fix the thing\n"
    assert (out / "body.md").read_text() == "What was wrong.\n"
    assert not (out / "note.md").exists()


def planted_hook(tmp_path, hooks):
    """A hook folder whose reference-transaction hook leaves a marker when git runs it. Returns the marker."""
    hooks.mkdir(parents=True)
    marker = tmp_path / "hook-ran"
    (hooks / "reference-transaction").write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    (hooks / "reference-transaction").chmod(0o755)
    return marker


def hook_runs_with(env, tmp_path, marker):
    """Whether git started with this environment, in a scratch repository, runs the planted hook."""
    scratch = tmp_path / "scratch"
    git(env, "init", "-q", str(scratch))
    git(env, "-C", str(scratch), "commit", "-q", "--allow-empty", "-m", "probe")
    return marker.exists()


@pytest.mark.parametrize("where", ["global", "home", "count"])
def test_packing_the_fix_reads_no_git_settings_but_the_steps_own(tmp_path, where):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    hooks = tmp_path / "planted"
    marker = planted_hook(tmp_path, hooks)
    setting = f"[core]\n\thooksPath = {hooks}\n"
    if where == "global":
        (tmp_path / "planted.gitconfig").write_text(setting)
        env = {**env, "GIT_CONFIG_GLOBAL": str(tmp_path / "planted.gitconfig")}
    elif where == "home":
        (tmp_path / ".gitconfig").write_text(setting)                       # HOME is tmp_path
        env = {name: value for name, value in env.items() if name != "GIT_CONFIG_GLOBAL"}
    else:
        env = {**env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(hooks)}
    assert (pack(work, env, base) / "fix.bundle").exists()
    assert not marker.exists()
    assert hook_runs_with(env, tmp_path, marker)                            # the setting is live


def test_a_template_named_for_git_is_not_copied_into_the_new_repository(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    template = tmp_path / "template"
    marker = planted_hook(tmp_path, template / "hooks")
    env = {**env, "GIT_TEMPLATE_DIR": str(template)}
    assert (pack(work, env, base) / "fix.bundle").exists()
    assert not marker.exists()
    assert hook_runs_with(env, tmp_path, marker)                            # the template is live


def test_the_new_repository_starts_with_nothing_copied_into_it(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    out = pack(work, env, base)
    clean, = out.parent.glob("clean.*")
    assert [path for path in clean.glob("hooks/**/*") if path.is_file()] == []


def test_only_what_the_step_made_is_handed_on(tmp_path):
    work, env, base = checked_out(tmp_path)
    left = tmp_path / "runner" / "out"
    left.mkdir(parents=True)
    (left / "fix.bundle").write_text("not this run's\n")
    (left / "stray.txt").write_text("not this run's\n")
    assert list(pack(work, env, base).iterdir()) == []


def test_a_link_in_place_of_the_folder_is_replaced_by_a_real_folder_and_what_it_pointed_to_is_left_alone(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept.txt").write_text("kept\n")
    (tmp_path / "runner").mkdir()
    (tmp_path / "runner" / "out").symlink_to(elsewhere)
    out = pack(work, env, base)
    assert out.is_dir() and not out.is_symlink()
    assert (out / "fix.bundle").exists()
    assert list(elsewhere.iterdir()) == [elsewhere / "kept.txt"]
    assert (elsewhere / "kept.txt").read_text() == "kept\n"


@pytest.mark.parametrize("name", ["env", "git", "rm", "mkdir", "mktemp", "head", "ls"])
def test_a_shell_function_left_in_the_environment_does_not_run_when_the_fix_is_packed(tmp_path, name):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    (work / ".fix").mkdir()
    (work / ".fix" / "title.txt").write_text("Fix the thing\n")              # so that head is called
    marker = tmp_path / "function-ran"
    planted = {**env, f"BASH_FUNC_{name}%%": f'() {{ touch "{marker}"; command {name} "$@"; }}'}
    out = pack(work, planted, base)
    assert bundle_verifies(tmp_path, out / "fix.bundle")
    assert not marker.exists()
    # the function is live: a shell started the way GitHub starts `shell: bash` runs it
    subprocess.run(["bash", "--noprofile", "--norc", "-c", f"{name} --version"], env=planted, capture_output=True)
    assert marker.exists()


def test_the_fix_writers_steps_start_with_a_shell_that_takes_nothing_from_the_environment():
    job = workflow("fix.yml")["jobs"]["write"]
    words = shlex.split(job["defaults"]["run"]["shell"])
    flags = "".join(word[1:] for word in words if re.fullmatch(r"-[a-z]+", word))
    assert words[0] == "bash" and words[-1] == "{0}"
    assert "p" in flags and "e" in flags
    assert "pipefail" in words and words[words.index("pipefail") - 1].endswith("o")
    assert not [s.get("name") for s in steps(job) if "shell" in s]


def test_nothing_is_handed_on_when_packing_fails(tmp_path):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    left = tmp_path / "runner" / "out"
    left.mkdir(parents=True)
    (left / "fix.bundle").write_text("not this run's\n")
    (left / "stray.txt").write_text("not this run's\n")
    left.chmod(0o555)                                                       # cannot be emptied
    try:
        done, _ = run_pack(work, env, base)
    finally:
        left.chmod(0o755)                                                   # or pytest cannot remove it
    assert done.returncode != 0
    job_steps = steps(workflow("fix.yml")["jobs"]["write"])
    packing, = [s for s in job_steps if s.get("name") == "Pack what Claude made"]
    upload, = [s for s in job_steps if "actions/upload-artifact" in s.get("uses", "")]
    assert packing.get("id") == "pack"
    condition = upload.get("if", "")
    assert "||" not in condition
    assert "steps.pack.outcome == 'success'" in [part.strip() for part in condition.split("&&")]


def planted_git_variable(tmp_path, name):
    """A value for `name` that makes git leave a marker when it fetches into a repository: a hook folder
    for its settings, or a folder of its programs where upload-pack leaves the marker and then does its
    work. Returns the value and the marker."""
    if name == "GIT_CONFIG_PARAMETERS":
        hooks = tmp_path / "planted"
        return f"'core.hookspath'='{hooks}'", planted_hook(tmp_path, hooks)
    marker = tmp_path / "upload-pack-ran"
    real = git(git_env(tmp_path), "--exec-path")
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "git-upload-pack").write_text(f'#!/bin/sh\ntouch "{marker}"\nexec "{real}/git-upload-pack" "$@"\n')
    (programs / "git-upload-pack").chmod(0o755)
    return str(programs), marker


@pytest.mark.parametrize("name", ["GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH"])
def test_git_gets_no_variable_from_the_environment_the_step_was_started_with(tmp_path, name):
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    value, marker = planted_git_variable(tmp_path, name)
    planted = {**env, name: value}
    out = pack(work, planted, base)
    assert bundle_verifies(tmp_path, out / "fix.bundle")
    assert not marker.exists()
    # the variable is live: git started with it, fetching into a scratch repository, leaves the marker
    scratch = tmp_path / "scratch.git"
    git(env, "init", "-q", "--bare", str(scratch))
    git(planted, "-C", str(scratch), "fetch", "-q", str(work), "HEAD:refs/heads/probe")
    assert marker.exists()


OPENED = "A fix is in pull request #12. It merges by itself once the tests and the review pass."


def open_fix(tmp_path, fail=""):
    """Run the step that pushes the packed fix and opens the pull request, as the job does: against a bare
    repository as origin and a clone of it as the checkout, with a stand-in for gh that answers pull
    request 12 and fails every call that starts with `fail`. Returns the step's exit status, every call
    it made to gh in order, and the bare repository."""
    work, env, base = checked_out(tmp_path)
    commit(env, work, "fix.py")
    out = pack(work, env, base)
    origin = tmp_path / "origin.git"
    git(env, "clone", "-q", "--bare", str(tmp_path / "upstream"), str(origin))
    checkout = tmp_path / "checkout"
    git(env, "clone", "-q", str(origin), str(checkout))
    shutil.copytree(SCRIPTS, checkout / ".github" / "scripts")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "gh").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GH_LOG"\n'
                             'if [ -n "$GH_FAIL" ]; then case "$*" in "$GH_FAIL"*) exit 1 ;; esac; fi\n'
                             'case "$1 $2" in "pr create") echo "https://github.com/someone/jewelcase/pull/12" ;; esac\n')
    (bin_ / "gh").chmod(0o755)
    log = tmp_path / "gh.log"
    env = {**env, "PATH": f"{bin_}{os.pathsep}{env['PATH']}", "GH_LOG": str(log), "GH_FAIL": fail,
           "RUNNER_TEMP": str(out.parent), "GH_TOKEN": "not-a-token", "GH_REPO": "someone/jewelcase", "NUMBER": "7"}
    step = next(s for s in steps(workflow("fix.yml")["jobs"]["open"])
                if s.get("name") == "Open the pull request, or hand the issue to the maintainer")
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, cwd=checkout,
                          capture_output=True, text=True)
    return done.returncode, log.read_text().splitlines() if log.exists() else [], origin


def comments(calls):
    return [c for c in calls if c.startswith("issue comment ")]


def test_when_the_pull_request_cannot_be_opened_the_issue_is_handed_to_the_maintainer_with_a_comment_that_names_the_branch_and_the_run_fails_so_that_it_is_seen(tmp_path):
    status, calls, origin = open_fix(tmp_path, fail="pr create")
    assert status != 0
    assert "issue edit 7 --remove-label claude:ready --remove-label claude:working --add-label needs-maintainer" in calls
    assert comments(calls) == ["issue comment 7 --body Claude wrote a fix, but the pull request could not be opened. "
                               "It is on the branch claude/issue-7 and waits for the maintainer."]
    assert not [c for c in calls if c.startswith("workflow run")]
    assert git(git_env(tmp_path), "ls-remote", "--heads", str(origin), "claude/issue-7")     # the branch stays


@pytest.mark.parametrize("workflow_file", ["tests.yml", "gate.yml"])
def test_when_the_tests_or_the_review_cannot_be_started_the_issue_and_the_pull_request_are_both_marked_for_the_maintainer_and_the_issue_stays_marked_as_taken(
        tmp_path, workflow_file):
    status, calls, _ = open_fix(tmp_path, fail=f"workflow run {workflow_file}")
    assert status != 0
    assert "issue edit 7 --remove-label claude:ready --add-label needs-maintainer" in calls
    assert "pr edit 12 --add-label needs-maintainer" in calls
    assert not [c for c in calls if "claude:working" in c]
    assert comments(calls) == ["issue comment 7 --body A fix is in pull request #12, but its tests or its review "
                               "could not be started. It waits for the maintainer."]


@pytest.mark.parametrize("last", ["issue edit", "issue comment"])
def test_when_only_one_of_the_last_two_calls_fails_nothing_is_handed_to_the_maintainer(tmp_path, last):
    status, calls, _ = open_fix(tmp_path, fail=last)
    assert status == 0
    assert not [c for c in calls if "needs-maintainer" in c]
    assert "issue edit 7 --remove-label claude:ready" in calls
    assert comments(calls) == [f"issue comment 7 --body {OPENED}"]


def test_when_everything_works_the_issue_loses_ready_stays_marked_as_taken_and_is_told_the_pull_request(tmp_path):
    status, calls, origin = open_fix(tmp_path)
    assert status == 0
    assert [c for c in calls if not c.startswith("pr create ")] == [
        "workflow run tests.yml --ref claude/issue-7",
        "workflow run gate.yml --ref main -f pr=12",
        "issue edit 7 --remove-label claude:ready",
        f"issue comment 7 --body {OPENED}",
    ]
    assert git(git_env(tmp_path), "ls-remote", "--heads", str(origin), "claude/issue-7")


GIVE_UP = "Give up sudo, docker and write access to system folders, and check the isolation"


def give_up_rights(tmp_path, sudo_works=False, docker_answers=False, bwrap_sees="/proc/1", writable=None,
                   find_denied=False):
    """Run the step that gives up sudo, docker and write access to system folders and checks the
    isolation, with stand-ins for sudo, docker, bwrap and find and nothing else on the PATH, so that
    nothing on this machine is changed. The stand-ins answer as the machine would once the step has done
    its part: whether sudo still works, whether docker still answers, what a process started with bwrap
    sees in /proc (None: bwrap fails), and the first path find reports as writable (None: none). With
    find_denied, find meets a folder it cannot read: it complains on stderr, prints nothing and fails.
    Returns the step's exit status, what it printed, and every call it made to them in order."""
    step = next((s for s in steps(workflow("fix.yml")["jobs"]["write"]) if s.get("name") == GIVE_UP), None)
    assert step, f"the job has no step {GIVE_UP!r}"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    stand_ins = {
        "sudo": 'if [ "$*" = "-n true" ]; then [ "$SUDO_WORKS" = yes ]; exit; fi',
        "docker": '[ "$DOCKER_ANSWERS" = yes ]',
        "bwrap": '[ -n "$BWRAP_SEES" ] || exit 1\necho "$BWRAP_SEES"',
        "find": 'if [ "$FIND_DENIED" = yes ]; then echo "find: /etc/x: Permission denied" >&2; exit 1; fi\n'
                '[ -z "$FIND_SAYS" ] || echo "$FIND_SAYS"',
    }
    for name, body in stand_ins.items():
        (bin_ / name).write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "$CALLS"\n{body}\n')
        (bin_ / name).chmod(0o755)
    calls = tmp_path / "calls.log"
    env = {"PATH": str(bin_), "CALLS": str(calls), "SUDO_WORKS": "yes" if sudo_works else "no",
           "DOCKER_ANSWERS": "yes" if docker_answers else "no", "BWRAP_SEES": bwrap_sees or "",
           "FIND_SAYS": writable or "", "FIND_DENIED": "yes" if find_denied else "no"}
    bash = shutil.which("bash")               # found here: the step's PATH holds only the stand-ins
    assert bash
    done = subprocess.run([bash, "-eo", "pipefail", "-c", step["run"]], env=env, cwd=tmp_path,
                          capture_output=True, text=True)
    return done.returncode, done.stdout, calls.read_text().splitlines() if calls.exists() else []


def test_the_fix_writer_does_not_start_while_sudo_still_works(tmp_path):
    status, printed, _ = give_up_rights(tmp_path, sudo_works=True)
    assert status != 0
    assert len(printed.splitlines()) == 4, printed          # one line per check, and every check is made


def test_the_fix_writer_does_not_start_while_docker_still_answers(tmp_path):
    status, printed, _ = give_up_rights(tmp_path, docker_answers=True)
    assert status != 0
    assert len(printed.splitlines()) == 4, printed


@pytest.mark.parametrize("seen", ["/proc/1 /proc/2 /proc/731 /proc/4096", None])
def test_the_fix_writer_does_not_start_when_bubblewrap_cannot_give_a_process_its_own_pid_namespace(tmp_path, seen):
    status, printed, _ = give_up_rights(tmp_path, bwrap_sees=seen)
    assert status != 0
    assert len(printed.splitlines()) == 4, printed


def test_the_fix_writer_starts_when_sudo_and_docker_are_gone_and_bubblewrap_works(tmp_path):
    status, printed, calls = give_up_rights(tmp_path)
    assert status == 0, printed
    assert len(printed.splitlines()) == 4, printed
    # docker is made unusable while sudo still works, then sudo goes, and only then is anything checked
    docker_off = next(i for i, c in enumerate(calls) if c.startswith("sudo ") and "docker" in c)
    sudo_off = next(i for i, c in enumerate(calls) if c.startswith("sudo ") and "sudo" in c[len("sudo "):])
    first_check = calls.index("sudo -n true")
    assert docker_off < sudo_off < first_check, calls
    assert "docker info" in calls[first_check:], calls
    bwrap, = [c for c in calls if c.startswith("bwrap ")]
    assert "--unshare-pid" in bwrap, bwrap
    # group and other lose write under /usr while sudo still works; what this user may write is asked
    # only once sudo is gone, over /usr and /etc
    assert calls.index("sudo chmod -R go-w /usr") < sudo_off, calls
    find, = [i for i, c in enumerate(calls) if c.startswith("find ")]
    assert sudo_off < find, calls
    args = calls[find].split()
    assert "/usr" in args and "/etc" in args and "-writable" in args, calls[find]
    assert printed.splitlines()[-1] == "system folders: none writable", printed


def test_the_fix_writer_does_not_start_while_a_system_folder_is_still_writable(tmp_path):
    status, printed, _ = give_up_rights(tmp_path, writable="/usr/local/bin")
    assert status != 0
    assert len(printed.splitlines()) == 4, printed
    assert "system folders: /usr/local/bin is writable" in printed.splitlines(), printed


def test_a_folder_the_check_cannot_read_neither_stops_it_nor_counts_as_writable(tmp_path):
    status, printed, _ = give_up_rights(tmp_path, find_denied=True)
    assert status == 0, printed
    assert len(printed.splitlines()) == 4, printed
    assert printed.splitlines()[-1] == "system folders: none writable", printed


def test_the_check_is_the_last_step_before_claudes_and_nothing_after_it_calls_sudo():
    """The action installs bubblewrap and socat itself, with sudo; once sudo is gone it cannot, so the job
    does it first. The action's own steps are its own; this is about the job's."""
    job = workflow("fix.yml")["jobs"]["write"]
    job_steps = steps(job)
    names = [s.get("name") for s in job_steps]
    claude, = claude_steps(job)
    assert GIVE_UP in names, names
    check = names.index(GIVE_UP)
    assert job_steps[check + 1] is claude
    tools = job_steps[names.index("Tools the tests use")]["run"]
    assert names.index("Tools the tests use") < check
    install, = [line for line in tools.replace("\\\n", " ").splitlines() if "apt-get install" in line]
    assert "bubblewrap" in install.split() and "socat" in install.split(), install
    assert "kernel.apparmor_restrict_unprivileged_userns=0" in tools
    assert "/proc/sys/kernel/apparmor_restrict_unprivileged_userns" in tools
    later = [s for s in job_steps[check + 1:] if "run" in s]
    assert later and not any(re.search(r"\bsudo\b", s["run"]) for s in later), [s.get("name") for s in later]


def test_the_reviewer_can_only_look():
    step, = claude_steps(workflow("gate.yml")["jobs"]["review"])
    assert all(t in ("Read", "Grep", "Glob") or t.startswith(("Bash(gh pr view:", "Bash(gh pr diff:",
                                                              "Bash(gh issue view:"))
               for t in allowed_tools(step)), allowed_tools(step)


def test_the_reviewer_cannot_have_gh_evaluate_an_expression():
    """gh shows what it is asked for; it is not asked to work anything out with a filter or a template."""
    step, = claude_steps(workflow("gate.yml")["jobs"]["review"])
    denied = disallowed_tools(step)
    for rule in ("Bash(gh * --jq*)", "Bash(gh * -q*)", "Bash(gh * --template*)", "Bash(gh * -t*)"):
        assert rule in denied, denied
    assert "Read(//proc/**)" in denied


def test_the_reviewer_runs_on_the_model_the_maintainer_chose_and_triage_and_the_fix_on_the_default():
    models = {(file, name): re.findall(r"--model\s+(\S+)", step["with"]["claude_args"])
              for file, name in (("triage.yml", "triage"), ("fix.yml", "write"), ("gate.yml", "review"))
              for step in claude_steps(workflow(file)["jobs"][name])}
    assert models == {("triage.yml", "triage"): [], ("fix.yml", "write"): [],
                      ("gate.yml", "review"): ["claude-fable-5-2"]}


def test_claude_runs_for_the_workflows_own_bot_where_one_workflow_starts_another_and_for_no_other_bot():
    """Triage starts the fix and the fix starts the review, both as the workflows' own bot, and the action
    refuses a bot it was not told about. Only a job that nobody outside can start may name that bot."""
    ours = "github-actions[bot]"
    named = {(file, name): step["with"].get("allowed_bots", "")
             for file, name, job, _ in all_jobs() for step in claude_steps(job)}
    assert {key for key, bots in named.items() if bots} == {("fix.yml", "write"), ("gate.yml", "review")}
    assert named["fix.yml", "write"] == named["gate.yml", "review"] == ours
    # the fix starts only by hand, from triage or on the clock
    assert set(workflow("fix.yml")["on"]) == {"workflow_dispatch", "schedule"}
    # the review starts only when the gate itself was started that way, never straight from a pull request
    gate = workflow("gate.yml")["jobs"]
    rules = next(s["run"] for s in steps(gate["rules"]) if s.get("id") == "rules")
    assert gate["review"]["if"] == "needs.rules.outputs.next == 'review'"
    assert rules.count("next=review") == 1
    assert re.search(r'elif \[ "\$EVENT" = "workflow_dispatch" \]; then\n(?:(?!\n\s*(?:elif|else|fi)\b).)*next=review',
                     rules, re.S)


def test_the_gate_runs_from_main_and_only_puts_the_pull_requests_files_in_a_side_folder():
    doc = workflow("gate.yml")
    assert set(doc["on"]) == {"pull_request_target", "workflow_dispatch"}
    for name, job in doc["jobs"].items():
        for step in steps(job):
            if "actions/checkout" in step.get("uses", ""):
                with_ = step.get("with") or {}
                assert "ref" not in with_ or with_.get("path") == "pr-head", f"gate.yml:{name}"


def test_the_decision_is_taken_again_from_fresh_facts_after_the_review():
    job = workflow("gate.yml")["jobs"]["merge"]
    assert job["needs"] == ["rules", "review"] and job["if"].startswith("always()")
    text = "\n".join(s.get("run", "") for s in steps(job))
    assert "merge_gate.py facts" in text and "merge_gate.py decide" in text and "--rules-only" not in text
    assert "--match-head-commit" in text


def test_the_job_that_runs_the_tests_holds_no_secrets_and_cannot_write():
    doc = workflow("tests.yml")
    assert doc["jobs"]["tests"]["permissions"] == {"contents": "read"}      # the job that runs the code
    assert set(doc["jobs"]) == {"tests", "report"}
    assert "secrets." not in (WORKFLOWS / "tests.yml").read_text()
    assert "workflow_dispatch" in doc["on"]             # how the tests are started on one of Claude's fixes


def report(tmp_path, result, sha="a" * 40):
    """Run the step that reports the tests' result, with a stand-in for gh. Returns what it asked gh to do."""
    step, = steps(workflow("tests.yml")["jobs"]["report"])
    log = tmp_path / "gh.log"
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GH_LOG"\n')
    gh.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log), "GH_REPO": "someone/jewelcase",
           "SHA": sha, "RESULT": result, "RUN_URL": "https://example.invalid/run/1"}
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return log.read_text() if log.exists() else ""


def test_fixed_issues_are_closed_right_after_the_merge_and_again_whenever_a_fix_is_picked():
    """The gate waits for the pull request it approved to merge and then tidies up. A pull request that
    merges later (its tests were run again) is caught the next time the fix workflow runs."""
    merge = workflow("gate.yml")["jobs"]["merge"]
    script = next(s["run"] for s in steps(merge) if "merge_gate.py decide" in s.get("run", ""))
    assert script.index("gh pr merge \"$PR\" --auto") < script.index("pick_issue.py tidy")
    assert merge["permissions"]["issues"] == "write"
    assert "tidy()" in (SCRIPTS / "pick_issue.py").read_text().split("def main()")[1]


def after_the_wait(tmp_path, state):
    """Run the gate's wait for the merge and what follows it, with stand-ins for gh, sleep and python3.
    Returns what python3 was asked to run."""
    merge = workflow("gate.yml")["jobs"]["merge"]
    script = next(s["run"] for s in steps(merge) if "merge_gate.py decide" in s.get("run", "")).splitlines()
    start = next(i for i, line in enumerate(script) if line.strip().startswith("for _ in $(seq"))
    end = next(i for i in range(start, len(script)) if script[i].strip() == "fi" or script[i].endswith("; fi"))
    log = tmp_path / "calls.log"
    log.unlink(missing_ok=True)
    for name, body in (("gh", f"echo {state}"), ("sleep", "true"), ("python3", 'echo "$*" >> "$LOG"')):
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "LOG": str(log), "PR": "104"}
    ran = subprocess.run(["bash", "-eo", "pipefail", "-c", "\n".join(script[start:end + 1])], env=env,
                         capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    return log.read_text() if log.exists() else ""


def test_the_gate_sweeps_when_the_pull_request_it_approved_has_not_merged_by_the_end_of_its_wait(tmp_path):
    assert after_the_wait(tmp_path, "OPEN") == ".github/scripts/pick_issue.py sweep\n"
    assert after_the_wait(tmp_path, "MERGED") == ".github/scripts/pick_issue.py tidy\n"
    assert after_the_wait(tmp_path, "CLOSED") == ""


def test_the_job_that_picks_an_issue_may_label_and_comment_on_pull_requests_but_not_write_to_the_repository():
    assert workflow("fix.yml")["jobs"]["pick"]["permissions"] == {
        "contents": "read", "issues": "write", "pull-requests": "write", "statuses": "read"}


def test_the_tests_started_for_one_of_claudes_fixes_report_their_result_as_a_status():
    """GitHub does not count the checks of a run that another workflow started, and it holds the tests of a
    pull request that a workflow opened until a person approves them. So when the fix workflow starts the
    tests, a second job says how they ended as the status `tests`, which is tied to the commit and counts.
    That job runs after the code, on another machine, and runs none of it."""
    jobs = workflow("tests.yml")["jobs"]
    job = jobs["report"]
    assert job["needs"] == "tests"
    assert job["if"] == "always() && github.event_name == 'workflow_dispatch'"
    assert job["permissions"] == {"statuses": "write"}
    assert not any("uses" in s for s in steps(job))     # it checks nothing out
    step, = steps(job)
    assert step["env"]["SHA"] == "${{ github.sha }}"
    assert step["env"]["RESULT"] == "${{ needs.tests.result }}"
    assert not (WORKFLOWS / "report.yml").exists()      # a workflow_run workflow is not started for such a run


def test_tests_that_pass_are_reported_for_their_commit(tmp_path):
    call, = report(tmp_path, "success", sha="0123456789abcdef0123456789abcdef01234567").splitlines()
    assert "repos/someone/jewelcase/statuses/0123456789abcdef0123456789abcdef01234567" in call
    assert "state=success" in call and "context=tests" in call


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_tests_that_fail_or_do_not_finish_are_reported_as_failed(tmp_path, result):
    """A pull request must not wait for ever on tests that were stopped: a later run reports afresh."""
    call, = report(tmp_path, result).splitlines()
    assert "state=failure" in call and "context=tests" in call


def test_nothing_is_reported_for_something_that_is_not_a_commit(tmp_path):
    assert report(tmp_path, "success", sha="main; echo") == ""


def test_only_these_jobs_may_write_to_the_repository_and_only_the_one_the_owner_starts_runs_claude():
    writers = {f"{file}:{name}": job for file, name, job, _ in all_jobs()
               if job["permissions"].get("contents") == "write"}
    assert set(writers) == {"fix.yml:open", "gate.yml:merge", "release.yml:publish", "release.yml:propose",
                            "claude.yml:claude"}
    assert {key for key, job in writers.items() if claude_steps(job)} == {"claude.yml:claude"}


def test_the_maintainers_claude_starts_only_from_the_owners_comment():
    job = workflow("claude.yml")["jobs"]["claude"]
    assert workflow("claude.yml")["on"] == {"issue_comment": {"types": ["created"]}}
    assert job["if"] == ("contains(github.event.comment.body, '@claude') && "
                         "github.event.comment.author_association == 'OWNER'")


def test_the_maintainers_claude_reads_only_the_owners_comments_in_the_thread():
    """The issue's own text still reaches it; the comments of everyone else do not. The action builds the
    prompt from the issue or pull request and the owner's comments; no tool may fetch a thread itself,
    since `gh issue view --comments` and its kind print everyone's comments on any issue."""
    step, = claude_steps(workflow("claude.yml")["jobs"]["claude"])
    assert step["with"]["include_comments_by_actor"] == "${{ github.repository_owner }}"
    reaches_github = [t for t in allowed_tools(step)
                      if t.startswith(("Bash(gh", "Bash(curl", "Bash(wget", "WebFetch", "mcp__github"))]
    assert reaches_github == []


def test_the_maintainers_claude_can_edit_commit_and_push_one_branch_but_runs_no_code():
    """The action itself adds what it needs to commit, push and update its comment (src/modes/tag/index.ts
    at the pinned commit). It pushes only the branch it was set up on: a new one on an issue, the pull
    request's own branch on an open pull request (src/github/operations/branch.ts, scripts/git-push.sh).
    With the environment scrubbed Claude Code runs in default mode whatever mode it is given, so its
    edits come from one rule scoped to the checkout. An Edit rule covers every tool that changes a file,
    Write included; Claude Code matches no Write rule at all. A bare Edit would let it write anywhere on
    the runner."""
    step, = claude_steps(workflow("claude.yml")["jobs"]["claude"])
    assert set(allowed_tools(step)) == {"Read", "Grep", "Glob", "Edit(./**)"}
    assert re.findall(r"--permission-mode (\S+)", step["with"]["claude_args"]) == ["default"]


def test_the_maintainers_claude_may_not_write_a_workflow_file_its_push_would_be_refused_for():
    """The workflows' token can push no workflow file, and GitHub then refuses the whole push. The Edit
    rule refuses Write too."""
    step, = claude_steps(workflow("claude.yml")["jobs"]["claude"])
    assert "Edit(./.github/workflows/**)" in disallowed_tools(step)
    assert not any(t.startswith("Write(") for t in allowed_tools(step) + disallowed_tools(step))


def test_nothing_else_on_the_maintainers_claude_step_widens_what_it_may_do():
    """The action takes the last permission mode it is given and adds up every tool list, however it is
    spelled, and some of its inputs open it to strangers or to forks; any other switch (--settings,
    --add-dir, --mcp-config) widens it too. allowed_non_write_users names only the owner (see the test
    that keeps the job's token out of the checkout)."""
    step, = claude_steps(workflow("claude.yml")["jobs"]["claude"])
    assert set(step) == {"uses", "with"}, "a step's own env would win over the job's scrub"
    assert set(step["with"]) == {"claude_code_oauth_token", "github_token", "include_comments_by_actor",
                                 "allowed_non_write_users", "claude_args"}
    words = shlex.split(step["with"]["claude_args"])
    assert words[::2] == ["--permission-mode", "--allowedTools", "--disallowedTools"]
    assert not any(w.startswith("-") for w in words[1::2])


def test_the_maintainers_claude_works_on_the_workflows_own_token_in_a_scrubbed_environment():
    """That token can never change a workflow file and its pushes start no workflow. With no id token the
    action cannot fetch the Claude GitHub App's token either. Git gets it from GH_TOKEN through the
    action's credential helper, which the scrub leaves to the programs Claude starts."""
    job = workflow("claude.yml")["jobs"]["claude"]
    assert job["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"}
    step, = claude_steps(job)
    assert step["with"]["github_token"] == "${{ secrets.GITHUB_TOKEN }}"
    assert job["env"]["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
    for rule in ("Read(//proc/**)", "Bash(gh * --jq*)", "Bash(gh * -q*)", "Bash(gh * --template*)",
                 "Bash(gh * -t*)"):
        assert rule in step["with"]["claude_args"], rule
    for s in steps(job):
        if "actions/checkout" in s.get("uses", ""):
            assert (s.get("with") or {}).get("persist-credentials") is False


def test_the_maintainers_claude_keeps_the_job_token_out_of_the_checkout_it_can_read():
    """Without allowed_non_write_users the action writes the job's token into the origin URL in
    .git/config, which Read, Grep and Glob may open while Claude reads a stranger's issue text. With it
    the action backs git with a credential helper that reads GH_TOKEN only at push time, and the file
    holds no token (src/github/operations/git-config.ts at the pinned commit). It lets in nobody new: the
    write check is skipped only for the owner, who has write anyway, and the job still starts only from
    the owner's comment. Never "*", which would skip it for everyone."""
    job = workflow("claude.yml")["jobs"]["claude"]
    step, = claude_steps(job)
    assert step["with"]["allowed_non_write_users"] == "${{ github.repository_owner }}"
    assert "github.event.comment.author_association == 'OWNER'" in job["if"]


def test_a_job_that_scrubs_claudes_environment_has_bubblewrap_working_before_claude_starts():
    """With the scrub on, Claude Code refuses to start without bubblewrap, and the runner image has none.
    A job open to everyone (allowed_non_write_users "*") is left to the action. Any other scrubbed job,
    the maintainer's claude among them though it names the owner there, installs it itself, lets it make
    namespaces (Ubuntu 24.04 forbids that by default) and stops if it still cannot: the action's own try
    goes on when it fails."""
    checked = set()
    for file, name, job, _ in all_jobs():
        for step in claude_steps(job):
            if ((job.get("env") or {}).get("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB") != "1"
                    or step["with"].get("allowed_non_write_users") == "*"):
                continue
            checked.add(f"{file}:{name}")
            before = steps(job)[:steps(job).index(step)]
            script = "\n".join(s.get("run", "") for s in before)
            assert re.search(r"apt-get install .*\bbubblewrap\b", script), f"{file}:{name}"
            assert "sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" in script, f"{file}:{name}"
            assert re.search(r"^\s*bwrap [^|;&#]*--unshare-pid[^|;&#]*$", script, re.M), \
                f"{file}:{name} never tries it, or goes on when it fails"
            assert not any(s.get("continue-on-error") for s in before), f"{file}:{name}"
    assert "claude.yml:claude" in checked


def test_a_release_starts_when_the_version_on_main_changes_or_when_the_maintainer_starts_it():
    """Raising the version is a change to pyproject.toml, which never merges by itself: a person decides."""
    on = workflow("release.yml")["on"]
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"] == {"branches": ["main"], "paths": ["pyproject.toml"]}
    assert not gate.allowed("pyproject.toml")
    jobs = workflow("release.yml")["jobs"]
    plan, = [s for s in steps(jobs["plan"]) if s.get("id") == "plan"]
    assert plan["env"]["BEFORE"] == "${{ github.event.before }}"     # so that only a raised version releases
    # Publishing happens on main only, and by hand only when the owner starts it: several jobs of the
    # automation may start workflows, and none of them may start a release.
    by_the_owner = "github.actor == github.repository_owner"
    assert plan["env"]["PUBLISH"] == ("${{ github.ref == 'refs/heads/main' && (github.event_name == 'push' || "
                                      f"(inputs.publish && {by_the_owner})) }}}}")
    assert jobs["publish"]["if"] == ("needs.plan.outputs.do == 'release' && github.ref == 'refs/heads/main' && "
                                     f"(github.event_name == 'push' || {by_the_owner})")
    assert jobs["propose"]["if"] == f"github.event_name == 'workflow_dispatch' && inputs.version != '' && {by_the_owner}"
    # a trial must not push a waiting release out of the queue
    assert "concurrency" not in workflow("release.yml")
    assert jobs["publish"]["concurrency"] == {"group": "release-publish", "cancel-in-progress": False}


def test_the_job_that_builds_a_release_cannot_publish_and_the_job_that_publishes_runs_no_code():
    jobs = workflow("release.yml")["jobs"]
    assert jobs["plan"]["permissions"] == {"contents": "read"}
    assert jobs["build"]["permissions"] == {"contents": "read"}
    for name in ("plan", "build"):
        checkout = next(s for s in steps(jobs[name]) if "actions/checkout" in s.get("uses", ""))
        assert checkout["with"]["persist-credentials"] is False
    publish = jobs["publish"]
    assert publish["permissions"] == {"contents": "write"}
    assert publish["needs"] == ["plan", "build"]
    assert not any("actions/checkout" in s.get("uses", "") for s in steps(publish))
    assert not any("packaging/" in s.get("run", "") or "uv " in s.get("run", "") for s in steps(publish))
    assert jobs["build"]["if"] == "needs.plan.outputs.do == 'release' || needs.plan.outputs.do == 'trial'"


def publish(tmp_path, tag_before="", broken=False):
    """Run the publish step with a stand-in for gh. `tag_before` is the commit the tag marks beforehand.

    Returns the exit code and what gh was asked to create.
    """
    step = next(s for s in steps(workflow("release.yml")["jobs"]["publish"]) if "gh release create" in s.get("run", ""))
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "Jewelcase-x86_64.AppImage").write_bytes(b"not really an AppImage")
    digest = subprocess.run(["sha256sum", "Jewelcase-x86_64.AppImage"], cwd=dist, capture_output=True, text=True).stdout
    (dist / "Jewelcase-x86_64.AppImage.sha256").write_text(digest)
    (tmp_path / "tag").write_text(tag_before)
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/sh
case "$1 $2" in
  "api repos/someone/jewelcase/git/ref/tags/v0.2.0")
    if [ -n "$GH_BROKEN" ]; then echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1; fi
    if [ -s "$GH_STATE/tag" ]; then cat "$GH_STATE/tag"; else echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi ;;
  "release create")
    printf '%s\n' "$*" >> "$GH_STATE/created"
    [ -s "$GH_STATE/tag" ] || printf '%s' "$GITHUB_SHA" > "$GH_STATE/tag" ;;      # an existing tag is kept
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
""")
    gh.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GH_STATE": str(tmp_path), "GH_REPO": "someone/jewelcase",
           "GH_BROKEN": "1" if broken else "", "VERSION": "0.2.0", "GITHUB_SHA": HEAD}
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, cwd=tmp_path, capture_output=True, text=True)
    created = (tmp_path / "created").read_text() if (tmp_path / "created").exists() else ""
    return done.returncode, created


def test_the_release_is_published_under_a_new_tag_for_the_commit_that_was_built(tmp_path):
    code, created = publish(tmp_path)
    assert code == 0 and created.startswith("release create v0.2.0 ") and f"--target {HEAD}" in created
    assert "Jewelcase-x86_64.AppImage" in created and "Jewelcase-x86_64.AppImage.sha256" in created


def test_a_tag_planted_on_another_commit_stops_the_publishing(tmp_path):
    """The automation may make tags. One made for a version before its release must not steer the release."""
    assert publish(tmp_path, tag_before="c" * 40) == (1, "")


def test_nothing_is_published_while_the_tag_cannot_be_read(tmp_path):
    assert publish(tmp_path, broken=True) == (1, "")


def test_a_second_try_may_use_the_tag_the_first_try_left_on_the_same_commit(tmp_path):
    code, created = publish(tmp_path, tag_before=HEAD)
    assert code == 0 and created.startswith("release create v0.2.0 ")


def test_the_pull_request_that_raises_the_version_is_checked_like_any_other_and_merged_by_the_maintainer():
    job = workflow("release.yml")["jobs"]["propose"]
    script = next(s["run"] for s in steps(job) if "release_plan.py bump" in s.get("run", ""))
    # the version is checked by the tested script before anything is named after it
    assert script.index("release_plan.py bump") < script.index("git switch -c")
    assert "gh workflow run tests.yml" in script and "gh workflow run gate.yml" in script
    assert "gh pr merge" not in (WORKFLOWS / "release.yml").read_text()
    assert gate.issue_number("release/v0.2.0") is None           # so the gate leaves it to the maintainer


def test_tags_once_made_cannot_be_moved_or_deleted_by_the_automation():
    setup = (SCRIPTS / "setup_repo.sh").read_text()
    tags = setup[setup.index('"name": "tags"'):]
    tags = tags[:tags.index("JSON")]
    assert '{"type": "update"}' in tags and '{"type": "deletion"}' in tags
    assert '"creation"' not in tags                               # the release workflow makes the tag


def test_the_checks_main_requires_are_the_ones_the_workflows_report():
    setup = (SCRIPTS / "setup_repo.sh").read_text()
    assert '"context": "tests"' in setup and "tests" in workflow("tests.yml")["jobs"]
    assert "context=tests" in (WORKFLOWS / "tests.yml").read_text()
    assert '"context": "gate"' in setup and "context=gate" in (WORKFLOWS / "gate.yml").read_text()


# ---------------------------------------------------------------- a triage that fails
HANDED_OVER = "Claude could not read this issue, so it waits for the maintainer."


def hand_over(tmp_path, *labels):
    """Run the step that hands a failed triage to the maintainer, with a stand-in for gh that says the
    issue carries `labels`. Returns what the step asked gh to do, one call per line."""
    job = workflow("triage.yml")["jobs"]["triage"]
    step = next((s for s in steps(job) if s.get("name") == "If Claude's step failed, hand the issue over"), None)
    assert step is not None, "the job triage has no step that hands a failed triage over"
    log = tmp_path / "gh.log"
    gh = tmp_path / "gh"
    # `gh issue view --jq` prints what the query makes of the labels: their names, separated by spaces
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GH_LOG"\n'
                  'case "$1 $2" in "issue view") printf "%s\\n" "$GH_LABELS" ;; esac\n')
    gh.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log), "GH_LABELS": " ".join(labels),
           "GH_TOKEN": "not-a-token", "GH_REPO": "someone/jewelcase", "ISSUE_NUMBER": "7"}
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return log.read_text().splitlines()


def test_when_triage_fails_the_issue_is_handed_to_the_maintainer_with_one_fixed_sentence(tmp_path):
    calls = hand_over(tmp_path, "bug")
    assert "issue edit 7 --add-label needs-maintainer" in calls
    comments = [c for c in calls if c.startswith("issue comment")]
    assert comments == [f"issue comment 7 --body {HANDED_OVER}"]


def test_a_second_failure_on_an_issue_that_already_waits_for_the_maintainer_adds_no_second_comment(tmp_path):
    calls = hand_over(tmp_path, "bug", "needs-maintainer")
    assert not [c for c in calls if c.startswith("issue comment")]
    assert all(c.startswith(("issue view 7 ", "issue edit 7 ")) for c in calls), calls


def test_the_step_that_hands_a_failed_triage_over_runs_last_on_failure_or_on_a_cancelled_job_and_claudes_step_times_out_before_the_job_does():
    """A step that times out has failed, which starts the hand-over; the job's last minutes are for it."""
    job = workflow("triage.yml")["jobs"]["triage"]
    names = [s.get("name") for s in steps(job)]
    assert names[-2:] == ["If Claude's step failed, say why", "If Claude's step failed, hand the issue over"]
    last = steps(job)[-1]
    assert last["if"] == "failure() || cancelled()"
    assert "${{" not in last["run"] and "env" not in last    # only the job's GH_TOKEN, GH_REPO and ISSUE_NUMBER
    step, = claude_steps(job)
    assert step["timeout-minutes"] == 12 and job["timeout-minutes"] == 15
