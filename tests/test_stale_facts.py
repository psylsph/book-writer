"""What a rework leaves out of date (shared/stale_facts.py, agents/rework.py).
Run 20261216-130323-cc83: the author cut the island to six people in chapter
1, and "two hundred and forty people" came back in chapter 4 from the bible's
voice sample."""

import json

import pytest

from agents import rework
from shared import stale_facts as sf
from shared.story import STORY, set_story
from tests.test_agents import _config, _words

OLD = ("He was thirty-eight, one policeman for two hundred and forty people, "
       "and he had the local manner of a man who had stopped resenting it. "
       "The crossing took eighteen hours. Three gulls sat on the rail.")
NEW = ("He was thirty-eight, one policeman for an island that had shrunk to "
       "six for the winter, and he had the local manner of a man who had "
       "stopped resenting it. The crossing took twelve hours.")


@pytest.mark.parametrize("text, facts", [
    ("two hundred and forty people", [(240, "people")]),
    ("a crowd of 1,200 visitors", [(1200, "visito")]),
    ("forty-two years", [(42, "year")]),
    ("three more boats", [(3, "boat")]),
    ("one of the keepers", [(1, "keeper")]),
    ("at six past ten", []),
    ("at ten past ten last night", []),
    ("Half eight, maybe a bit after.", []),
    ("two quietly", []),
    ("two of them", []),
    ("six for the winter", []),
])
def test_number_facts(text, facts):
    assert [(v, n) for v, n, _ in sf.number_facts(text)] == facts


def test_a_count_changed_or_reworded_away_is_a_change():
    changes = sf.changed_facts(OLD, NEW)
    assert (240, "people", []) in changes          # the sentence was reworded
    assert (18, "hour", [12]) in changes           # the noun counted again
    # the gulls' sentence was cut whole: not a change of fact
    assert not any(noun == "gull" for _, noun, _ in changes)
    assert sf.changed_facts(OLD, OLD) == []


def test_stale_sentences_and_their_removal():
    changes = sf.changed_facts(OLD, NEW)
    voice = ("One policeman, two hundred and forty people, and a tide that "
             "keeps its own appointments. I'll want it in order.")
    stale = sf.stale_sentences(voice, changes)
    assert [s for s, _, _ in stale] == [
        "One policeman, two hundred and forty people, and a tide that keeps "
        "its own appointments."]
    assert sf.remove_sentences(voice, [s for s, _, _ in stale]) == \
        "I'll want it in order."
    assert sf.stale_sentences("Six people stayed.", changes) == []


def _book():
    set_story("chapters", [{"number": n, "title": f"C{n}", "summary": "s"}
                           for n in (1, 2, 3, 4)])
    set_story("bible", {
        "title": "T", "world": "An island of two hundred and forty people.",
        "characters": [{"name": "Ewan", "voice": "One policeman, two hundred "
                        "and forty people. I'll want it in order."},
                       {"name": "Rona", "voice": "A map is a promise."}]})
    set_story("title", "T")
    chapter_one = OLD + " " + _words(150)
    set_story("drafts", {1: chapter_one, 2: "Two hundred and forty people "
                         "watched. " + _words(50)})
    set_story("final", {})
    set_story("research", {1: "brief one", 2: "Some two hundred and forty "
                           "people live here. Tide at six.",
                           3: "Beat one. About two hundred and forty people "
                           "come to the funeral. Beat two."})
    return chapter_one


def test_a_rework_clears_the_old_figure_where_later_prompts_get_it(
        tmp_path, monkeypatch):
    out = _config(tmp_path)
    chapter_one = _book()
    monkeypatch.setattr(rework, "generate_prose",
                        lambda prompt, **k: NEW + " " + _words(150))
    monkeypatch.setattr(rework, "refresh_state", lambda n: None)
    assert rework.rework_chapter(1, "six people for the winter") == 0
    assert STORY["drafts"][1] != chapter_one
    bible = STORY["bible"]
    # a voice sample is not canon: the stale sentence goes
    assert bible["characters"][0]["voice"] == "I'll want it in order."
    assert bible["characters"][1]["voice"] == "A map is a promise."
    # ...but the bible's own text is reported, not rewritten
    assert bible["world"] == "An island of two hundred and forty people."
    # the brief of a chapter not yet written loses the sentence; a written
    # chapter's brief is reported
    assert STORY["research"][3] == "Beat one. Beat two."
    assert "two hundred and forty" in STORY["research"][2]
    state = out / "state"
    assert json.loads((state / "bible.json").read_text())["characters"][0][
        "voice"] == "I'll want it in order."
    assert json.loads((state / "research.json").read_text())["3"] == \
        "Beat one. Beat two."
    report = (out / "interim" / "stale_after_rework_chapter_01.md").read_text()
    assert "Changed: 240 people" in report
    assert "Ewan's voice sample: removed" in report
    assert "chapter 3's lore brief: removed" in report
    assert "the story bible's world" in report
    assert "chapter 2's lore brief" in report
    assert 'chapter 2: "Two hundred and forty people watched."' in report
    assert "Beat one" in (out / "interim" / "lore_chapter_03.md").read_text()


def test_a_rework_that_changes_no_figure_touches_nothing(tmp_path, monkeypatch):
    out = _config(tmp_path)
    chapter_one = _book()
    monkeypatch.setattr(rework, "generate_prose",
                        lambda prompt, **k: chapter_one.replace("gulls", "terns"))
    monkeypatch.setattr(rework, "refresh_state", lambda n: None)
    assert rework.rework_chapter(1, "terns, not gulls") == 0
    assert "two hundred and forty" in STORY["bible"]["characters"][0]["voice"]
    assert not (out / "interim" / "stale_after_rework_chapter_01.md").exists()
