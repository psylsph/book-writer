"""A chapter a revision made worse is checked against its outline, then
re-drafted once (book.redraft_on_rejection; agents/editor.py _try_redraft).

Run 20261215-184028-df03 shipped every chapter with "revision rejected
(problem score 8 -> 13)" and timeline/constraint findings that objected to
the outline's own events. These pin what replaced that dead end.
"""

import json

import pytest

from agents import editor, reviewer, writer
from shared.llm_client import AbortRun
from shared.story import STORY, set_story
from tests.test_agents import (_body_of, _config, _editor_context, _words)

DRAFT = _words(120) + " foo"               # 1 finding (a banned word)
WORSE = _words(120) + " foo bar"           # 2 findings: rejected as worse
CLEAN = _words(120, prefix="delta")        # 0 findings


def _run(monkeypatch, redraft_reply, revise_reply=WORSE):
    """run_editor with a revision that makes the chapter worse, and a
    scripted re-draft. Returns the list of problems each re-draft was given."""
    asked = []

    def prose(prompt, **kwargs):
        if "You are revising" in prompt:
            return revise_reply
        return _body_of(prompt)                  # a no-op polish

    def redraft(number, problems):
        asked.append(problems)
        if isinstance(redraft_reply, Exception):
            raise redraft_reply
        return redraft_reply

    monkeypatch.setattr(editor, "generate_prose", prose)
    monkeypatch.setattr(editor, "redraft_chapter", redraft)
    editor.run_editor()
    return asked


def test_a_better_redraft_replaces_a_chapter_revising_made_worse(
        tmp_path, monkeypatch, capsys):
    out = _config(tmp_path)
    _editor_context(DRAFT)
    asked = _run(monkeypatch, CLEAN)
    assert len(asked) == 1 and any("foo" in p for p in asked[0])
    assert STORY["final"][1] == CLEAN
    assert STORY["drafts"][1] == DRAFT              # the first draft is kept
    assert (out / "interim" / "redraft_chapter_01.md").exists()
    assert "re-drafted from the outline" in capsys.readouterr().out


def test_a_redraft_that_is_no_better_is_thrown_away_but_saved(tmp_path,
                                                             monkeypatch):
    out = _config(tmp_path)
    _editor_context(DRAFT)
    _run(monkeypatch, _words(120) + " foo bar")
    assert STORY["final"][1] == DRAFT
    # never lose generated text: the rejected re-draft is still on disk
    assert "bar" in (out / "interim" / "redraft_chapter_01.md").read_text()


@pytest.mark.parametrize("reply", [None, RuntimeError("no route")])
def test_an_unusable_or_failed_redraft_keeps_the_earlier_version(
        tmp_path, monkeypatch, reply):
    _config(tmp_path)
    _editor_context(DRAFT)
    _run(monkeypatch, reply)
    assert STORY["final"][1] == DRAFT


def test_a_server_outage_during_the_redraft_aborts_the_run(tmp_path,
                                                          monkeypatch):
    _config(tmp_path)
    _editor_context(DRAFT)
    with pytest.raises(AbortRun):
        _run(monkeypatch, AbortRun("down"))


def test_the_redraft_can_be_switched_off(tmp_path, monkeypatch):
    _config(tmp_path, "  redraft_on_rejection: false\n")
    _editor_context(DRAFT)
    assert _run(monkeypatch, CLEAN) == []
    assert STORY["final"][1] == DRAFT


def test_only_a_revision_that_made_things_worse_triggers_it(tmp_path,
                                                           monkeypatch):
    # a revision that fixes the finding is accepted; nothing to re-draft
    _config(tmp_path)
    _editor_context(DRAFT)
    assert _run(monkeypatch, CLEAN, revise_reply=_words(120)) == []


def test_findings_the_outline_calls_for_are_dropped_before_redrafting(
        tmp_path, monkeypatch):
    _config(tmp_path)
    timeline = {"type": "timeline", "description": "the day repeats",
                "fix": ""}

    def outline_check(number, issues):
        return [], list(issues)                 # the outline requires them all

    monkeypatch.setattr(editor, "outline_required", outline_check)
    monkeypatch.setattr(editor, "redraft_chapter",
                        lambda n, p: pytest.fail("nothing left to fix"))
    notes = []
    got = editor._try_redraft(1, "Ch1", DRAFT, [], "revise", [timeline],
                              lambda text: [], notes, reviewer_on=True)
    assert got == (DRAFT, [], "revise", [])
    assert "outline itself calls for" in notes[0]


# ------------------------------------------------------------ the outline check

def _issues():
    return [{"type": "timeline", "description": "Kirsty arrives twice",
             "fix": ""},
            {"type": "dead_resurrection", "description": "Dan walks", "fix": ""},
            {"type": "constraint", "description": "the day is too short",
             "fix": ""}]


