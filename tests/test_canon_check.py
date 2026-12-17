"""The canon check (agents/canon_check.py): a chapter against the firm facts
of the author's brief, one narrow question per fact. Cases from run
20261216-151951-c31f, where the chapter review missed all of them."""

import json

import pytest

from agents import canon_check, reviewer
from shared.story import STORY, set_story
from tests.test_agents import _config

SEED = ("Fiona came up to the lighthouse at ten past ten, the late visitor on "
        "the cut page. Archie Grant is Fiona's son. The causeway is under water "
        "from about 19:00 until 13:00 the next afternoon.")
FACTS = [{"fact": "The late visitor at ten past ten is Fiona.",
          "quote": "Fiona came up to the lighthouse at ten past ten"},
         {"fact": "Archie Grant is Fiona's son, not Callum's.",
          "quote": "Archie Grant is Fiona's son."},
         {"fact": "The causeway is under water from 19:00 to 13:00.",
          "quote": "The causeway is under water from about 19:00"}]
CHAPTER = ("Rona went round to the lighthouse at ten past ten. Callum wrote "
           "it in the ledger: Visitor, ten past ten. Archie knocked at grey "
           "light.")


def _llm(monkeypatch, *replies):
    calls = []
    queue = list(replies)

    def fake(prompt, **kwargs):
        calls.append({"prompt": prompt, **kwargs})
        reply = queue.pop(0) if queue else {"contradicts": False}
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)
    monkeypatch.setattr(canon_check, "generate_with_wait", fake)
    return calls


def test_facts_need_their_quote_in_the_brief(monkeypatch):
    calls = _llm(monkeypatch, {"facts": FACTS[:2] + [
        {"fact": "Fiona is Callum's sister.", "quote": "Fiona is his sister"},
        {"fact": FACTS[0]["fact"], "quote": FACTS[0]["quote"]},   # repeated
        {"fact": "", "quote": "x"}, "junk"]})
    assert canon_check.extract_canon(SEED) == FACTS[:2]
    assert calls[0]["agent"] == "architect" and calls[0]["json_mode"]
    assert "List the FIRM FACTS" in calls[0]["prompt"]


def test_an_unreadable_fact_list_turns_the_check_off(monkeypatch, capsys):
    _llm(monkeypatch, "not json")
    assert canon_check.extract_canon(SEED) == []
    assert "canon check is off" in capsys.readouterr().out


def test_only_the_facts_a_chapter_touches_are_asked():
    picked = canon_check.relevant_facts(FACTS, CHAPTER)
    # ten past ten / visitor; Archie; nothing about a causeway
    assert [f["fact"] for f in picked] == [FACTS[0]["fact"], FACTS[1]["fact"]]
    assert canon_check.relevant_facts(FACTS, "The sea was grey.") == []
    assert len(canon_check.relevant_facts(FACTS * 10, CHAPTER, limit=4)) == 4


def test_a_confirmed_contradiction_with_a_real_quote_is_an_issue(monkeypatch):
    calls = _llm(monkeypatch,
                 {"contradicts": True, "why": "the visitor was Fiona",
                  "quote": "Rona went round to the lighthouse at ten past ten."},
                 {"answer": True})
    found = canon_check.check_fact(1, CHAPTER, FACTS[0])
    assert found == {"quote": "Rona went round to the lighthouse at ten past ten.",
                     "why": "the visitor was Fiona"}
    # the chapter comes first in the question: one cached prefix per chapter
    assert calls[0]["prompt"].startswith("CHAPTER 1:")
    assert calls[0]["agent"] == "knowledge" and calls[0]["json_mode"]


@pytest.mark.parametrize("replies, expected", [
    ([{"contradicts": False}], False),
    ([{"contradicts": True, "quote": "an invented sentence that is not there"}],
     False),
    ([{"contradicts": True, "quote": "Archie knocked at grey light."},
      {"answer": False}], False),                      # the second look says no
    ([{"contradicts": True, "quote": "Archie knocked at grey light."},
      "unreadable"], {"quote": "Archie knocked at grey light.", "why": ""}),
    (["unreadable"], None),
    ([{"contradicts": "maybe"}], None),
])
def test_what_a_question_counts_as(monkeypatch, replies, expected):
    _llm(monkeypatch, *replies)
    assert canon_check.check_fact(1, CHAPTER, FACTS[1]) == expected


