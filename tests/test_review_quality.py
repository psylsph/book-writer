"""Reviewer checks, cross-chapter repetition lint and edit diffs."""

import json

import pytest

from agents import editor, reviewer
from shared.consistency import (lint_book, phrase_repeats,
                                repeated_phrase_finding,
                                repeated_phrases_in_book)
from shared.story import STORY, reset_story, set_story
from shared.llm_client import EndpointUnavailable, load_config
from shared.prompts import unfence

BIBLE = {"title": "T", "world": "A marsh", "constraints": [
    "Close third person, past tense, one POV per chapter.",
    'Never "unhurried".'],
    "characters": [{"name": "Aria", "role": "", "description": ""},
                   {"name": "Tom", "role": "", "description": ""}]}
CHAPTERS = [{"number": n, "title": f"Ch{n}", "summary": f"Outline {n}: Aria "
             "finds the hidden letter.", "part": ""} for n in (1, 2, 3)]


def _config(tmp_path, book=""):
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path / "out"}"\n'
                    f"book:\n  words_per_chapter: 100\n{book}"
                    "agents:\n  reviewer:\n    enabled: false\n")
    load_config(path)
    reset_story()
    set_story("bible", BIBLE)
    set_story("chapters", CHAPTERS)
    set_story("chronology", {})
    set_story("research", {1: "- Plot beat: Aria finds the hidden letter."})


def _words(n, prefix="alpha"):
    return " ".join(f"{prefix}{i % 7}" for i in range(n))


# ------------------------------------------------------------ reviewer checks

