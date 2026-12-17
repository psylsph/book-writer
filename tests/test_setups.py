"""Set-ups and pay-offs (shared/setups.py): run 20261216-130323-cc83's
whole-book read found five planted details the book never used."""

import json

from shared import setups

CH3 = ("The ink was pencil, burnished. It would lift with a damp cloth if "
       "anybody thought to try. The padlock on the shed was new.")
CH7 = "Ewan wet his thumb and drew it across the figure; nothing came away."


def _chronology():
    return {
        3: {"setups": [{"item": "the damp cloth test",
                        "quote": "It would lift with a damp cloth"},
                       {"item": "the new padlock",
                        "quote": "The padlock on the shed was new."}]},
        5: {"setups": [], "payoffs": []},
        7: {"setups": [], "payoffs": [{"item": "the damp cloth test",
                                       "chapter": 3}]},
    }


def test_setups_need_their_quote_in_the_chapter():
    raw = [{"item": "the damp cloth test",
            "quote": "It would  lift with a DAMP cloth"},
           {"item": "a letter", "quote": "never written"},
           {"item": "", "quote": "The padlock"},
           "junk",
           {"item": "the padlock", "quote": "The padlock on the shed"},
           {"item": "the ink", "quote": "The ink was pencil"}]
    assert setups.normalize_setups(raw, CH3) == [
        {"item": "the damp cloth test", "quote": "It would lift with a DAMP cloth"},
        {"item": "the padlock", "quote": "The padlock on the shed"},
        {"item": "the ink", "quote": "The ink was pencil"}]
    assert setups.normalize_setups(None, CH3) == []


def test_payoffs_are_read_by_number_only():
    waiting = setups.open_setups(_chronology(), upto=5)
    assert setups.normalize_payoffs([1, "2", 2, 9, 0, "the padlock", None],
                                    waiting) == [
        {"item": "the damp cloth test", "chapter": 3},
        {"item": "the new padlock", "chapter": 3}]
    assert setups.normalize_payoffs("1", waiting) == []


def test_a_setup_stays_open_until_a_chapter_uses_it():
    def items(upto):
        return [s["item"] for s in setups.open_setups(_chronology(), upto)]
    assert items(3) == []
    assert items(5) == ["the damp cloth test", "the new padlock"]
    assert items(None) == ["the new padlock"]


def test_only_the_last_chapters_hear_about_open_setups():
    assert [n for n in range(1, 9) if setups.is_late(n, 8)] == [6, 7, 8]
    assert [n for n in range(1, 4) if setups.is_late(n, 3)] == [2, 3]
    waiting = setups.open_setups(_chronology(), upto=6)
    assert setups.render_open(waiting, 4, 8) == ""
    note = setups.render_open(waiting, 6, 8)
    assert note.startswith("SET-UPS STILL WAITING")
    assert '"It would lift with a damp cloth"' in note
    assert "last chapter" in setups.render_open(waiting, 8, 8)
    assert setups.render_open([], 8, 8) == ""


def _config(tmp_path, extra=""):
    from shared.llm_client import load_config
    from shared.story import reset_story
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path / "out"}"\n'
                    f"book:\n  extraction_checks: false\n{extra}")
    load_config(path)
    reset_story()


def test_the_extractor_is_shown_the_open_setups(tmp_path, monkeypatch):
    from agents import writer
    from shared.story import set_story
    _config(tmp_path)
    set_story("chronology", _chronology())
    asked = []

    def fake(prompt, **kwargs):
        asked.append(prompt)
        return json.dumps({"summary": "s", "present": [], "events": [],
                           "setups": [], "payoffs": [2]})
    monkeypatch.setattr(writer, "generate_with_wait", fake)
    _, state = writer._summarize_and_extract(5, "T", CH7)
    assert "OPEN SET-UPS:\n1. the damp cloth test (Ch3)\n2. the new padlock (Ch3)" \
        in asked[0]
    template = (asked[0].split("return ONLY JSON (no fences):\n")[1]
                .split("\nRules:")[0]
                .replace("[numbers from OPEN SET-UPS]", "[]"))
    json.loads(template)
    assert state["payoffs"] == [{"item": "the new padlock", "chapter": 3}]
    assert state["setups"] == []


def test_the_first_chapter_has_no_payoff_field(tmp_path, monkeypatch):
    from agents import writer
    _config(tmp_path)
    asked = []
    monkeypatch.setattr(writer, "generate_with_wait",
                        lambda prompt, **k: asked.append(prompt) or json.dumps(
                            {"summary": "s", "present": [], "events": [],
                             "setups": [{"item": "the padlock",
                                         "quote": "The padlock on the shed"}]}))
    _, state = writer._summarize_and_extract(3, "T", CH3)
    assert "payoffs" not in asked[0] and "OPEN SET-UPS" not in asked[0]
    assert state["setups"] == [{"item": "the padlock",
                                "quote": "The padlock on the shed"}]
    assert state["payoffs"] == []


def test_a_late_chapter_prompt_lists_what_is_waiting(tmp_path):
    from agents import writer
    from shared.llm_client import get_config
    _config(tmp_path)
    chapters = [{"number": n, "title": f"C{n}", "summary": "s"}
                for n in range(1, 9)]
    common = dict(title="T", bible={"characters": []}, research={},
                  drafts={}, summaries={}, chronology=_chronology(),
                  cfg=get_config(), window=8, min_words=10, max_words=20)
    late = writer._chapter_prompt(chapters[7], chapters, **common)
    early = writer._chapter_prompt(chapters[3], chapters, **common)
    assert "SET-UPS STILL WAITING for a pay-off: the new padlock" in late
    assert "SET-UPS STILL WAITING" not in early


def test_the_lint_report_lists_setups_never_used(tmp_path):
    from agents import editor
    from shared.story import set_story
    _config(tmp_path)
    chronology = _chronology()
    chronology[8] = {"setups": [{"item": "the ferry", "quote": "x"}]}
    set_story("chronology", chronology)
    set_story("chapters", [{"number": n, "title": f"C{n}"} for n in (3, 7, 8)])
    set_story("bible", {"characters": [], "constraints": []})
    editor._write_lint_report({3: CH3, 7: CH7, 8: "The end came."})
    report = (tmp_path / "out" / "interim" / "lint_report.md").read_text()
    assert "## Set-ups never paid off" in report
    assert 'Ch3: the new padlock ("The padlock on the shed was new.")' in report
    assert "damp cloth" not in report.split("## Findings")[0].split(
        "never paid off")[1]
    assert "the ferry" not in report     # the last chapter's own are its ending


def test_the_chapter_prompt_carries_the_story_days(tmp_path):
    # run 20261216-203504-61f7 set two chapters on "Wednesday" two days
    # apart: the writer is now told which day each chapter opened on
    from agents import writer
    from shared.llm_client import get_config
    _config(tmp_path)
    chapters = [{"number": n, "title": f"C{n}", "summary": "s"}
                for n in range(1, 4)]
    chronology = {1: {"story_day": {"after_previous": None,
                                    "weekday": "Wednesday",
                                    "quote": "It was Wednesday"}},
                  2: {"story_day": {"after_previous": 1}}}
    prompt = writer._chapter_prompt(
        chapters[2], chapters, title="T", bible={"characters": []},
        research={}, drafts={}, summaries={}, chronology=chronology,
        cfg=get_config(), window=8, min_words=10, max_words=20)
    assert "Ch1 day 1, Wednesday; Ch2 day 2" in prompt