def test_a_chapter_reports_each_quote_once(monkeypatch):
    quote = "Rona went round to the lighthouse at ten past ten."
    _llm(monkeypatch, {"contradicts": True, "quote": quote}, {"answer": True},
         {"contradicts": True, "quote": quote}, {"answer": True})
    issues = canon_check.check_chapter(1, CHAPTER, FACTS)
    assert len(issues) == 1 and issues[0]["type"] == "canon"
    assert f'"{quote}" contradicts the author\'s brief' in issues[0]["description"]
    assert "Make the chapter agree with the brief" in issues[0]["fix"]


def test_the_facts_are_listed_once_and_saved_with_the_bible(tmp_path,
                                                            monkeypatch):
    out = _config(tmp_path)
    set_story("seed", SEED)
    set_story("bible", {"title": "T", "characters": []})
    calls = _llm(monkeypatch, {"facts": FACTS})
    assert canon_check.canon_facts() == FACTS
    assert canon_check.canon_facts() == FACTS
    assert len(calls) == 1
    saved = json.loads((out / "state" / "bible.json").read_text())
    assert saved["canon"] == FACTS and STORY["bible"]["canon"] == FACTS


def test_the_review_runs_it_when_asked(tmp_path, monkeypatch):
    _config(tmp_path, "  review_checks: [canon]\n")
    set_story("bible", {"title": "T", "characters": [], "canon": FACTS})
    set_story("chronology", {})
    asked = []
    monkeypatch.setattr(reviewer, "generate_with_wait",
                        lambda *a, **k: json.dumps({"verdict": "pass",
                                                    "issues": []}))
    monkeypatch.setattr(reviewer.canon_check, "check_chapter",
                        lambda n, text, facts, prefix: asked.append((facts, prefix)) or [
                            {"type": "canon", "description": "d", "fix": "f"}])
    verdict, issues = reviewer.review_chapter(1, "T", CHAPTER)
    assert verdict == "revise" and issues[0]["type"] == "canon"
    assert asked == [(FACTS, "review")]


def test_every_fact_s_fate_is_logged(tmp_path, monkeypatch):
    # a run flagged nothing in 370 questions and nobody could tell whether
    # the fact it missed had been asked: the log says, fact by fact
    out = _config(tmp_path)
    quote = "Rona went round to the lighthouse at ten past ten."
    _llm(monkeypatch,
         {"contradicts": True, "quote": quote, "why": "it was Fiona"},
         {"answer": False},                         # visitor: second look says no
         {"contradicts": False})                    # Archie: no
    assert canon_check.check_chapter(2, CHAPTER, FACTS,
                                     prefix="rereview_r1") == []
    log = (out / "interim" / "canon_rereview_r1_chapter_02.md").read_text()
    assert "2 question(s)" in log
    assert (f'said yes; the second look said no: "{quote}" (it was Fiona)'
            in log)
    assert "- Archie Grant is Fiona's son, not Callum's.\n  - no contradiction" in log
    assert ("- The causeway is under water from 19:00 to 13:00.\n"
            "  - not asked: the chapter shares too little with it") in log


def test_the_log_names_the_facts_the_question_limit_left_out(tmp_path,
                                                             monkeypatch):
    out = _config(tmp_path)
    _llm(monkeypatch, {"contradicts": False}, "junk")
    monkeypatch.setattr(canon_check, "MAX_FACTS_PER_CHAPTER", 2)
    monkeypatch.setattr(canon_check.relevant_facts, "__defaults__", (2,))
    canon_check.check_chapter(1, CHAPTER + " The causeway was under water.",
                              FACTS)
    log = (out / "interim" / "canon_review_chapter_01.md").read_text()
    assert "the reply could not be read" in log
    assert "not asked: over the limit of 2 questions a chapter" in log


def test_a_re_review_reuses_answers_for_facts_the_edit_did_not_touch(
        tmp_path, monkeypatch):
    out = _config(tmp_path)
    set_story("canon_answers", {})
    calls = _llm(monkeypatch)                          # every answer: no
    canon_check.check_chapter(1, CHAPTER, FACTS)
    assert len(calls) == 2                             # visitor, Archie
    # an edit to the Archie sentence only: the visitor fact is not asked again
    edited = CHAPTER.replace("Archie knocked at grey light.",
                             "Archie knocked at first light.")
    canon_check.check_chapter(1, edited, FACTS, prefix="rereview_r1")
    assert len(calls) == 3 and "Archie" in calls[-1]["prompt"].split(
        "FACT FROM THE AUTHOR'S BRIEF:")[1]
    log = (out / "interim" / "canon_rereview_r1_chapter_01.md").read_text()
    assert "1 question(s) about the brief's firm facts, 1 answer(s) reused" in log
    assert "answer reused)" in log
    # another chapter with the same text is a different question
    canon_check.check_chapter(2, edited, FACTS)
    assert len(calls) == 5


