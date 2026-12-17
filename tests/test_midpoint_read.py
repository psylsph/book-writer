"""The halfway read (book.midpoint_read; agents/editor.py midpoint_read).

Run 20261216-203504-61f7's whole-book read found the death night given as
Sunday the ninth in chapters 1-2 and the tenth in chapters 5 and 8: a slip
built on for six chapters before anything read the book as a whole. With
review as you go, the first half is now read once: its settled facts go to
the later chapters, and its contradictions are fixed at once.
"""

import json

from agents import editor, reviewer, writer
from shared.llm_client import get_config
from shared.story import STORY, render_settled, set_story
from tests.test_agents import _config

BODIES = {1: "It was Sunday the ninth when Rona came over. The causeway shut.",
          2: "Callum died on the night of the tenth, Ewan said.",
          3: "The lamp failed on Wednesday.",
          4: "Archie went to the pier."}
CHAPTERS = [{"number": n, "title": f"C{n}", "summary": "s"} for n in range(1, 9)]


def _setup(tmp_path, book=""):
    out = _config(tmp_path, book)
    set_story("chapters", CHAPTERS)
    set_story("bible", {"title": "T", "characters": []})
    set_story("title", "T")
    set_story("final", dict(BODIES))
    set_story("drafts", dict(BODIES))
    return out


def _reply(monkeypatch, data):
    asked = []
    monkeypatch.setattr(editor, "generate_with_wait",
                        lambda prompt, **k: asked.append((prompt, k))
                        or (data if isinstance(data, str) else json.dumps(data)))
    return asked


def _reworks(monkeypatch, code=0):
    done = []
    from agents import rework
    monkeypatch.setattr(rework, "rework_chapter",
                        lambda n, instruction, strict=False:
                        done.append((n, instruction, strict)) or code)
    return done


def test_it_runs_after_the_middle_chapter_of_a_long_enough_book(tmp_path):
    _setup(tmp_path)
    assert editor.midpoint_after(CHAPTERS) == 4
    assert editor.midpoint_after(CHAPTERS[:3]) is None
    _config(tmp_path, "  midpoint_read: false\n")
    assert editor.midpoint_after(CHAPTERS) is None


def test_settled_facts_are_kept_and_contradictions_fixed(tmp_path, monkeypatch):
    out = _setup(tmp_path)
    asked = _reply(monkeypatch, {
        "facts": ["Ch1: Rona arrives on Sunday the ninth.", "", 7],
        "contradictions": [
            {"chapter": 2, "quote": "Callum died on the night of the tenth",
             "against_chapter": 1, "against_quote": "It was Sunday the ninth",
             "instruction": "Make the death the night of the ninth."},
            {"chapter": 2, "quote": "on the night of the tenth, Ewan said",
             "against_chapter": 1, "against_quote": "when Rona came over",
             "instruction": "Have Ewan say it more plainly here."},
            {"chapter": 3, "quote": "an invented line that is not there",
             "against_chapter": 1, "against_quote": "The causeway shut",
             "instruction": "Change the day of the lamp failure."},
            {"chapter": 9, "quote": "x", "against_chapter": 1,
             "against_quote": "y", "instruction": "A chapter not written."}]})
    done = _reworks(monkeypatch)
    record = editor.midpoint_read(STORY["final"], 4)
    assert asked[0][1]["agent"] == "editor" and asked[0][1]["json_mode"]
    assert "the first half of a novel still" in asked[0][0]
    assert record["facts"] == ["Ch1: Rona arrives on Sunday the ninth."]
    # two findings for chapter 2: one strict rework; the invented quote and
    # the unwritten chapter are dropped
    assert done == [(2, "Make the death the night of the ninth. Also: Have "
                     "Ewan say it more plainly here.", True)]
    assert record["fixes"][0]["status"] == "applied"
    saved = json.loads((out / "state" / "midpoint_read.json").read_text())
    assert saved["after"] == 4 and saved["fixes"][0]["status"] == "applied"
    assert "## Contradictions fixed at once" in (
        out / "interim" / "midpoint_read.md").read_text()
    # a resume neither reads again nor reworks twice
    assert editor.midpoint_read(STORY["final"], 4) == record
    assert len(asked) == 1 and len(done) == 1


def test_an_unreadable_read_costs_nothing(tmp_path, monkeypatch):
    _setup(tmp_path)
    _reply(monkeypatch, "not json")
    done = _reworks(monkeypatch)
    record = editor.midpoint_read(STORY["final"], 4)
    assert record["facts"] == [] and record["fixes"] == [] and done == []


def test_later_chapters_are_given_the_settled_facts(tmp_path):
    _setup(tmp_path)
    set_story("midpoint_read", {"after": 4, "facts": ["Ch1: Sunday the ninth."],
                                "fixes": []})
    assert render_settled(4) == ""                      # a chapter it read
    assert render_settled(5) == ("SETTLED FACTS (from a read of chapters 1-4; "
                                 "keep to them):\n- Ch1: Sunday the ninth.")
    prompt = writer._chapter_prompt(
        CHAPTERS[4], CHAPTERS, title="T", bible={"characters": []},
        research={}, drafts={}, summaries={}, chronology={},
        cfg=get_config(), window=8, min_words=10, max_words=20)
    assert "- Ch1: Sunday the ninth." in prompt
    _config(tmp_path, "  review_checks: [continuity]\n")
    set_story("midpoint_read", {"after": 4, "facts": ["Ch1: Sunday the ninth."],
                                "fixes": []})
    review = reviewer._build_prompt(5, "C5", "text", ("continuity",), {})
    assert "SETTLED FACTS" in review


def test_the_chapter_loop_reads_once_before_the_second_half(tmp_path,
                                                            monkeypatch):
    import main
    _setup(tmp_path, "  review_as_you_go: true\n")
    set_story("final", {n: BODIES[n] for n in (1, 2, 3, 4)})
    reads, written = [], []
    monkeypatch.setattr(main, "midpoint_read",
                        lambda bodies, after: reads.append((sorted(bodies), after)))
    monkeypatch.setattr(main, "run_writer", lambda only: written.append(only)
                        or STORY["drafts"].setdefault(only, "d"))
    monkeypatch.setattr(main, "run_editor", lambda only: STORY["final"]
                        .setdefault(only, "e"))
    monkeypatch.setattr(main, "_refresh", lambda n: None)
    monkeypatch.setattr(main, "finalize_book", lambda *a, **k: None)
    main.run_interleaved()
    # once per chapter of the second half not yet written; the read itself
    # is idempotent (saved), so a resumed run calls it and it returns
    assert reads and all(after == 4 for _, after in reads)
    assert reads[0][0] == [1, 2, 3, 4]
