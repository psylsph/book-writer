"""Revisions as sentence edits (agents/editor.py, book.revision_mode): run
20261216-151951-c31f rejected the first rewrite of 7 of 8 chapters."""

import json

import pytest

from agents import editor
from shared.prompts import unfence
from shared.story import STORY
from tests.test_flows import TIMELINE_ISSUE, _editor, _words

TEXT = ("Rona went round at ten past ten. The rain came sideways off the "
        "water. “You’ll want the ledger,” he said. The rain came "
        "sideways off the water.")


@pytest.mark.parametrize("find, replace, expected", [
    ("Rona went round at ten past ten.", "Rona went round at half past eight.",
     "Rona went round at half past eight. The rain"),
    # quotes, dashes and spacing folded
    ('"You\'ll want   the ledger," he said.', '"You\'ll want the book," he said.',
     'water. "You\'ll want the book," he said. The'),
    # a cut
    ("Rona went round at ten past ten. ", "", "The rain came sideways"),
])
def test_an_edit_is_applied_where_its_text_is(find, replace, expected):
    text, applied, skipped = editor.apply_edits(TEXT, [{"find": find,
                                                        "replace": replace}])
    assert applied == 1 and skipped == []
    assert expected in text


@pytest.mark.parametrize("find, reason", [
    ("The rain came sideways off the water.", "more than once"),
    ("Rona went round at nine.", "not in the chapter"),
    ("ten past", "too short"),
])
def test_an_edit_that_cannot_be_placed_is_skipped(find, reason):
    text, applied, skipped = editor.apply_edits(TEXT, [{"find": find,
                                                        "replace": "X."}])
    assert text == TEXT and applied == 0 and reason in skipped[0][1]


def test_an_added_line_follows_its_sentence_and_junk_is_ignored():
    edits = ["junk", {"find": "Rona went round at ten past ten.",
                      "replace": "Rona went round at ten past ten. Fiona saw her go."}]
    text, applied, _ = editor.apply_edits(TEXT, edits)
    assert applied == 1 and "ten past ten. Fiona saw her go. The rain" in text


DRAFT = _words(60) + " Rona went round at ten past ten. " + _words(60, "beta")


def _replies(edits_reply, calls):
    def prose(prompt, **kwargs):
        if "You are correcting" in prompt:
            calls.append("edits")
            return edits_reply
        if "You are revising" in prompt:
            calls.append("rewrite")
            return _words(121, "rewritten")
        if "Copy-edit" in prompt:
            calls.append("polish")
            return unfence(prompt, "chapter")
        return "The whole book reads well."          # the final read
    return prose


def _review():
    replies = iter([("revise", [TIMELINE_ISSUE]), ("pass", [])])
    return lambda n, t, text, prefix="review": next(replies)


def test_a_revision_edits_only_the_sentences_it_names(tmp_path, monkeypatch):
    calls = []
    edits = json.dumps({"edits": [{"find": "Rona went round at ten past ten.",
                                   "replace": "Rona went round at half past eight."}]})
    out = _editor(monkeypatch, tmp_path, {1: DRAFT}, _replies(edits, calls),
                  reviewer=_review())
    editor.run_editor()
    assert calls == ["edits", "polish"]
    assert STORY["final"][1] == DRAFT.replace("ten past ten", "half past eight")
    diff = (out / "interim" / "diff_chapter_01.md").read_text()
    assert "round 1: 1 edit(s) applied" in diff


def test_edits_that_cannot_be_applied_fall_back_to_a_rewrite(tmp_path,
                                                             monkeypatch):
    calls = []
    edits = json.dumps({"edits": [{"find": "a sentence that is not there",
                                   "replace": "x"}]})
    out = _editor(monkeypatch, tmp_path, {1: DRAFT}, _replies(edits, calls),
                  reviewer=_review())
    editor.run_editor()
    assert calls == ["edits", "rewrite", "polish"]
    assert "rewritten" in STORY["final"][1]
    diff = (out / "interim" / "diff_chapter_01.md").read_text()
    assert "0 edit(s) applied, 1 skipped" in diff
    assert "rewrote the chapter instead" in diff


def test_rewrite_mode_and_length_findings_skip_the_edits(tmp_path, monkeypatch):
    calls = []
    _editor(monkeypatch, tmp_path, {1: DRAFT}, _replies("{}", calls),
            book="  revision_mode: rewrite\n", reviewer=_review())
    editor.run_editor()
    assert calls == ["rewrite", "polish"]

    calls.clear()                       # too short: a length finding
    _editor(monkeypatch, tmp_path, {1: _words(40)}, _replies("{}", calls))
    editor.run_editor()
    assert "edits" not in calls and "rewrite" in calls
