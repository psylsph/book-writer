"""agents/knowledge_check.py and tools/knowledge_eval.py (offline)."""

import json as jsonlib

import pytest

from agents import knowledge_check as kc
from shared.story_state import merge_states
from tools import knowledge_eval as ke
from tools.knowledge_cases import cases
from tools.reviewer_cases import BIBLE, NUMBER, chronology

CUM = merge_states(chronology(), upto=NUMBER)
SECRET = CUM["secrets"][0]
DRAFTS = {cid: draft for cid, _, draft in cases()}
QUIP = DRAFTS["k-tom-quip"]
QUOTE = '"Heir to a drowned chapel," Tom muttered at the knot.'


def test_the_cases_are_well_formed():
    all_cases = cases()
    assert len(all_cases) == 20 and len({c[0] for c in all_cases}) == 20
    assert {c[0] for c in all_cases if c[1]} == {
        "knowledge", "k-anna-land", "k-tom-quip", "k-tom-will"}
    assert QUOTE in QUIP


def test_outsiders_are_the_living_named_characters_not_told():
    # Elizabeth knows; Marcus is dead; Tom and Dr Cole are named and untold
    assert kc.outsiders(SECRET, QUIP, BIBLE, CUM["dead"]) == [
        "Tom Baker", "Anna Cole"]
    # a character the chapter never names is not asked about
    only_tom = "Tom coiled the rope. Elizabeth watched the tide."
    assert kc.outsiders(SECRET, only_tom, BIBLE, CUM["dead"]) == ["Tom Baker"]
    assert kc.outsiders(SECRET, "The marsh was still.", BIBLE, {}) == []


def test_a_quote_must_share_content_with_the_secret(monkeypatch):
    """A real sentence about something else is not evidence of knowing this
    secret: the check used to accept any quote that was in the chapter."""
    _reply(monkeypatch, answer=True, who="Tom",
           quote="Friday dawn found Elizabeth and Tom back at the winch.")
    assert check() is False
    _reply(monkeypatch, answer=True, who="Tom", quote=QUOTE)
    assert check() is not False


def test_private_realisations_are_not_shared_secrets():
    assert kc.is_private_realisation(
        "She recognises that she has been soaked since twenty past eight")
    assert kc.is_private_realisation(
        "He learns, from Gillian asking after 'your room', what the village thinks")
    # a telling/concealment is a real secret
    assert not kc.is_private_realisation(
        "She recognises it and decides not to tell Stuart")
    assert not kc.is_private_realisation("the letter names her heir to the chapel")


def test_a_witness_at_the_revelation_is_not_asked_about():
    """Tom was in the room when it was said, so he is not "never told". The
    check used to ask about him because only the recorded learner counted."""
    secret = dict(SECRET, who=["Elizabeth Hale"], witnesses=["Tom Baker"])
    assert kc.outsiders(secret, QUIP, BIBLE, CUM["dead"]) == ["Anna Cole"]


def test_a_title_surname_or_nickname_counts_as_naming_the_character():
    assert kc.named_in("Dr Cole came down the jetty.", "Anna Cole")
    assert kc.named_in("\"Morning, Liz,\" he said.", "Elizabeth Hale",
                       {"Elizabeth Hale": ["Liz"]})
    assert not kc.named_in("The sun rose over Marcusville.", "Marcus Reed")


def _reply(monkeypatch, **fields):
    monkeypatch.setattr(kc, "generate_with_wait",
                        lambda *a, **k: jsonlib.dumps(fields))


def check(draft=QUIP):
    return kc.check_secret(SECRET, ["Tom Baker", "Anna Cole"],
                           CUM["secrets"], NUMBER, draft)


def test_a_yes_with_a_real_quote_is_a_finding(monkeypatch):
    _reply(monkeypatch, answer=True, who="Tom", quote=QUOTE)
    assert check() == {"who": "Tom Baker", "quote": QUOTE}


@pytest.mark.parametrize("fields", [
    dict(answer=True, who="Tom", quote="Tom said something that is not there."),
    dict(answer=True, who="Marcus Reed", quote=QUOTE),     # not asked about
    dict(answer=True, who="Tom", quote="Tom"),              # too short to count
    dict(answer=False, who="", quote=""),
])
def test_invented_or_misdirected_evidence_is_not_a_finding(monkeypatch, fields):
    _reply(monkeypatch, **fields)
    assert check() is False


def test_unreadable_replies_are_none_not_a_pass(monkeypatch):
    monkeypatch.setattr(kc, "generate_with_wait", lambda *a, **k: "no json")
    assert check() is None
    _reply(monkeypatch, answer="yes", who="Tom", quote=QUOTE)   # not a bool
    assert check() is None


def test_abort_run_propagates(monkeypatch):
    def boom(*a, **k):
        raise kc.AbortRun("server down")
    monkeypatch.setattr(kc, "generate_with_wait", boom)
    with pytest.raises(kc.AbortRun):
        check()


