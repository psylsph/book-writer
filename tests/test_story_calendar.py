"""The story calendar: dates, times, ages and durations checked in code.
Cases from run 20261216-095752-d05f, where every one reached the book."""

import json

import pytest

from shared import story_calendar as sc
from shared.story_state import merge_states, render_story_facts

CH3 = ("Practical completion is on the 31st of August, the agent said. "
       "Maggie had kept these gardens for forty years. The letter went in "
       "the post at 8:10 that morning.")
CH5 = ("They would complete in October, Theo said. Maggie wiped her hands: "
       "\"Nine year I've been here.\" She had posted it at 9:10.")


@pytest.mark.parametrize("a, b", [
    ("the sale completes", "completion of the sale"),
    ("Maggie has worked at the estate", "how long Maggie has worked there"),
    ("Maggie's age", "Maggie's age"),
])
def test_same_subject(a, b):
    assert sc.same_subject(a, b)


@pytest.mark.parametrize("a, b", [
    ("Nell's train leaves", "Nell's train arrives"),
    ("the wedding", "the wedding day reception"),
    ("", "the sale"),
])
def test_different_subjects(a, b):
    assert not sc.same_subject(a, b)


@pytest.mark.parametrize("a, b, conflict", [
    ("31 August", "October", True),
    ("forty years", "nine year", True),
    ("8:10", "9:10", True),
    ("8:10 am", "8.10", False),
    ("7pm", "19:00", False),
    ("31 August", "the end of August", False),
    ("two weeks", "fourteen days", False),          # other unit: not compared
    ("forty-one years", "41 years", False),
    ("Saturday", "Sunday", True),
    ("1874", "1874", False),
    ("six o'clock", "6:00", False),
])
def test_values_conflict(a, b, conflict):
    assert sc.values_conflict(a, b) is conflict


def test_normalize_keeps_only_quoted_comparable_entries():
    raw = [
        {"subject": "completion of the sale", "value": "31 August",
         "quote": "Practical completion is on the 31st of August"},
        {"subject": "Maggie's years at the estate", "value": "forty years",
         "quote": "kept these gardens for forty years"},
        {"subject": "the auction", "value": "12 May",
         "quote": "the auction is on the 12th of May"},     # not in the text
        {"subject": "the summer", "value": "that summer", "quote": "summer"},
        {"subject": "", "value": "8:10"},
        "not a dict",
    ]
    out = sc.normalize_calendar(raw, CH3)
    assert [e["subject"] for e in out] == ["completion of the sale",
                                           "Maggie's years at the estate"]
    assert sc.normalize_calendar(None, CH3) == []


def _chronology():
    return {
        3: {"calendar": [
            {"subject": "completion of the sale", "value": "31 August",
             "quote": "Practical completion is on the 31st of August"},
            {"subject": "Maggie has worked at the estate",
             "value": "forty years", "quote": "kept these gardens for forty years"},
            {"subject": "when the letter was posted", "value": "8:10",
             "quote": "in the post at 8:10"}]},
        5: {"calendar": [
            {"subject": "the sale completes", "value": "October",
             "quote": "They would complete in October"},
            {"subject": "how long Maggie has worked there", "value": "nine year",
             "quote": "Nine year I've been here"},
            {"subject": "when the letter was posted", "value": "9:10",
             "quote": "posted it at 9:10"}]},
    }


def test_the_first_value_stated_stands():
    merged = sc.merge_calendar(_chronology())
    assert [(m["value"], m["chapter"]) for m in merged] == [
        ("31 August", 3), ("forty years", 3), ("8:10", 3)]
    assert sc.merge_calendar(_chronology(), upto=3) == []


def test_a_later_chapter_that_disagrees_is_a_finding():
    chronology = _chronology()
    before = merge_states(chronology, upto=5)["calendar"]
    findings = sc.check_calendar(5, CH5, chronology[5]["calendar"], before)
    assert [f["check"] for f in findings] == ["calendar"] * 3
    assert "Ch3 said 31 August" in findings[0]["detail"]
    assert "Ch3 said forty years" in findings[1]["detail"]
    assert "Ch3 said 8:10" in findings[2]["detail"]


def test_a_revision_that_fixes_the_value_clears_the_finding():
    chronology = _chronology()
    before = merge_states(chronology, upto=5)["calendar"]
    fixed = CH5.replace("in October", "on the 31st").replace(
        "Nine year", "Forty year").replace("9:10", "8:10")
    assert sc.check_calendar(5, fixed, chronology[5]["calendar"], before) == []


