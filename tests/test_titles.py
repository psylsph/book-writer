"""Chapter titles must read as headings, not as the planner's notes."""

import json

from agents import planner
from shared import titles


# ------------------------------------------------------------------ the rules

def test_a_usable_title_passes():
    for good in ("The Making-Do", "Under the Laminate", "Sign-Off",
                 "Cold Water", "What the Wallplate Held"):
        assert titles.problems(good) == "", good


def test_working_notes_are_not_titles():
    # verbatim from a real run, where each became a printed chapter heading
    assert titles.problems("runs to two movements only")
    assert titles.problems("shape settled")      # caught alone, not only as a repeat
    assert titles.problems("Shape Settled") == ""
    assert titles.problems(
        "runs Stuart's survey section followed by a short Kirsty-POV closing "
        "movement appended at its end; no third chapter")
    assert titles.problems("[title TBC]")
    assert titles.problems("") == "empty"


def test_ordinary_words_do_not_reject_a_real_title():
    # "plot", "word", "beat", "movement" are English before they are planning
    for good in ("The Gunpowder Plot", "The Last Word", "Words Unspoken",
                 "Heart Beat", "The Movement", "Returns Home Again Tonight",
                 "1984", "'Twas the Night", "iPhone Summer", "eBay Lot 42"):
        assert titles.problems(good) == "", good
    assert titles.problems("shape settled") == "not capitalised like a heading"


def test_counted_structure_and_planning_markers_are_caught():
    for bad in ("Two Movements Only", "The Survey in 3 Beats", "2,000 Words",
                "Kirsty POV", "Chapter Synopsis"):
        assert titles.problems(bad), bad


def test_a_repeated_title_is_caught():
    assert titles.problems("Sign-Off", {"sign-off"}) == \
        "duplicate of an earlier chapter"


def test_a_title_is_printed_without_markup():
    assert titles.scrub('  **"Cold Water"**  ') == "Cold Water"
    assert titles.scrub("# The Loft.") == "The Loft"


def test_a_plain_heading_is_always_available():
    assert titles.plain(7) == "Chapter 7"


# --------------------------------------------------------------- the planner

def _chapters(*pairs):
    return [{"number": n, "title": title, "summary": f"chapter {n}"}
            for n, title in enumerate(pairs, 1)]


def test_unusable_titles_are_replaced_before_drafting(monkeypatch):
    asked = []

    def fake(prompt, **kwargs):
        asked.append({"prompt": prompt, **kwargs})
        return json.dumps({"1": "Cold Water"})

    monkeypatch.setattr(planner, "generate_with_wait", fake)
    got = planner._repair_titles([
        {"number": 1, "title": "runs to two movements only", "summary": "a"},
        {"number": 2, "title": "[title TBC]", "summary": "b"},
        {"number": 3, "title": "Sign-Off", "summary": "c"},
    ])
    assert [c["title"] for c in got] == ["Cold Water", "Chapter 2", "Sign-Off"]
    assert len(asked) == 1                      # one call for both bad titles
    assert asked[0].get("json_mode") is True


def test_a_failed_repair_leaves_a_plain_heading(monkeypatch, capsys):
    def broken(prompt, **kwargs):
        raise RuntimeError("no route")

    monkeypatch.setattr(planner, "generate_with_wait", broken)
    got = planner._repair_titles(_chapters("[title TBC]", "Good Title"))
    assert [c["title"] for c in got] == ["Chapter 1", "Good Title"]
    assert "plain heading kept" in capsys.readouterr().out


def test_a_good_outline_costs_no_extra_call(monkeypatch):
    def fail(prompt, **kwargs):
        raise AssertionError("no call should be made")

    monkeypatch.setattr(planner, "generate_with_wait", fail)
    got = planner._repair_titles(_chapters("Cold Water", "The Loft"))
    assert [c["title"] for c in got] == ["Cold Water", "The Loft"]


def test_the_authors_own_outline_titles_are_never_rewritten(monkeypatch):
    def fail(prompt, **kwargs):
        raise AssertionError("an author's title must not be sent for repair")

    monkeypatch.setattr(planner, "generate_with_wait", fail)
    chapters = _chapters("the plot, in two movements", "Cold Water")
    keep = {(1, "the plot, in two movements")}
    got = planner._repair_titles(chapters, keep=keep)
    assert got[0]["title"] == "the plot, in two movements"


def test_a_generated_title_repeating_the_authors_is_caught(monkeypatch):
    monkeypatch.setattr(planner, "generate_with_wait",
                        lambda prompt, **kw: json.dumps({"2": "The Loft"}))
    got = planner._repair_titles(_chapters("Cold Water", "Cold Water"),
                                 keep={(1, "Cold Water")})
    assert [c["title"] for c in got] == ["Cold Water", "The Loft"]