def _outline_story():
    set_story("chapters", [{"number": 1, "title": "Gate",
                            "summary": "Kirsty arrives at the gate at dawn."}])
    set_story("bible", {"title": "T", "constraints": ["One day only."]})


def test_the_outline_check_drops_only_what_the_plan_requires(tmp_path,
                                                            monkeypatch):
    _config(tmp_path)
    _outline_story()
    asked = []

    def reply(prompt, **kwargs):
        asked.append((prompt, kwargs))
        return json.dumps({"findings": [
            {"n": 1, "outline_requires": True, "why": "the plan says so"},
            {"n": 2, "outline_requires": False}]})

    monkeypatch.setattr(reviewer, "generate_with_wait", reply)
    kept, dropped = reviewer.outline_required(1, _issues())
    assert [i["description"] for i in dropped] == ["Kirsty arrives twice"]
    # not a timeline/constraint finding: never sent, never dropped
    assert [i["type"] for i in kept] == ["dead_resurrection", "constraint"]
    prompt, kwargs = asked[0]
    assert "Kirsty arrives at the gate at dawn." in prompt
    assert "Dan walks" not in prompt
    assert kwargs["agent"] == "reviewer" and kwargs["json_mode"] is True


@pytest.mark.parametrize("raw", ["not json",
                                 json.dumps({"findings": [{"n": True,
                                                           "outline_requires": True}]}),
                                 json.dumps({"findings": [{"n": 9,
                                                           "outline_requires": True}]})])
def test_an_unreadable_outline_check_drops_nothing(tmp_path, monkeypatch, raw):
    _config(tmp_path)
    _outline_story()
    monkeypatch.setattr(reviewer, "generate_with_wait", lambda p, **k: raw)
    kept, dropped = reviewer.outline_required(1, _issues())
    assert dropped == [] and len(kept) == 3


def test_the_outline_check_costs_nothing_without_plan_findings(tmp_path,
                                                               monkeypatch):
    _config(tmp_path)
    monkeypatch.setattr(reviewer, "generate_with_wait",
                        lambda p, **k: pytest.fail("no call"))
    issues = [{"type": "knowledge", "description": "x", "fix": ""}]
    assert reviewer.outline_required(1, issues) == (issues, [])


def test_the_outline_check_lets_an_outage_abort(tmp_path, monkeypatch):
    _config(tmp_path)
    _outline_story()

    def down(prompt, **kwargs):
        raise AbortRun("down")

    monkeypatch.setattr(reviewer, "generate_with_wait", down)
    with pytest.raises(AbortRun):
        reviewer.outline_required(1, _issues())


# ------------------------------------------------------------------ the writer

def test_a_redraft_is_the_first_drafts_prompt_plus_what_to_avoid_and_keep(
        tmp_path, monkeypatch):
    _config(tmp_path)
    set_story("chapters", [{"number": 1, "title": "Gate", "part": "",
                            "summary": "Kirsty arrives at the gate."}])
    set_story("bible", {"title": "T", "characters": []})
    set_story("title", "T")
    set_story("summaries", {1: "Kirsty arrived and met Stuart."})
    prompts_seen = []

    def prose(prompt, **kwargs):
        prompts_seen.append((prompt, kwargs))
        return _words(120)

    monkeypatch.setattr(writer, "generate_prose", prose)
    assert writer.redraft_chapter(1, ["timeline: the day repeats"]) == _words(120)
    prompt, kwargs = prompts_seen[0]
    assert prompt.startswith('Write Chapter 1 of "T".')       # the same prompt
    assert "Chapter summary: Kirsty arrives at the gate." in prompt
    assert "- timeline: the day repeats" in prompt
    assert "Kirsty arrived and met Stuart." in prompt         # events kept
    assert kwargs["agent"] == "writer"
    assert STORY.get("drafts", {}) == {}                      # no state touched


def test_an_accepted_redraft_refreshes_the_chapters_story_state(tmp_path,
                                                               monkeypatch):
    # drafting the whole book first: later chapters' reviews check against
    # chapter 1's facts, which still describe the first draft
    _config(tmp_path)
    _editor_context(DRAFT)
    refreshed = []
    monkeypatch.setattr(editor, "refresh_state", refreshed.append)
    _run(monkeypatch, CLEAN)
    assert STORY["final"][1] == CLEAN and refreshed == [1]


def test_a_rejected_redraft_refreshes_nothing(tmp_path, monkeypatch):
    _config(tmp_path)
    _editor_context(DRAFT)
    refreshed = []
    monkeypatch.setattr(editor, "refresh_state", refreshed.append)
    _run(monkeypatch, _words(120) + " foo bar")
    assert refreshed == []


