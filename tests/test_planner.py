"""Planner tests: LLM-suggested chapter count and outline assembly (no LLM)."""

import json

import pytest

from agents import planner
from shared.story import reset_story, set_story
from shared.llm_client import load_config

SEED_NO_OUTLINE = "# A Story\n\nA premise with no outline section.\n"


@pytest.fixture
def cfg(tmp_path):
    def _load(book=""):
        path = tmp_path / "config.yaml"
        path.write_text(
            f'output:\n  directory: "{tmp_path / "out"}"\n'
            f'book:\n  plan_critique: false\n{book}')
        load_config(path)
    _load()
    reset_story()
    return _load


def _stub_llm(monkeypatch, *replies):
    """Return queued replies in order; record the prompts."""
    prompts, queue = [], list(replies)

    def fake(prompt, **kwargs):
        prompts.append(prompt)
        return queue.pop(0)

    monkeypatch.setattr(planner, "generate_with_wait", fake)
    return prompts


def _outline(n):
    return json.dumps([{"title": f"T{i}", "summary": f"S{i}"}
                       for i in range(1, n + 1)])


def test_suggest_chapter_count_uses_llm_answer(cfg, monkeypatch):
    prompts = _stub_llm(monkeypatch, '{"chapters": 8, "reason": "ok"}')
    assert planner.suggest_chapter_count(SEED_NO_OUTLINE, {}) == 8
    assert "A premise with no outline" in prompts[0]


@pytest.mark.parametrize("answer,expected", [(1, 3), (99, 30)])
def test_suggest_chapter_count_is_clamped(cfg, monkeypatch, answer, expected):
    _stub_llm(monkeypatch, json.dumps({"chapters": answer}))
    assert planner.suggest_chapter_count(SEED_NO_OUTLINE, {}) == expected


def test_suggest_chapter_count_falls_back_on_garbage(cfg, monkeypatch):
    cfg("  num_chapters: 6\n")
    _stub_llm(monkeypatch, "no idea, sorry")
    assert planner.suggest_chapter_count(SEED_NO_OUTLINE, {}) == 6


def test_run_planner_uses_suggestion_when_no_outline(cfg, monkeypatch):
    set_story("seed", SEED_NO_OUTLINE)
    _stub_llm(monkeypatch, '{"chapters": 4, "reason": "x"}', _outline(4))
    chapters = planner.run_planner()
    assert [c["number"] for c in chapters] == [1, 2, 3, 4]


def test_cli_chapter_count_skips_suggestion(cfg, monkeypatch):
    set_story("seed", SEED_NO_OUTLINE)
    prompts = _stub_llm(monkeypatch, _outline(2))  # only the outline call
    assert len(planner.run_planner(num_chapters=2)) == 2
    assert len(prompts) == 1


def test_auto_chapters_off_uses_config_count(cfg, monkeypatch):
    cfg("  auto_chapters: false\n  num_chapters: 3\n")
    set_story("seed", SEED_NO_OUTLINE)
    _stub_llm(monkeypatch, _outline(3))
    assert len(planner.run_planner()) == 3


def test_resume_reuses_saved_outline(cfg, monkeypatch):
    saved = [{"number": 1, "title": "Old", "summary": "", "part": ""}]
    set_story("chapters", saved)
    set_story("seed", SEED_NO_OUTLINE)
    prompts = _stub_llm(monkeypatch)  # any LLM call would pop an empty queue
    assert planner.run_planner() == saved
    assert prompts == []


def test_expansion_keeps_author_chapters_verbatim(cfg, monkeypatch):
    set_story("seed", "# Outline\nChapter 1: A - first\nChapter 2: B - second\n")
    # model rewrites the fixed chapters and adds one more
    reply = json.dumps([{"title": "Changed", "summary": "x"},
                        {"title": "Changed2", "summary": "x"},
                        {"title": "C", "summary": "third"}])
    _stub_llm(monkeypatch, reply)
    chapters = planner.run_planner(num_chapters=3)
    assert [c["title"] for c in chapters] == ["A", "B", "C"]
    assert [c["number"] for c in chapters] == [1, 2, 3]


def test_line_parse_fallback_still_keeps_author_chapters(cfg, monkeypatch):
    """A non-JSON reply used to be returned as the whole outline, dropping the
    author's own chapters."""
    set_story("seed", "# Outline\nChapter 1: A - first\nChapter 2: B - second\n")
    _stub_llm(monkeypatch, "Chapter 3: C - third\nChapter 4: D - fourth\n")
    chapters = planner.run_planner(num_chapters=4)
    assert [c["title"] for c in chapters] == ["A", "B", "C", "D"]
    assert [c["number"] for c in chapters] == [1, 2, 3, 4]
    assert chapters[0]["summary"] == "first"


def test_line_parse_fallback_that_echoes_the_author_chapters(cfg, monkeypatch):
    set_story("seed", "# Outline\nChapter 1: A - first\nChapter 2: B - second\n")
    _stub_llm(monkeypatch, "Chapter 1: Changed - x\nChapter 2: Changed2 - x\n"
                           "Chapter 3: C - third\n")
    chapters = planner.run_planner(num_chapters=3)
    assert [c["title"] for c in chapters] == ["A", "B", "C"]


