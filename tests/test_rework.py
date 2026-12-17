"""Reworking one chapter on request (agents/rework.py; main.py --rework; the
MCP rework_chapter tool): "rework scene 2 so ..." on a written chapter."""

import json

import pytest

from agents import rework
from shared.llm_client import AbortRun
from shared.story import STORY, set_story
from tests.test_agents import _config, _words

CHAPTER = _words(200, prefix="gamma")
REWORKED = _words(190, prefix="delta")


def _book(final=True):
    set_story("chapters", [
        {"number": n, "title": t, "summary": f"{t} happens."}
        for n, t in ((1, "Gate"), (2, "Hall"), (3, "Roof"))])
    set_story("bible", {"title": "T", "characters": []})
    set_story("title", "T")
    bodies = {1: "Ch one ends at the gate.", 2: CHAPTER,
              3: "Ch three opens on the roof."}
    set_story("drafts", dict(bodies))
    set_story("final", dict(bodies) if final else {})


@pytest.fixture
def llm(monkeypatch):
    calls = []
    reply = {"text": REWORKED}

    def prose(prompt, **kwargs):
        calls.append((prompt, kwargs))
        if isinstance(reply["text"], Exception):
            raise reply["text"]
        return reply["text"]

    monkeypatch.setattr(rework, "generate_prose", prose)
    refreshed = []
    monkeypatch.setattr(rework, "refresh_state", refreshed.append)
    return calls, reply, refreshed


def test_a_rework_replaces_the_chapter_and_keeps_the_old_one(tmp_path, llm):
    out = _config(tmp_path)
    _book()
    calls, _, refreshed = llm
    assert rework.rework_chapter(2, "rework scene 2 so it rains") == 0
    assert STORY["final"][2] == REWORKED
    prompt, kwargs = calls[0]
    assert "rework scene 2 so it rains" in prompt and CHAPTER in prompt
    # its place in the book: outline, the neighbours' ending and opening
    assert "Hall happens." in prompt
    assert "Ch one ends at the gate." in prompt
    assert "Ch three opens on the roof." in prompt
    assert kwargs["agent"] == "editor"
    assert refreshed == [2]                    # later chapters build on it
    interim = out / "interim"
    assert REWORKED in (interim / "rework_chapter_02.md").read_text()
    before = list(interim.glob("before_rework_chapter_02_*.md"))
    assert len(before) == 1 and CHAPTER in before[0].read_text()
    saved = json.loads((out / "state" / "final.json").read_text())
    assert saved["2"] == REWORKED
    assert REWORKED in (out / "chapters" / "chapter_02.md").read_text()
    assert REWORKED in (out / "draft.md").read_text()      # the book


def test_a_preview_changes_nothing(tmp_path, llm):
    out = _config(tmp_path)
    _book()
    assert rework.rework_chapter(2, "x", apply=False) == 0
    assert STORY["final"][2] == CHAPTER
    assert REWORKED in (out / "interim" / "rework_chapter_02.md").read_text()
    assert llm[2] == []


def test_the_given_text_is_reworked_instead_of_the_saved_one(tmp_path, llm):
    _config(tmp_path)
    _book()
    mine = "## Chapter 2: Hall\n\n" + _words(200, prefix="mine")
    rework.rework_chapter(2, "x", text=mine)
    prompt = llm[0][0][0]
    assert _words(200, prefix="mine") in prompt and CHAPTER not in prompt
    assert "## Chapter 2" not in prompt        # our heading, not the model's


def test_a_drafted_but_unedited_chapter_is_reworked_in_drafts(tmp_path, llm):
    _config(tmp_path)
    _book(final=False)
    assert rework.rework_chapter(2, "x") == 0
    assert STORY["drafts"][2] == REWORKED and STORY["final"] == {}


@pytest.mark.parametrize("reply", [_words(30, prefix="delta"),
                                   CHAPTER + " unremarkableRE"])
def test_a_reply_that_is_not_the_chapter_is_refused_but_saved(tmp_path, llm,
                                                             reply):
    out = _config(tmp_path)
    _book()
    llm[1]["text"] = reply
    assert rework.rework_chapter(2, "x") == 1
    assert STORY["final"][2] == CHAPTER
    assert (out / "interim" / "rework_chapter_02.md").exists()


def test_a_failed_call_changes_nothing_and_an_outage_aborts(tmp_path, llm):
    _config(tmp_path)
    _book()
    llm[1]["text"] = RuntimeError("bad reply")
    assert rework.rework_chapter(2, "x") == 1
    assert STORY["final"][2] == CHAPTER
    llm[1]["text"] = AbortRun("down")
    with pytest.raises(AbortRun):
        rework.rework_chapter(2, "x")


def test_a_chapter_that_does_not_exist_is_an_error(tmp_path, llm):
    _config(tmp_path)
    _book()
    assert rework.rework_chapter(9, "x") == 2
    set_story("final", {})
    set_story("drafts", {})
    assert rework.rework_chapter(2, "x") == 2          # not written yet
    assert llm[0] == []


def test_the_request_file_is_checked(tmp_path):
    path = tmp_path / "rework.json"
    path.write_text(json.dumps({"instruction": " make it rain ",
                                "text": "", "apply": False}))
    assert rework.load_request(path) == {"instruction": "make it rain",
                                         "text": None, "apply": False}
    path.write_text(json.dumps({"instruction": ""}))
    with pytest.raises(ValueError):
        rework.load_request(path)