def test_the_writer_is_told_the_calendar():
    facts = render_story_facts(merge_states(_chronology(), upto=5))
    assert "Calendar (dates, times, ages and durations already stated" in facts
    assert "completion of the sale: 31 August (Ch3)" in facts


def test_the_extractor_records_the_calendar(tmp_path, monkeypatch):
    from agents import writer
    from shared.llm_client import load_config
    from shared.story import reset_story
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path}"\n'
                    "book:\n  extraction_checks: false\n")
    load_config(path)
    reset_story()
    asked = []

    def fake(prompt, **kwargs):
        asked.append(prompt)
        return json.dumps({"summary": "s", "present": [], "events": [],
                           "calendar": _chronology()[5]["calendar"] + [
                               {"subject": "the move", "value": "3 June",
                                "quote": "invented"}]})
    monkeypatch.setattr(writer, "generate_with_wait", fake)
    _, state = writer._summarize_and_extract(5, "T", CH5)
    assert '"calendar": [{"subject"' in asked[0]
    assert [e["value"] for e in state["calendar"]] == [
        "October", "nine year", "9:10"]


def test_the_editor_sends_a_calendar_conflict_to_the_reviser(tmp_path,
                                                           monkeypatch):
    from agents import editor
    from shared.llm_client import load_config
    from shared.prompts import unfence
    from shared.story import STORY, reset_story, set_story
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path / "out"}"\n'
                    "book:\n  words_per_chapter: 130\n  final_read: false\n"
                    "  revision_rounds: 1\n  extra_length_rounds: 0\n"
                    "agents:\n  reviewer:\n    enabled: false\n")
    load_config(path)
    reset_story()
    chronology = _chronology()
    set_story("chapters", [{"number": n, "title": f"Ch{n}", "summary": "s",
                            "part": ""} for n in (3, 5)])
    set_story("bible", {"title": "T", "characters": [], "constraints": []})
    set_story("title", "T")
    set_story("drafts", {3: (CH3 + " ") * 6, 5: (CH5 + " ") * 6})
    set_story("final", {3: (CH3 + " ") * 6})
    set_story("chronology", chronology)
    asked = []

    def prose(prompt, **kwargs):
        if "You are revising" in prompt:
            asked.append(prompt)
            return (CH5.replace("in October", "on the 31st")
                    .replace("Nine year", "Forty year")
                    .replace("9:10", "8:10") + " ") * 6
        return unfence(prompt, "chapter")
    monkeypatch.setattr(editor, "generate_prose", prose)
    editor.run_editor(only=5)
    assert asked and asked[0].count("[lint] \"") >= 3
    assert "Ch3 said 31 August" in asked[0]
    assert "on the 31st" in STORY["final"][5]


# ---- the clock within one chapter (run 20261216-130323-cc83, chapter 1)

@pytest.mark.parametrize("time, minutes, explicit", [
    ("7 pm", 19 * 60, True),
    ("ten o'clock", 10 * 60, False),
    ("21:40", 21 * 60 + 40, True),
    ("half past six", 6 * 60 + 30, False),
    ("quarter to ten in the evening", 21 * 60 + 45, True),
    ("nearly ten", 10 * 60, False),
    ("midnight", 0, True),
    ("8.15 pm", 20 * 60 + 15, True),
])
def test_times_of_day_are_read(time, minutes, explicit):
    assert sc._minutes(time) == (minutes, explicit)


@pytest.mark.parametrize("time", ["the 3rd", "that evening", "", "7:10 and 9:10"])
def test_what_is_not_one_time_of_day_is_not_read(time):
    assert sc._minutes(time) is None


CLOCK = ("The kitchen clock said seven when she came in. They ate. By half "
         "past nine the lamp was lit. At six the bell went for the check.")


def _clock(*items):
    return [{"time": t, "day": d, "quote": q} for t, d, q in items]


def test_normalize_clock_keeps_only_quoted_times():
    raw = [{"time": "7", "day": 1, "quote": "The kitchen clock said seven"},
           {"time": "9:30", "quote": "invented words"},
           {"time": "that evening", "quote": "They ate."},
           {"time": "six", "day": "x", "quote": "At six the bell went"},
           "junk"]
    assert sc.normalize_clock(raw, CLOCK) == _clock(
        ("7", 1, "The kitchen clock said seven"),
        ("six", 1, "At six the bell went"))
    assert sc.normalize_clock(None, CLOCK) == []