class Reply:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def __call__(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        return self.payload if isinstance(self.payload, str) \
            else json.dumps(self.payload)


def _review(tmp_path, monkeypatch, payload, book=""):
    _config(tmp_path, book)
    reply = Reply(payload)
    monkeypatch.setattr(reviewer, "generate_with_wait", reply)
    return reviewer.run_reviewer(1, "Ch1", "A draft."), reply


def test_all_three_checks_are_on_by_default(tmp_path, monkeypatch):
    _, reply = _review(tmp_path, monkeypatch, {"verdict": "pass", "issues": []})
    prompt = reply.calls[0]["prompt"]
    assert "STORY FACTS BEFORE THIS CHAPTER" in prompt
    assert "CHAPTER OUTLINE" in prompt and "Aria finds the hidden letter" in prompt
    assert "LORE BRIEF (plot beats to hit)" in prompt
    assert "AUTHOR CONSTRAINTS" in prompt and "Close third person" in prompt
    assert "outline_gap" in prompt and "constraint" in prompt
    assert "dead_resurrection" in prompt


def test_outline_only_review_leaves_out_the_other_checks(tmp_path,
                                                         monkeypatch):
    (verdict, issues), reply = _review(
        tmp_path, monkeypatch,
        {"verdict": "revise", "issues": [
            {"type": "outline_gap", "description": "the letter is never found",
             "fix": "add a short discovery"},
            {"type": "timeline", "description": "a continuity complaint",
             "fix": ""}]},
        book="  review_checks: [outline]\n")
    prompt = reply.calls[0]["prompt"]
    assert "STORY FACTS" not in prompt and "AUTHOR CONSTRAINTS" not in prompt
    assert "CHAPTER OUTLINE" in prompt
    # the continuity-type issue belongs to a disabled check and is dropped
    assert verdict == "revise"
    assert [i["type"] for i in issues] == ["outline_gap"]


def test_constraint_issue_is_reported(tmp_path, monkeypatch):
    (verdict, issues), _ = _review(
        tmp_path, monkeypatch,
        {"verdict": "revise", "issues": [
            {"type": "constraint", "description": "head-hops into Tom's POV",
             "fix": "keep to Aria"}]},
        book="  review_checks: [constraints]\n")
    assert verdict == "revise" and issues[0]["type"] == "constraint"


def test_unknown_check_names_fall_back_to_the_defaults(tmp_path, monkeypatch):
    _config(tmp_path, "  review_checks: [vibes]\n")
    assert reviewer.enabled_checks() == reviewer.DEFAULT_CHECKS
    # canon is opt-in: it cost ~2.5 minutes a chapter and confirmed nothing
    # on chapters 4-8 of run 20261216-203504-61f7
    assert "canon" in reviewer.ALL_CHECKS
    assert "canon" not in reviewer.DEFAULT_CHECKS
    _config(tmp_path, "  review_checks: [knowledge, canon]\n")
    assert reviewer.enabled_checks() == ("knowledge", "canon")
    _config(tmp_path, "  review_checks: constraints\n")     # a bare string
    assert reviewer.enabled_checks() == ("constraints",)


def test_verdict_follows_the_issues_not_the_models_label(tmp_path,
                                                         monkeypatch):
    (verdict, issues), _ = _review(tmp_path, monkeypatch, {
        "verdict": "pass", "issues": [
            {"type": "setting", "description": "wrong room", "fix": ""}]})
    assert verdict == "revise" and len(issues) == 1
    (verdict, issues), _ = _review(tmp_path, monkeypatch,
                                   {"verdict": "revise", "issues": []})
    assert verdict == "pass" and issues == []


def test_review_file_records_what_was_checked(tmp_path, monkeypatch):
    _review(tmp_path, monkeypatch, {"verdict": "pass", "issues": []},
            book="  review_checks: [continuity, outline]\n")
    text = (tmp_path / "out" / "interim" / "review_chapter_01.md").read_text()
    assert "PASS" in text and "checked: continuity, outline" in text


def test_garbage_review_never_blocks_the_pipeline(tmp_path, monkeypatch):
    (verdict, issues), _ = _review(tmp_path, monkeypatch, "not json at all")
    assert (verdict, issues) == (reviewer.UNREVIEWED, [])
    review = (tmp_path / "out" / "interim" / "review_chapter_01.md").read_text()
    assert "NOT REVIEWED" in review


def test_endpoint_outage_is_not_swallowed(tmp_path, monkeypatch):
    _config(tmp_path)

    def down(*a, **k):
        raise EndpointUnavailable("down")

    monkeypatch.setattr(reviewer, "generate_with_wait", down)
    with pytest.raises(EndpointUnavailable):
        reviewer.run_reviewer(1, "Ch1", "A draft.")


# --------------------------------------------------- repetition (deterministic)

PHRASE = "a shiver ran down her spine as the door creaked open slowly"
EARLIER = [f"{PHRASE} in chapter one. " + _words(40, "one"),
           f"Again {PHRASE} and the lamp went out. " + _words(40, "two")]


def test_phrase_reused_from_earlier_chapters_is_found():
    found = phrase_repeats(f"Later, {PHRASE}. Then tea.", EARLIER, ["Aria"])
    assert len(found) == 1
    phrase, count = found[0]
    assert "shiver ran down her spine" in phrase and count == 2


def test_a_phrase_used_only_once_before_is_not_flagged_yet():
    assert phrase_repeats(f"{PHRASE}.", EARLIER[:1]) == []
    assert phrase_repeats(f"{PHRASE}.", EARLIER[:1], min_prior=1) != []


def test_function_word_phrases_and_names_are_ignored():
    filler = "and then it was all of the way up in the air"
    assert phrase_repeats(filler, [filler, filler, filler]) == []
    said = "Aria said to Tom that Aria said to Tom"
    assert phrase_repeats(said, [said] * 3, names=["Aria", "Tom"]) == []


def test_repeated_phrase_finding_shape():
    finding = repeated_phrase_finding(f"{PHRASE}.", EARLIER, ["Aria"])
    assert finding["check"] == "repeated_phrase"
    assert "reword" in finding["detail"] and "used 2x before" in finding["detail"]
    assert repeated_phrase_finding("A wholly fresh sentence about rivers.",
                                   EARLIER) is None


def test_book_wide_repetition_report():
    texts = {1: EARLIER[0], 2: EARLIER[1], 3: f"Last: {PHRASE}. Done."}
    ((phrase, count, chapters),) = repeated_phrases_in_book(texts, ["Aria"])
    assert "shiver ran down her spine" in phrase
    assert count == 3 and chapters == [1, 2, 3]
    assert repeated_phrases_in_book({1: EARLIER[0], 2: "Nothing shared."}) == []


def test_lint_book_reports_repeated_phrases():
    texts = {1: EARLIER[0], 2: EARLIER[1], 3: f"Last: {PHRASE}."}
    findings = lint_book("\n".join(texts.values()), BIBLE, [], (), texts)
    assert any(f["check"] == "repeated_phrase" and "chapters 1, 2, 3"
               in f["detail"] for f in findings)
    assert not any(f["check"] == "repeated_phrase"
                   for f in lint_book("x", BIBLE, [], (), None))


# --------------------------------------------- editor: repetition and diffs

def _editor_run(tmp_path, monkeypatch, book="", revise=None, only=3):
    _config(tmp_path, book)
    drafts = {1: EARLIER[0] + " " + _words(60, "beta"),
              2: EARLIER[1] + " " + _words(60, "gamma"),
              3: f"Chapter three: {PHRASE}. " + _words(110, "delta")}
    set_story("drafts", drafts)
    prompts = []

    def prose(prompt, **kwargs):
        prompts.append(prompt)
        if "You are revising" in prompt:
            return revise if revise is not None else _words(120, "fresh")
        return unfence(prompt, "chapter")

    monkeypatch.setattr(editor, "generate_prose", prose)
    editor.run_editor(only=only)
    return prompts


def test_editor_asks_for_a_reused_phrase_to_be_reworded(tmp_path, monkeypatch):
    prompts = _editor_run(tmp_path, monkeypatch)
    revise = next(p for p in prompts if "You are revising" in p)
    assert "already used 2+ times in earlier chapters" in revise
    assert "shiver ran down her spine" in revise
    assert "For repeated_phrase findings, reword" in revise
    assert PHRASE not in STORY["final"][3]


def test_repetition_lint_can_be_switched_off(tmp_path, monkeypatch):
    prompts = _editor_run(tmp_path, monkeypatch,
                          book="  repetition_lint: false\n")
    assert not any("You are revising" in p for p in prompts)


def test_earlier_chapters_use_their_edited_text(tmp_path, monkeypatch):
    update = editor._earlier_bodies(
        3, {1: "draft one", 2: "draft two"},
        {1: "edited one"})
    assert update == ["edited one", "draft two"]
    assert editor._earlier_bodies(1, {1: "x"}, {}) == []


def test_editor_saves_a_diff_with_its_decisions(tmp_path, monkeypatch):
    _editor_run(tmp_path, monkeypatch)
    diff = (tmp_path / "out" / "interim" / "diff_chapter_03.md").read_text()
    assert diff.startswith("# Edit diff - Chapter 3: Ch3")
    assert "reviewer" not in diff                       # reviewer is off here
    assert "lint on the draft: 1 finding(s)" in diff and "repeated_phrase" in diff
    assert "round 1: revision accepted" in diff
    assert "polish accepted" in diff
    assert "```diff" in diff and "-Chapter three" in diff and "+fresh0" in diff


def test_diff_report_for_an_unchanged_chapter():
    text = "One sentence. Two sentences."
    report = editor.diff_report(1, "T", text, text, ["polish accepted"])
    assert "(no changes)" in report and "sentences unchanged: 100%" in report


def test_rejected_revision_is_recorded_in_the_diff(tmp_path, monkeypatch):
    shrunk = _words(20, "tiny")                     # < 100 words: discarded
    _editor_run(tmp_path, monkeypatch, revise=shrunk)
    diff = (tmp_path / "out" / "interim" / "diff_chapter_03.md").read_text()
    assert "revision rejected (the model's reply was too short to be a chapter)" in diff
    assert "kept the previous version and stopped revising" in diff


def test_an_issue_quoting_text_not_in_the_chapter_is_dropped(tmp_path,
                                                             monkeypatch):
    """The reviewer invented evidence: deterministic code checks the model."""
    payload = {"verdict": "revise", "issues": [
        {"type": "constraint", "description":
         'The draft says "Aria shouted at the burning sky" in present tense.',
         "fix": "x"},
        {"type": "constraint", "description":
         'The draft says "A draft." which is too short to be a chapter.'},
        {"type": "outline_gap", "description":
         "The chapter never shows Aria finding the letter.", "fix": "y"}]}
    (verdict, issues), _ = _review(tmp_path, monkeypatch, payload)
    assert [i["type"] for i in issues] == ["constraint", "outline_gap"]
    assert verdict == "revise"


def test_quotes_found():
    draft = "The rain came down on the harbour wall all night."
    assert reviewer.quotes_found('It says "came down on the harbour wall".',
                                 draft)
    assert not reviewer.quotes_found('It says "the moon rose over the hills".',
                                     draft)
    assert reviewer.quotes_found("No quotes at all.", draft)
    # one real quote is enough (the other may quote the outline)
    assert reviewer.quotes_found('"came down on the harbour wall" but the '
                                 'outline says "she leaves the island first"',
                                 draft)


# ------------------------------------------------------------ knowledge check

SECRET_STATE = {"summary": "s", "time": "", "location": "",
                "present": ["Aria"], "events": [
                    {"type": "secret_revealed", "who": ["Aria"],
                     "detail": "the letter names her heir"}]}
KNOW_DRAFT = ('Aria folded the map. "Heir to a drowned chapel," Tom muttered '
              "at the knot, and she said nothing.")
KNOW_QUOTE = '"Heir to a drowned chapel," Tom muttered at the knot.'


def _knowledge(tmp_path, monkeypatch, book="", broad=None):
    """Chapter 2's review, with a secret recorded in chapter 1 that only Aria
    knows. The broad review's reply is `broad`; the knowledge call says Tom
    acts on it. Returns (issues, knowledge_calls)."""
    from agents import knowledge_check
    _config(tmp_path, book)
    set_story("chronology", {1: dict(SECRET_STATE, number=1, title="Ch1")})
    calls = []
    monkeypatch.setattr(reviewer, "generate_with_wait", Reply(
        broad or {"verdict": "pass", "issues": []}))

    def knowledge_call(prompt, **kwargs):
        calls.append(kwargs)
        return json.dumps({"answer": True, "who": "Tom", "quote": KNOW_QUOTE})

    monkeypatch.setattr(knowledge_check, "generate_with_wait", knowledge_call)
    _, issues = reviewer.review_chapter(2, "Ch2", KNOW_DRAFT)
    return issues, calls


def test_the_knowledge_check_adds_its_issue_to_the_review(tmp_path, monkeypatch):
    issues, calls = _knowledge(tmp_path, monkeypatch)
    assert [i["type"] for i in issues] == ["knowledge"]
    assert KNOW_QUOTE in issues[0]["description"]
    # the narrow question, then its stricter confirmation
    assert len(calls) == 2 and calls[0]["agent"] == "knowledge"
    assert calls[1]["agent"] == "knowledge" and calls[0]["json_mode"] is True


def test_it_can_be_switched_off_in_review_checks(tmp_path, monkeypatch):
    issues, calls = _knowledge(
        tmp_path, monkeypatch,
        book="  review_checks: [continuity, outline, constraints]\n")
    assert issues == [] and calls == []
    assert "knowledge" in reviewer.ALL_CHECKS
    assert "knowledge" not in reviewer.PROMPT_CHECKS


def test_a_knowledge_issue_from_the_broad_review_is_not_doubled(tmp_path,
                                                                monkeypatch):
    broad = {"verdict": "revise", "issues": [
        {"type": "knowledge", "description": "Tom knows what he was never told",
         "fix": "remove it"}]}
    issues, calls = _knowledge(tmp_path, monkeypatch, broad=broad)
    assert [i["type"] for i in issues] == ["knowledge"] and calls == []


def test_the_knowledge_check_does_not_change_the_broad_prompt(tmp_path,
                                                              monkeypatch):
    _, reply = _review(tmp_path, monkeypatch, {"verdict": "pass", "issues": []})
    prompt = reply.calls[0]["prompt"]
    assert "KNOWLEDGE ERRORS" in prompt and "outline_gap" in prompt


def test_a_server_outage_during_the_knowledge_check_still_aborts(tmp_path,
                                                                 monkeypatch):
    from agents import knowledge_check
    _config(tmp_path)
    set_story("chronology", {1: dict(SECRET_STATE, number=1, title="Ch1")})
    monkeypatch.setattr(reviewer, "generate_with_wait",
                        Reply({"verdict": "pass", "issues": []}))

    def down(*a, **k):
        raise EndpointUnavailable("down")

    monkeypatch.setattr(knowledge_check, "generate_with_wait", down)
    with pytest.raises(EndpointUnavailable):
        reviewer.run_reviewer(2, "Ch2", KNOW_DRAFT)


# -------------------------------------------------- whole-book read, --recheck

def test_recheck_reports_without_rewriting(tmp_path, monkeypatch):
    _config(tmp_path)
    set_story("final", {1: "A draft."})
    reply = Reply({"verdict": "revise", "issues": [
        {"type": "outline_gap", "description": "the letter is never found",
         "fix": "add a short discovery"}]})
    monkeypatch.setattr(reviewer, "generate_with_wait", reply)
    assert reviewer.recheck_book() == 0
    report = (tmp_path / "out" / "interim" / "recheck_report.md").read_text()
    assert "Findings: 1" in report and "Chapter 1" in report
    assert (tmp_path / "out" / "interim" / "recheck_chapter_01.md").exists()
    assert not (tmp_path / "out" / "interim" / "review_chapter_01.md").exists()
    assert STORY["final"] == {1: "A draft."}


def test_the_whole_book_read_is_saved_and_not_repeated(tmp_path, monkeypatch):
    _config(tmp_path)
    set_story("final", {1: "one.", 2: "two.", 3: "three."})
    calls = []

    def fake(prompt, **kw):
        calls.append(prompt)
        return "The arc holds."

    monkeypatch.setattr(editor, "generate_prose", fake)
    assert editor.final_read(STORY["final"]) == "The arc holds."
    assert editor.final_read(STORY["final"]) == "The arc holds."
    assert len(calls) == 1
    report = (tmp_path / "out" / "interim" / "final_read.md").read_text()
    assert "# Final read" in report and "The arc holds." in report


def test_the_whole_book_read_waits_for_every_chapter(tmp_path, monkeypatch):
    _config(tmp_path)
    set_story("final", {1: "one.", 2: "two."})
    calls = []
    monkeypatch.setattr(editor, "generate_prose",
                        lambda p, **k: calls.append(p) or "x")
    assert editor.final_read(STORY["final"]) is None
    assert calls == []


def test_the_whole_book_read_can_be_switched_off(tmp_path, monkeypatch):
    _config(tmp_path, book="  final_read: false\n")
    set_story("final", {1: "one.", 2: "two.", 3: "three."})
    calls = []
    monkeypatch.setattr(editor, "generate_prose",
                        lambda p, **k: calls.append(p) or "x")
    assert editor.final_read(STORY["final"]) is None
    assert calls == []


def test_a_long_book_is_read_in_parts_and_combined(tmp_path, monkeypatch):
    _config(tmp_path)
    set_story("final", {n: ("word " * 40) for n in (1, 2, 3)})
    monkeypatch.setattr(editor, "_final_read_budget", lambda: 300)
    calls = []

    def fake(prompt, **kw):
        calls.append(prompt)
        return "combined report" if "PART REPORTS" in prompt else "part report"

    monkeypatch.setattr(editor, "generate_prose", fake)
    assert editor.final_read(STORY["final"]) == "combined report"
    assert len(calls) == 4          # three parts, then the combination
    assert "PART REPORTS" in calls[-1]


def test_a_chapter_longer_than_the_budget_is_read_in_pieces(tmp_path,
                                                           monkeypatch):
    # a 3,000-word chapter on a 4k window: as one block every request
    # overflowed, and the failed read was paid for again on every run
    _config(tmp_path)
    set_story("chapters", [{"number": 1, "title": "Long"}])
    body = "\n\n".join("word " * 60 for _ in range(10))
    monkeypatch.setattr(editor, "_final_read_budget", lambda: 1000)
    chunks = editor._book_chunks([(1, "Long", body)])
    blocks = [block for chunk in chunks for _, _, block in chunk]
    assert len(chunks) > 1
    assert all(sum(len(b) for _, _, b in chunk) <= 1000 for chunk in chunks)
    assert "## Chapter 1: Long (continued)" in blocks[1]
    text = " ".join(b.split("\n\n", 1)[1] for b in blocks)
    assert text.split() == body.split()             # nothing dropped


def test_the_read_budget_fits_a_small_context_window(tmp_path):
    _config(tmp_path)
    editor.get_config()["llm"]["context_window"] = 4096
    assert editor._final_read_budget() < 4096 * 3.5 * 0.6


def test_the_first_review_reads_twice_and_merges(tmp_path, monkeypatch):
    # run 20261216-180247-123c: the re-reviews found 1-3 problems the first
    # review had missed in nearly every round
    draft = ("Mara walked to the gate at noon. The ferry left at six. "
             "Later the lamp was lit by Callum himself.")
    _config(tmp_path, "  review_checks: [continuity, outline]\n")
    a = {"type": "timeline", "description": 'At "The ferry left at six." '
         "the ferry is early.", "fix": "f"}
    same = {"type": "timeline", "description": 'Again "The ferry left at six" '
            "is wrong.", "fix": "f"}
    b = {"type": "continuity", "description": '"the lamp was lit by Callum '
         'himself" but he is dead.', "fix": "f"}
    gap = {"type": "outline_gap", "description": "The storm never comes.",
           "fix": "f"}
    replies = iter([{"verdict": "revise", "issues": [a, gap]},
                    {"verdict": "revise", "issues": [same, b, gap]}])
    calls = []
    monkeypatch.setattr(reviewer, "generate_with_wait",
                        lambda *x, **k: calls.append(1) or json.dumps(next(replies)))
    verdict, issues = reviewer.review_chapter(1, "T", draft)
    assert len(calls) == 2
    assert [i["type"] for i in issues] == ["timeline", "outline_gap", "continuity"]
    # a re-review reads once; an unreadable second read keeps the first
    replies = iter([{"verdict": "pass", "issues": []}])
    calls.clear()
    reviewer.review_chapter(1, "T", draft, prefix="rereview_r1")
    assert len(calls) == 1
    replies = iter([{"verdict": "revise", "issues": [a]}, "junk"])
    monkeypatch.setattr(reviewer, "generate_with_wait",
                        lambda *x, **k: (lambda r: r if isinstance(r, str)
                                         else json.dumps(r))(next(replies)))
    assert reviewer.review_chapter(1, "T", draft)[1] == [a]