def test_the_cli_needs_an_instruction(tmp_path, monkeypatch, capsys):
    import main
    out = _config(tmp_path)
    (out / "state").mkdir(parents=True)
    (out / "state" / "chapters.json").write_text("[]")
    monkeypatch.setattr(main, "has_resume", lambda: True)
    monkeypatch.setattr("sys.argv", ["main.py", "--config",
                                     str(tmp_path / "config.yaml"),
                                     "--rework", "2"])
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert "--instruction" in str(stop.value.code)


# ------------------------------- acting on the whole-book report (strict)

def test_strict_refuses_a_truncating_or_inventing_reply(tmp_path, llm):
    _config(tmp_path)
    _book()
    _, reply, _ = llm
    reply["text"] = _words(90, prefix="delta")   # 200 -> 90 (min 80): allowed
    assert rework.rework_chapter(2, "trim the middle", strict=True) == 0
    _book()
    reply["text"] = _words(60, prefix="delta")             # under the minimum
    assert rework.rework_chapter(2, "trim the middle", strict=True) == 1
    reply["text"] = REWORKED + " Then Bartholomew Quince arrived."
    assert rework.rework_chapter(2, "add an arrival", strict=True) == 1
    assert STORY["final"][2] == CHAPTER
    # not strict (the author's own request): both are allowed
    assert rework.rework_chapter(2, "add an arrival") == 0


def _report_book(tmp_path, fixes, monkeypatch):
    from agents import editor
    _config(tmp_path, book="  final_read_fixes: 2\n")
    _book()
    set_story("final_read", {"chapters": [1, 2, 3], "report": "Ch2 repeats."})
    asked = []

    def plan(prompt, **kwargs):
        asked.append(kwargs)
        return json.dumps({"fixes": fixes})
    monkeypatch.setattr(editor, "generate_with_wait", plan)
    return editor, asked


def test_the_report_becomes_strict_chapter_reworks(tmp_path, llm, monkeypatch):
    editor, asked = _report_book(tmp_path, [
        {"chapter": 2, "finding": "a repeated beat",
         "instruction": "Cut the second walk to the gate in chapter 2."},
        {"chapter": 2, "instruction": "Another change to chapter two here."},
        {"chapter": 9, "instruction": "A chapter the book does not have."},
        {"chapter": 3, "instruction": "short"}], monkeypatch)
    fixes = editor.act_on_final_read(STORY["final"])
    assert asked[0]["json_mode"] is True and asked[0]["agent"] == "editor"
    # two findings for chapter 2 are one rework with both instructions (two
    # runs asked for 2 fixes and got 1: the second was in the same chapter)
    assert [(f["chapter"], f["status"]) for f in fixes] == [(2, "applied")]
    assert fixes[0]["instruction"] == ("Cut the second walk to the gate in "
                                       "chapter 2. Also: Another change to "
                                       "chapter two here.")
    assert "Also: Another change" in llm[0][-1][0]
    assert STORY["final"][2] == REWORKED
    saved = json.loads((tmp_path / "out" / "state" / "final_read.json")
                       .read_text())
    assert saved["fixes"][0]["status"] == "applied"
    assert "Cut the second walk" in (tmp_path / "out" / "interim"
                                     / "final_read_fixes.md").read_text()
    # resumed: nothing is planned or applied again
    calls = len(llm[0])
    assert editor.act_on_final_read(STORY["final"]) == fixes
    assert len(asked) == 1 and len(llm[0]) == calls


def test_the_limit_counts_findings_not_chapters(tmp_path, llm, monkeypatch):
    editor, _ = _report_book(tmp_path, [
        {"chapter": 3, "instruction": "Make the torch Fiona's in chapter 3."},
        {"chapter": 3, "instruction": "Make the torch Fiona's in chapter 3."},
        {"chapter": 1, "instruction": "Drop the second visit in chapter 1."},
        {"chapter": 2, "instruction": "A third finding over the limit."}],
        monkeypatch)
    fixes = editor.plan_final_fixes("report", editor._in_book_order(
        STORY["final"]), 2)
    # the repeated instruction is not counted twice; the limit is 2 findings
    assert [(f["chapter"], f["instruction"]) for f in fixes] == [
        (3, "Make the torch Fiona's in chapter 3."),
        (1, "Drop the second visit in chapter 1.")]
    assert "two\nfixes may be in the same chapter" in editor._fix_plan_prompt(
        "r", [(1, "One", "")], 2)


def test_report_only_when_set_to_0(tmp_path, llm, monkeypatch):
    editor, asked = _report_book(tmp_path, [], monkeypatch)
    _config(tmp_path, book="  final_read_fixes: 0\n")
    set_story("final_read", {"chapters": [1, 2, 3], "report": "Ch2 repeats."})
    assert editor.act_on_final_read(STORY["final"]) == []
    assert asked == [] and llm[0] == []


def test_a_refused_fix_keeps_the_chapter(tmp_path, llm, monkeypatch):
    editor, _ = _report_book(tmp_path, [
        {"chapter": 2, "instruction": "Rewrite chapter 2's ending entirely."}],
        monkeypatch)
    llm[1]["text"] = _words(50, prefix="delta")
    fixes = editor.act_on_final_read(STORY["final"])
    assert fixes[0]["status"] == "not used" and STORY["final"][2] == CHAPTER


def test_two_fixes_by_default(tmp_path, llm, monkeypatch):
    # three test mysteries applied only right fixes: now on by default
    editor, asked = _report_book(tmp_path, [], monkeypatch)
    _config(tmp_path)
    set_story("final_read", {"chapters": [1, 2, 3], "report": "Ch2 repeats."})
    editor.act_on_final_read(STORY["final"])
    assert len(asked) == 1                    # the fixes were planned