def test_a_clock_that_runs_backwards_is_a_finding():
    entries = _clock(("six", 1, "At six the bell went"),
                     ("seven", 1, "The kitchen clock said seven"),
                     ("half past nine", 1, "By half past nine the lamp"))
    findings = sc.check_clock(CLOCK, entries)       # text order, not list order
    assert [f["check"] for f in findings] == ["clock"]
    assert '"By half past nine the lamp"' in findings[0]["detail"]
    assert '"At six the bell went"' in findings[0]["detail"]


@pytest.mark.parametrize("entries", [
    # forwards
    _clock(("seven", 1, "The kitchen clock said seven"),
           ("half past nine", 1, "By half past nine the lamp")),
    # the next day
    _clock(("half past nine", 1, "By half past nine the lamp"),
           ("six", 2, "At six the bell went")),
    # 23:00 then 01:00 is past midnight, not six hours back... nor 22 hours
    _clock(("23:00", 1, "The kitchen clock said seven"),
           ("01:00", 1, "At six the bell went")),
    # a quote revised away
    _clock(("half past nine", 1, "By half past nine the lamp"),
           ("six", 1, "gone from the text")),
])
def test_a_clock_that_runs_forwards_is_not(entries):
    assert sc.check_clock(CLOCK, entries) == []


def test_one_chapter_giving_one_subject_two_values_is_a_finding():
    text = ("High water is at nine tonight, he said. Later she checked: high "
            "water was at eleven.")
    entries = [{"subject": "high water tonight", "value": "9:00",
                "quote": "High water is at nine tonight"},
               {"subject": "high water tonight", "value": "11:00",
                "quote": "high water was at eleven"}]
    findings = sc.check_calendar_within(entries, text)
    assert len(findings) == 1 and "9:00" in findings[0]["detail"]
    assert sc.check_calendar_within(entries[:1], text) == []
    assert sc.check_calendar_within(entries, "High water is at nine tonight") == []


def test_the_extractor_records_the_clock(tmp_path, monkeypatch):
    from agents import writer
    from shared.llm_client import load_config
    from shared.story import reset_story
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path}"\n'
                    "book:\n  extraction_checks: false\n")
    load_config(path)
    reset_story()
    asked = []

    def fake(prompt, **kwargs):
        asked.append(prompt)
        return json.dumps({"summary": "s", "present": [], "events": [],
                           "clock": [{"time": "seven", "day": 1,
                                      "quote": "The kitchen clock said seven"},
                                     {"time": "8", "quote": "not there"}]})
    monkeypatch.setattr(writer, "generate_with_wait", fake)
    _, state = writer._summarize_and_extract(1, "T", CLOCK)
    assert '"clock": [{"time"' in asked[0]
    json.loads(asked[0].split("return ONLY JSON (no fences):\n")[1]
               .split("\nRules:")[0]
               .replace("[numbers from OPEN SET-UPS]", "[]"))
    assert state["clock"] == _clock(("seven", 1, "The kitchen clock said seven"))


def test_the_editor_sends_a_backwards_clock_to_the_reviser(tmp_path,
                                                          monkeypatch):
    from agents import editor
    from shared.llm_client import load_config
    from shared.prompts import unfence
    from shared.story import STORY, reset_story, set_story
    path = tmp_path / "config.yaml"
    path.write_text(f'output:\n  directory: "{tmp_path / "out"}"\n'
                    "book:\n  words_per_chapter: 130\n  final_read: false\n"
                    "  revision_rounds: 1\n  extra_length_rounds: 0\n"
                    "agents:\n  reviewer:\n    enabled: false\n")
    load_config(path)
    reset_story()
    filler = " ".join(["The wind kept on at the glass."] * 20)
    draft = CLOCK + " " + filler
    set_story("chapters", [{"number": 1, "title": "C1", "summary": "s",
                            "part": ""}])
    set_story("bible", {"title": "T", "characters": [], "constraints": []})
    set_story("title", "T")
    set_story("drafts", {1: draft})
    set_story("chronology", {1: {"clock": _clock(
        ("half past nine", 1, "By half past nine the lamp"),
        ("six", 1, "At six the bell went"))}})
    asked = []

    def prose(prompt, **kwargs):
        if "You are revising" in prompt:
            asked.append(prompt)
            return draft.replace("At six the bell", "At ten the bell")
        return unfence(prompt, "chapter")
    monkeypatch.setattr(editor, "generate_prose", prose)
    editor.run_editor(only=1)
    assert asked and "[lint] the clock runs backwards" in asked[0]
    assert "At ten the bell" in STORY["final"][1]