def test_an_unreadable_answer_or_a_vanished_quote_is_asked_again(tmp_path,
                                                                monkeypatch):
    _config(tmp_path)
    set_story("canon_answers", {})
    quote = "Archie knocked at grey light."
    calls = _llm(monkeypatch, "junk", {"contradicts": True, "quote": quote},
                 {"answer": True})
    facts = [FACTS[1]]
    assert canon_check.check_chapter(1, CHAPTER, facts) == []        # unreadable
    assert len(canon_check.check_chapter(1, CHAPTER, facts)) == 1    # asked again
    assert len(calls) == 3
    assert len(canon_check.check_chapter(1, CHAPTER, facts)) == 1    # reused
    assert len(calls) == 3


def test_short_facts_are_not_crowded_out_by_long_ones():
    # run 20261216-180247-123c: ranked by words shared, chapter 1 was never
    # asked the visit time (15th) or the causeway hours (20th)
    long_fact = {"fact": "Rona the cartographer walked the island path past "
                 "the lighthouse and the ledger and the grey light, knocked "
                 "and went round.", "quote": "q"}
    short = {"fact": "Rona visited at ten past ten.", "quote": "q"}
    picked = canon_check.relevant_facts([long_fact, short], CHAPTER, limit=1)
    assert picked == [short]
    assert canon_check.MAX_FACTS_PER_CHAPTER == canon_check.MAX_FACTS


def test_the_question_works_out_what_the_chapter_shows_first(monkeypatch):
    # run 20261216-203504-61f7: 249 answers, all "no", while chapter 1 had
    # the body found the morning after Rona's first night ("third night" in
    # the brief); asked to say what the chapter shows first, the model saw it
    calls = _llm(monkeypatch, {"chapter_shows": "Archie is Fiona's son.",
                               "contradicts": False})
    found, how = canon_check._ask(1, CHAPTER, FACTS[1])
    assert found is False
    assert how == "no contradiction (the chapter shows: Archie is Fiona's son.)"
    prompt = calls[0]["prompt"]
    assert "count the nights and days between events" in prompt
    assert prompt.index('"chapter_shows"') < prompt.index('"contradicts"')


def test_the_second_look_judges_the_reason_not_the_quote_alone(monkeypatch):
    # the same run: a second look shown only "In the morning the wind had
    # shifted north" rightly saw nothing wrong in it and dropped the finding
    calls = _llm(monkeypatch,
                 {"contradicts": True, "quote": "Archie knocked at grey light.",
                  "why": "the body is found after her first night"},
                 {"answer": True})
    assert canon_check.check_fact(4, CHAPTER, FACTS[1])
    second = calls[1]["prompt"]
    assert second.startswith("CHAPTER 4:")           # the cached prefix
    assert "THEIR REASON: the body is found after her first night" in second
    assert "The quote only marks where to look" in second


def test_a_broken_fact_is_reported_at_the_first_chapter_only(tmp_path,
                                                             monkeypatch):
    # run 20261216-203504-61f7: chapter 1 put the death on the wrong night
    # and every later chapter followed it; fix it once, at chapter 1
    out = _config(tmp_path)
    set_story("canon_answers", {})
    set_story("canon_broken", {})
    quote = "Archie knocked at grey light."
    yes = [{"contradicts": True, "quote": quote, "why": "w"}, {"answer": True}]
    calls = _llm(monkeypatch, *yes)
    assert len(canon_check.check_chapter(1, CHAPTER, [FACTS[1]])) == 1
    assert canon_check.check_chapter(2, CHAPTER, [FACTS[1]]) == []
    assert len(calls) == 2                               # chapter 2 not asked
    log = (out / "interim" / "canon_review_chapter_02.md").read_text()
    assert "chapter 1 already contradicts it; fix it there" in log
    # fixed in chapter 1: later chapters are asked again
    fixed = CHAPTER.replace("grey", "first")
    _llm(monkeypatch, {"contradicts": False})
    canon_check.check_chapter(1, fixed, [FACTS[1]])
    calls = _llm(monkeypatch, {"contradicts": False})
    canon_check.check_chapter(2, CHAPTER, [FACTS[1]])
    assert len(calls) == 1
