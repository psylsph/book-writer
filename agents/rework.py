"""Rework one chapter on request: `main.py --rework N` (the MCP rework_chapter
tool runs it in a book's own directory).

The pipeline's revisions fix findings the checks found; this one does what the
author (or an agent working for them) asks: "rework scene 2 so Kirsty finds
the letter herself". The model gets the chapter, the request, the story bible
and the chapter's place in the book (its outline entry, the previous chapter's
ending, the next chapter's opening), and is asked to change what the request
needs and copy the rest.

The request is the author's, so no lint or review can veto it. Only a reply
that is clearly not the chapter is refused: one that lost most of it, or
garbled words while copying. Never lose generated text: the version it
replaces is saved to interim/ first, and the result is saved there too, before
it replaces anything (or instead of that, with apply=False).
"""

import json
import time

from shared import genre, prompts, stale_facts
from shared.consistency import garbled_words, introduced_names, word_count
from shared.llm_client import AbortRun, generate_prose, get_config
from shared.llm_utils import clean_llm_text
from shared.output import (chapter_filename, format_bible_markdown,
                           render_chapter, save_chapter, save_interim,
                           strip_heading)
from shared.resume import save_state
from shared.story import STORY, set_story
from agents.editor import (MIN_REVISION_RATIO, _bible_reference,
                           _redraft_known_text, _write_lint_report, save_book,
                           shrink_floor)
from agents.writer import _head_words, _tail_words, refresh_state

# A reply below this share of the chapter is a truncation or a summary, not a
# rework. A request to cut a scene still leaves far more than this.
MIN_REWORK_RATIO = 0.4

REWORKER = (
    "You are a fiction editor carrying out an author's request on one chapter "
    "of their novel. You change what the request needs, and whatever must "
    "change with it for the chapter to read as one piece, and you copy every "
    "other paragraph exactly. You keep the author's voice, the characters' "
    "names and the story's facts unless the request changes them. You return "
    "the complete chapter prose, with no heading and no commentary."
)


def load_request(path):
    """{instruction, text, apply} from the request file the web layer
    writes (JSON). Raises ValueError for a request that cannot be used."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not str(data.get("instruction") or "").strip():
        raise ValueError("the rework request has no instruction")
    text = data.get("text")
    return {"instruction": str(data["instruction"]).strip(),
            "text": str(text) if isinstance(text, str) and text.strip() else None,
            "apply": bool(data.get("apply", True))}


def _prompt(number, title, source, instruction, chapter):
    final = STORY.get("final") or {}
    drafts = STORY.get("drafts") or {}
    before = final.get(number - 1) or drafts.get(number - 1)
    after = final.get(number + 1) or drafts.get(number + 1)
    context = [f"OUTLINE ENTRY: {chapter.get('summary') or '(none)'}"]
    if before:
        context.append("PREVIOUS CHAPTER ENDING (it must still follow on from "
                       "this):\n" + _tail_words(before))
    if after:
        context.append("NEXT CHAPTER OPENING (it must still lead into "
                       "this):\n" + _head_words(after))
    return f"""Rework Chapter {number} ("{title}") as the author asks.

THE AUTHOR'S REQUEST
{prompts.fence(instruction, "request")}

Rules:
- Do what the request asks. Change other passages only as far as the request
  forces (a changed event must not be contradicted later in the chapter).
- Copy every unaffected paragraph exactly as it is.
- Keep the chapter's place in the book: the events its outline entry calls
  for, and the joins with the chapters either side, unless the request itself
  changes them.

{chr(10).join(context)}

CHAPTER
{prompts.fence(source, "chapter")}