def test_check_chapter_asks_once_per_secret_and_skips_empty_chapters(monkeypatch):
    calls = []

    def fake(prompt, **kw):
        calls.append(prompt)
        return jsonlib.dumps({"answer": True, "who": "Tom", "quote": QUOTE})

    monkeypatch.setattr(kc, "generate_with_wait", fake)
    issues = kc.check_chapter(NUMBER, QUIP, CUM, BIBLE)
    # one question per secret, then one stricter confirmation of the finding
    assert len(calls) == 2 and "NOT TOLD: Tom Baker, Anna Cole" in calls[0]
    assert issues[0]["type"] == "knowledge" and QUOTE in issues[0]["description"]
    calls.clear()
    assert kc.check_chapter(NUMBER, "The marsh was still.", CUM, BIBLE) == []
    assert calls == []


_BURST_DETAIL = ("Tom crossed the yard slowly. Anna watched him from the step. "
                 "Tom said nothing at all. Anna wrote it down in her book. "
                 "Tom left before the rain.")


def _secret_record(count, witnesses=(), detail=_BURST_DETAIL):
    return {"secrets": [{"chapter": 1, "who": ["Elizabeth Hale"],
                         "detail": detail,
                         "witnesses": list(witnesses)}
                        for _ in range(count)], "dead": {}}


def test_the_same_quote_is_not_counted_twice(monkeypatch):
    """One passage can look like evidence for two recorded secrets; it is one
    finding, not two (the score must not double-count it)."""
    monkeypatch.setattr(kc, "generate_with_wait",
                        lambda *a, **k: jsonlib.dumps(
                            {"answer": True, "who": "Tom", "quote": QUOTE}))
    issues = kc.check_chapter(NUMBER, QUIP, _secret_record(
        2, detail="the letter names her heir to the chapel"), BIBLE)
    assert len(issues) == 1


def test_a_burst_of_knowledge_findings_is_capped(monkeypatch):
    draft = ("Tom crossed the yard slowly. Anna watched him from the step. "
             "Tom crossed the yard again. Anna wrote it down in her book. "
             "Tom left before the rain.")
    quotes = ["Tom crossed the yard slowly.",
              "Anna watched him from the step.",
              "Tom crossed the yard again.",
              "Anna wrote it down in her book.",
              "Tom left before the rain."]
    calls = []
    asked = []

    def fake(prompt, **kw):
        calls.append(prompt)
        if "A first check flagged" in prompt:
            return jsonlib.dumps({"answer": True})
        quote = quotes[len(asked)]
        asked.append(quote)
        return jsonlib.dumps({"answer": True, "who": "Tom", "quote": quote})

    monkeypatch.setattr(kc, "generate_with_wait", fake)
    issues = kc.check_chapter(5, draft, _secret_record(5), BIBLE)
    assert len(issues) == kc.MAX_ISSUES_PER_CHAPTER
    assert len(asked) < len(quotes)   # stopped early, did not ask all five


def test_check_chapter_counts_unreadable(monkeypatch):
    monkeypatch.setattr(kc, "generate_with_wait", lambda *a, **k: "garbage")
    lost = []
    assert kc.check_chapter(NUMBER, QUIP, CUM, BIBLE, lost) == []
    assert lost == [SECRET]


def test_score_and_summary():
    assert [ke.score(e, r) for e, r in ((True, True), (True, False),
                                        (False, True), (False, False))] == [
        "hit", "miss", "false_positive", "ok"]
    runs = [{"id": "a", "expected": True, "outcome": "hit"},
            {"id": "b", "expected": True, "outcome": "miss"},
            {"id": "c", "expected": False, "outcome": "false_positive"},
            {"id": "d", "expected": False, "outcome": "ok"}]
    s = ke.summarize(runs, 8.0, 1)
    assert (s["recall"], s["false_positive_rate"], s["unreadable"]) == (0.5, 0.5, 1)
    assert s["problems"] == ["b: MISS", "c: FALSE_POSITIVE"]
    assert s["sec_per_chapter"] == 2.0


def test_the_eval_runs_end_to_end_against_a_stub(tmp_path, monkeypatch):
    def post(url, json=None, **kwargs):
        prompt = json["messages"][-1]["content"]
        says_yes = "Heir to a drowned chapel" in prompt
        data = {"answer": says_yes, "who": "Tom" if says_yes else "",
                "quote": QUOTE if says_yes else ""}
        from tests.fake_llm import FakeResponse
        return FakeResponse(data={
            "choices": [{"message": {"content": jsonlib.dumps(data)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    monkeypatch.setattr(ke.llm_client.requests, "post", post)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f'output:\n  directory: "{tmp_path / "out"}"\n')
    r = ke.main(["--config", str(cfg), "--target", "stub", "http://h:1", "m"])
    assert r["stub"]["hits"] == 1 and r["stub"]["errors"] == 4
    assert r["stub"]["false_positives"] == 0 and r["stub"]["unreadable"] == 0
    with pytest.raises(SystemExit):
        ke.main(["--config", str(cfg), "--target", "a", "http://h:1", "m",
                 "--mode", "a=bogus"])