def test_line_parse_fallback_is_held_to_the_requested_count(cfg, monkeypatch):
    set_story("seed", SEED_NO_OUTLINE)
    _stub_llm(monkeypatch, "Chapter 1: A - a\nChapter 2: B - b\n"
                           "Chapter 3: C - c\n")
    assert len(planner.run_planner(num_chapters=2)) == 2


def test_unreadable_reply_keeps_the_seed_outline(cfg, monkeypatch):
    set_story("seed", "# Outline\nChapter 1: A - first\nChapter 2: B - second\n")
    _stub_llm(monkeypatch, "I cannot help with that.")
    chapters = planner.run_planner(num_chapters=4)
    assert [c["title"] for c in chapters] == ["A", "B"]


def test_unusable_reply_is_asked_again(cfg, monkeypatch):
    """Regression: an empty reply stopped the whole book ("empty outline");
    a fresh sample is taken first, and the bad reply is kept for diagnosis."""
    cfg()
    prompts = _stub_llm(monkeypatch, "", "Sorry, no.", _outline(3))
    chapters = planner._plan_with_llm({"title": "T"}, 3)
    assert [c["title"] for c in chapters] == ["T1", "T2", "T3"]
    assert len(prompts) == 3


def test_outline_fails_after_the_attempts(cfg, monkeypatch, tmp_path):
    cfg()
    _stub_llm(monkeypatch, *[""] * planner.PLANNER_ATTEMPTS)
    with pytest.raises(ValueError, match="empty outline"):
        planner._plan_with_llm({"title": "T"}, 3)


def _critique(n, titles=None):
    return json.dumps({
        "critique": "tightened the middle",
        "chapters": [{"title": (titles or [f"R{i}" for i in range(1, n + 1)])[i],
                      "summary": f"new {i + 1}"} for i in range(n)]})


def test_plan_critique_revises_the_generated_outline(cfg, monkeypatch):
    cfg("  plan_critique: true\n")
    prompts = _stub_llm(monkeypatch, _outline(3), _critique(3))
    chapters = planner._plan_with_llm({"title": "T"}, 3)
    assert [c["title"] for c in chapters] == ["R1", "R2", "R3"]
    assert "Critique this chapter outline" in prompts[1]
    assert "<plan>" in prompts[1]


def test_a_failed_critique_keeps_the_first_outline(cfg, monkeypatch):
    cfg("  plan_critique: true\n")
    _stub_llm(monkeypatch, _outline(3), "not a usable answer")
    chapters = planner._plan_with_llm({"title": "T"}, 3)
    assert [c["title"] for c in chapters] == ["T1", "T2", "T3"]


def test_a_critique_cannot_change_the_author_chapters(cfg, monkeypatch):
    """The critic may revise the model's own chapters; the seed outline is
    re-imposed verbatim afterwards, even when the model echoed it back."""
    set_story("seed", "# Outline\nChapter 1: A - first\nChapter 2: B - second\n")
    cfg("  plan_critique: true\n  auto_chapters: false\n  num_chapters: 3\n")
    reply = json.dumps([{"title": "Changed", "summary": "x"},
                        {"title": "Changed2", "summary": "x"},
                        {"title": "C", "summary": "third"}])
    critique = json.dumps({
        "critique": "sharpened the ending",
        "chapters": [{"title": "Changed", "summary": "x"},
                     {"title": "Changed2", "summary": "x"},
                     {"title": "C2", "summary": "sharpened"}]})
    prompts = _stub_llm(monkeypatch, reply, critique)
    chapters = planner.run_planner(num_chapters=3)
    assert [c["title"] for c in chapters] == ["A", "B", "C2"]
    assert "FIXED" in prompts[1] and "A" in prompts[1]


def test_the_planner_asks_for_a_wrapped_outline_and_keeps_the_pov(cfg,
                                                                  monkeypatch):
    """JSON mode can only produce an object: the outline comes back as
    {"chapters": [...]}; a narrator the planner names survives the critique."""
    cfg("  plan_critique: true\n")
    outline = json.dumps({"chapters": [
        {"number": i, "title": f"T{i}", "summary": f"s{i}",
         "pov": "Nell" if i % 2 else "Gabriel"} for i in (1, 2, 3)]})
    prompts = _stub_llm(monkeypatch, outline, _critique(3))
    chapters = planner._plan_with_llm({"title": "T"}, 3)
    assert [c.get("pov") for c in chapters] == ["Nell", "Gabriel", "Nell"]
    assert '{"chapters": [' in prompts[0]


def test_a_chapter_without_a_pov_has_no_pov_key(cfg, monkeypatch):
    cfg("  plan_critique: false\n")
    _stub_llm(monkeypatch, _outline(2))
    assert all("pov" not in c for c in planner._plan_with_llm({"title": "T"}, 2))