Reminder: carry out the request above and copy the rest. Return ONLY the full
chapter prose - every paragraph, not just the changed ones - with no heading
and no commentary."""


def rework_chapter(number, instruction, text=None, apply=True, strict=False):
    """Rework chapter `number` per `instruction`. `text` is the version to
    rework (default: the chapter as the run has it). With apply, the result
    replaces the chapter in the run (state, chapters/, the assembled book)
    and its story state is re-extracted. Returns an exit code.

    strict: the request is the pipeline's, not the author's (the fixes the
    whole-book report asks for, book.final_read_fixes), so it is held to the
    revision rules: a reply that shrinks the chapter like a truncated
    revision, or names people or places the chapter did not, is not used."""
    chapter = next((c for c in STORY.get("chapters") or []
                    if c.get("number") == number), None)
    if chapter is None:
        print(f"[REWORK] The run has no chapter {number} in its outline.")
        return 2
    title = chapter.get("title") or f"Chapter {number}"
    final = STORY.get("final") or {}
    drafts = STORY.get("drafts") or {}
    current = final.get(number) or drafts.get(number)
    source = strip_heading(text) if text else current
    if not source:
        print(f"[REWORK] Chapter {number} has not been written yet and no "
              "text was given to rework.")
        return 2
    print(f"[REWORK] Chapter {number} ({word_count(source)} words): "
          f"{instruction[:200]}")
    system = (f"{REWORKER}{genre.prompt_block('writer')}\n\nSTORY BIBLE REFERENCE\n"
              f"{_bible_reference(STORY.get('bible') or {})}")
    try:
        reply = generate_prose(_prompt(number, title, source, instruction,
                                       chapter), system=system, agent="editor")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[REWORK] The rework could not run ({e}); nothing changed.")
        return 1
    result = strip_heading(clean_llm_text(reply or ""))

    stamp = time.strftime("%Y%m%d-%H%M%S")
    # never lose generated text: the reply is on disk whatever happens next
    save_interim(chapter_filename("rework", number),
                 render_chapter(number, title, result or "(empty reply)"))
    if word_count(result) < MIN_REWORK_RATIO * word_count(source):
        print(f"[REWORK] The reply is {word_count(result)} words against "
              f"{word_count(source)}: it lost most of the chapter, so it was "
              "not used (saved as interim/"
              f"{chapter_filename('rework', number)}). Nothing changed.")
        return 1
    garbled = garbled_words(source, result)
    if garbled:
        print("[REWORK] The reply garbled words while copying the chapter ("
              + ", ".join(garbled[:5]) + "), so it was not used. Nothing "
              "changed.")
        return 1
    if strict:
        target = int(get_config()["book"]["words_per_chapter"])
        tolerance = float(get_config()["book"]["word_count_tolerance"])
        floor = shrink_floor(word_count(source), MIN_REVISION_RATIO,
                             int(target * tolerance))
        if word_count(result) < floor:
            print(f"[REWORK] The reply is {word_count(result)} words against "
                  f"{word_count(source)}: shorter than a revision may be, so "
                  "it was not used. Nothing changed.")
            return 1
    # strict: a name the BOOK knows (seed, bible, other chapters) is fine
    known = source + "\n" + _redraft_known_text(number) if strict else source
    new_names = introduced_names(known, result, places=strict)
    if new_names and strict:
        print("[REWORK] The reply names people or places the chapter did not "
              f"({', '.join(new_names[:8])}), so it was not used. Nothing "
              "changed.")
        return 1
    if new_names:
        print("[REWORK] Note: the rework names people or places the chapter "
              f"did not ({', '.join(new_names[:8])}); check they are meant.")
    print(f"[REWORK] Chapter {number}: {word_count(source)} -> "
          f"{word_count(result)} words. Saved as interim/"
          f"{chapter_filename('rework', number)}.")
    if not apply:
        print("[REWORK] Preview only: the run's chapter is unchanged.")
        return 0

    if current:
        save_interim(f"before_rework_chapter_{number:02d}_{stamp}.md",
                     render_chapter(number, title, current))
    if number in final:
        final[number] = result
        set_story("final", final)
        save_state("final", final)
    else:
        drafts[number] = result
        set_story("drafts", drafts)
        save_state("drafts", drafts)
    save_chapter(number, title, result)
    refresh_state(number)                # later chapters build on what it says
    if current:
        refresh_stale_facts(number, current, result)
    if final:
        _write_lint_report(final)
        save_book(final, reuse_path=True)
        if STORY.get("final_read") and not strict:
            print("[REWORK] The whole-book report (interim/final_read.md) "
                  "predates this rework.")
    print(f"[REWORK] Chapter {number} replaced; the previous version is in "
          f"interim/before_rework_chapter_{number:02d}_{stamp}.md.")
    return 0


_BIBLE_TEXT = ("premise", "world", "tone", "notes")


def refresh_stale_facts(number, before, after):
    """After chapter `number` was reworked from `before` to `after`: find the
    number facts it changed and the places later prompts still carry the old
    ones (shared/stale_facts.py). A voice sample and the lore brief of a
    chapter not yet written lose the stale sentence; the rest is reported.
    Writes interim/stale_after_rework_chapter_NN.md. Returns the report's
    lines ([] when nothing changed)."""
    changes = stale_facts.changed_facts(before, after)
    if not changes:
        return []
    shown = ", ".join(f"{value} {noun}" + (f" (now {'/'.join(map(str, new))})"
                                           if new else "")
                      for value, noun, new in changes)
    fixed, left = [], []
    bible = STORY.get("bible") or {}
    bible_changed = False
    for char in bible.get("characters") or []:
        stale = stale_facts.stale_sentences(char.get("voice") or "", changes)
        if stale:
            # a sample of how someone talks is not canon: drop the sentence
            char["voice"] = stale_facts.remove_sentences(
                char["voice"], [s for s, _, _ in stale])
            bible_changed = True
            fixed += [f"{char.get('name', '?')}'s voice sample: removed "
                      f'"{s}"' for s, _, _ in stale]
        for s, _, _ in stale_facts.stale_sentences(
                char.get("description") or "", changes):
            left.append(f"the story bible's description of "
                        f'{char.get("name", "?")}: "{s}"')
    for key in _BIBLE_TEXT:
        for s, _, _ in stale_facts.stale_sentences(str(bible.get(key) or ""),
                                                   changes):
            left.append(f'the story bible\'s {key}: "{s}"')
    for s, _, _ in stale_facts.stale_sentences(
            "\n".join(map(str, bible.get("constraints") or [])), changes):
        left.append(f'the story bible\'s constraints: "{s}"')
    for s, _, _ in stale_facts.stale_sentences(STORY.get("seed") or "", changes):
        left.append(f'the seed: "{s}"')
    if bible_changed:
        set_story("bible", bible)
        save_state("bible", bible)
        save_interim("story_bible.md", format_bible_markdown(bible))

    written = {**(STORY.get("drafts") or {}), **(STORY.get("final") or {})}
    research = STORY.get("research") or {}
    research_changed = []
    for k in sorted(research):
        if k == number:
            continue
        stale = stale_facts.stale_sentences(research[k] or "", changes)
        if not stale:
            continue
        if k in written:
            left += [f'chapter {k}\'s lore brief: "{s}"' for s, _, _ in stale]
            continue
        research[k] = stale_facts.remove_sentences(
            research[k], [s for s, _, _ in stale])
        research_changed.append(k)
        fixed += [f'chapter {k}\'s lore brief: removed "{s}"'
                  for s, _, _ in stale]
    if research_changed:
        set_story("research", research)
        save_state("research", research)
        titles = {c.get("number"): c.get("title", "")
                  for c in STORY.get("chapters") or []}
        for k in research_changed:
            save_interim(chapter_filename("lore", k),
                         f"# Lore Brief - Chapter {k}: {titles.get(k, '')}"
                         f"\n\n{research[k]}")
    for k in sorted(written):
        if k != number:
            left += [f'chapter {k}: "{s}"' for s, _, _ in
                     stale_facts.stale_sentences(written[k] or "", changes)]

    print(f"[REWORK] Chapter {number} changed: {shown}.")
    for line in fixed:
        print(f"[REWORK] Updated {line}")
    for line in left:
        print(f"[REWORK] Still says the old figure: {line}")
    if left:
        print("[REWORK] Rework those chapters (or edit the seed) if the "
              "change should hold there too.")
    lines = [f"# Facts changed by the rework of chapter {number}", "",
             f"Changed: {shown}", "", "## Updated", ""]
    lines += [f"- {line}" for line in fixed] or ["(nothing)"]
    lines += ["", "## Still the old figure (not changed automatically)", ""]
    lines += [f"- {line}" for line in left] or ["(nothing)"]
    save_interim(f"stale_after_rework_chapter_{number:02d}.md",
                 "\n".join(lines) + "\n")
    return fixed + left