def test_a_redraft_that_loses_most_of_the_chapter_is_rejected(tmp_path,
                                                             monkeypatch):
    _config(tmp_path)
    _editor_context(DRAFT)
    _run(monkeypatch, _words(20, prefix="delta"))
    assert STORY["final"][1] == DRAFT


def test_a_redraft_that_invents_a_name_is_rejected(tmp_path, monkeypatch,
                                                   capsys):
    _config(tmp_path)
    _editor_context(DRAFT)
    _run(monkeypatch, CLEAN + " and then Zebulon arrived")
    assert STORY["final"][1] == DRAFT
    assert "Zebulon" in capsys.readouterr().out


def _reviewed_redraft(tmp_path, monkeypatch, fresh_issues):
    """_try_redraft with the reviewer on; the kept version's review is on disk."""
    out = _config(tmp_path)
    _editor_context(DRAFT)
    review = out / "interim" / "review_chapter_01.md"
    review.parent.mkdir(parents=True, exist_ok=True)
    review.write_text("the kept version's review")
    prefixes = []

    def run_reviewer(n, title, text, prefix="review"):
        prefixes.append(prefix)
        return ("revise" if fresh_issues else "pass"), list(fresh_issues)

    monkeypatch.setattr(editor, "run_reviewer", run_reviewer)
    monkeypatch.setattr(editor, "outline_required", lambda n, i: (list(i), []))
    monkeypatch.setattr(editor, "redraft_chapter", lambda n, p: CLEAN)
    old = [{"type": "continuity", "description": "a", "fix": ""},
           {"type": "continuity", "description": "b", "fix": ""}]
    got = editor._try_redraft(1, "Ch1", DRAFT, [], "revise", old,
                              lambda text: [], [], reviewer_on=True)
    return got, review, prefixes


def test_a_rejected_redraft_leaves_the_chapters_review_alone(tmp_path,
                                                            monkeypatch):
    issues = [{"type": "continuity", "description": d, "fix": ""}
              for d in "xyz"]
    got, review, prefixes = _reviewed_redraft(tmp_path, monkeypatch, issues)
    assert got[0] == DRAFT
    assert prefixes == ["redraft_review"]
    assert review.read_text() == "the kept version's review"


def test_an_accepted_redraft_becomes_the_chapters_review(tmp_path, monkeypatch):
    got, review, _ = _reviewed_redraft(tmp_path, monkeypatch, [])
    assert got[0] == CLEAN
    assert "Verdict: PASS" in review.read_text()


def test_a_redraft_is_told_how_the_next_chapter_opens(tmp_path, monkeypatch):
    # the whole book was drafted first: chapter 2 already continues chapter 1
    _config(tmp_path)
    set_story("chapters", [{"number": 1, "title": "Gate", "part": "",
                            "summary": "Kirsty arrives."},
                           {"number": 2, "title": "Hall", "part": "",
                            "summary": "Kirsty explores."}])
    set_story("bible", {"title": "T", "characters": []})
    set_story("title", "T")
    set_story("drafts", {1: _words(120), 2: "Kirsty stepped into the hall."})
    prompts_seen = []

    def prose(prompt, **kwargs):
        prompts_seen.append(prompt)
        return _words(120)

    monkeypatch.setattr(writer, "generate_prose", prose)
    writer.redraft_chapter(1, ["x"])
    assert "NEXT CHAPTER OPENING" in prompts_seen[0]
    assert "Kirsty stepped into the hall." in prompts_seen[0]
    prompts_seen.clear()
    writer.redraft_chapter(2, ["x"])                 # the last chapter: none
    assert "NEXT CHAPTER OPENING" not in prompts_seen[0]


def test_no_redraft_once_an_earlier_round_helped(tmp_path, monkeypatch):
    # run 20261216-180247-123c: 6 of 7 re-drafts refused, and the one kept
    # threw away two accepted rounds of edits for 13 -> 12
    out = _config(tmp_path, "  revision_rounds: 3\n")
    _editor_context(WORSE)                          # 2 findings
    replies = iter([DRAFT, WORSE])                  # 2 -> 1, then 1 -> 2

    def prose(prompt, **kwargs):
        if "You are revising" in prompt:
            return next(replies)
        return _body_of(prompt)
    asked = []
    monkeypatch.setattr(editor, "generate_prose", prose)
    monkeypatch.setattr(editor, "redraft_chapter",
                        lambda n, problems: asked.append(problems) or CLEAN)
    editor.run_editor()
    assert asked == [] and STORY["final"][1] == DRAFT
    assert ("no re-draft: an earlier round had already improved"
            in (out / "interim" / "diff_chapter_01.md").read_text())
