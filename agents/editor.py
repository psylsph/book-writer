"""
Editor Agent
Polishes each chapter and checks it for consistency against the story bible
(character names, world facts, constraints). Saves the assembled book and a
human-readable copy of the story bible to the output directory.
"""

import difflib
import json
import re
import time
from collections import Counter
from pathlib import Path

from shared import genre, prompts
from shared.story import STORY, set_story
from shared.llm_utils import clean_llm_text, extract_json, extract_json_list
from shared.llm_client import AbortRun, agent_enabled, \
    generate_prose, generate_with_wait, get_config
from shared.output import (atomic_write_text, chapter_filename,
                           format_bible_markdown, render_chapter, save_chapter,
                           save_interim, strip_heading)
from shared.consistency import (book_pov, check_chronology, dropped_names,
                                format_findings,
                                garbled_words, introduced_names, lint_book,
                                lint_chapter, max_length, pov_slip_finding,
                                recurring_gesture_finding, repair_fused_words,
                                repeated_phrase_finding, style_rules,
                                voice_echo_finding, word_count,
                                word_count_finding)
from shared.resume import note_chapter, save_state
from shared.scene_checks import (cast_finding, chapter_cast, place_finding,
                                 seed_places)
from shared.setups import open_setups
from shared.story_calendar import (check_calendar, check_calendar_within,
                                   check_clock, check_story_day, render_days)
from shared.story_state import merge_states
from shared.web_search import quote_in_text
from agents.reviewer import (UNREVIEWED, compare_reviews, outline_required,
                             run_reviewer, write_review)
from agents.writer import redraft_chapter, refresh_state


# A revision/polish that returns less than this fraction of the text it was
# given has almost certainly summarised or truncated the chapter - unless it
# still has the length the book asks for: tightening a 3,189-word chapter to
# 2,200 keeps 69% of it and is not truncation (see shrink_floor).
MIN_REVISION_RATIO = 0.75
MIN_POLISH_RATIO = 0.85
# A revision that grows the chapter by more than this added new material (a
# length expansion, a missing beat), which may contradict the story: it is
# re-reviewed even when the draft passed review.
REREVIEW_GROWTH = 0.10

# What one finding weighs when a revision or polish is judged better or worse
# than the text it replaces. A count alone would reject a revision that fixes
# a dead character walking about but trips two word quotas.
SEVERITY = {
    # the story contradicts itself
    "dead_resurrection": 5, "relationship_regression": 5,
    "relationship_leap": 5, "knowledge": 5, "timeline": 5, "setting": 5,
    "dead_character": 5, "already_met": 5,
    # the chapter misses its brief, the author's rules or its length
    "outline_gap": 3, "constraint": 3,
    # Length is reported and can earn expansion rounds, but never makes a
    # version "worse": quality over quantity. A tighter revision that fixes a
    # real finding was rejected (severity 3 -> 5) for dropping under the
    # minimum. Truncation is caught separately (MIN_REVISION_RATIO).
    "word_count": 0, "too_long": 0,
    # surface problems
    "name_mismatch": 2, "banned_word": 1, "quota": 1, "repeated_phrase": 1,
    # a tic recurring across the book (shared/consistency.py)
    "recurring_gesture": 1,
    # a bible voice sample copied into the prose: its facts can be stale
    "voice_echo": 2,
    # a date, time, age or duration against an earlier chapter's
    # (shared/story_calendar.py): a continuity error, but decided by word
    # matching, so below a reviewer-confirmed one
    "calendar": 3,
    "story_day": 3,
    # the clock running backwards inside one chapter: read from times the
    # extractor listed, so possibly a memory it took for the present
    "clock": 2,
    # style rules (book.style) - surface level, but each one is concrete
    "banned_phrase": 1, "hedging": 1, "flat_prose": 1, "pov": 2, "tense": 2,
    "spelling": 1,
    # scene checks (shared/scene_checks.py): someone the outline leaves out is
    # in the scene - the brief missed; a county the book is not set in
    "cast": 3, "place": 2,
}
DEFAULT_SEVERITY = 3            # an issue type the reviewer made up

# A chapter can trip one knowledge question per recorded secret, and a
# re-review can turn the same passage into several findings. Beyond this many,
# the rest do not weigh in the score: on a real run one stale "secret" record
# produced 8 findings (40 points) and vetoed every revision. Two genuine
# knowledge errors still weigh as much as two continuity errors; a burst
# beyond that is a problem with the record or the check, not a reason to keep
# regenerating the chapter. agents/knowledge_check.py also stops at 3.
MAX_KNOWLEDGE_COUNT = 2


def severity(lint, issues=()):
    """Weighted total of lint findings and reviewer issues (see SEVERITY)."""
    extra = max(0, sum(1 for i in issues
                       if i.get("type") == "knowledge") - MAX_KNOWLEDGE_COUNT)
    return (sum(SEVERITY.get(f["check"], DEFAULT_SEVERITY) for f in lint)
            + sum(SEVERITY.get(i["type"], DEFAULT_SEVERITY) for i in issues)
            - extra * SEVERITY["knowledge"])


def _earlier_bodies(n, drafts, final):
    """Bodies of the chapters before `n`: the edited text where it exists,
    otherwise the draft."""
    return [final.get(k) or drafts[k]
            for k in sorted(set(drafts) | set(final)) if k < n
            and (final.get(k) or drafts.get(k))]


def _sentences(text):
    out = []
    for para in text.split("\n\n"):
        out += re.split(r"(?<=[.!?])\s+", para.strip()) + [""]  # '' = break
    return out


def diff_report(number, title, original, final, notes):
    """Markdown report of what the editor changed: stats, the decisions it
    made, and a sentence-level unified diff of draft -> final."""
    a, b = _sentences(original), _sentences(final)
    diff = list(difflib.unified_diff(a, b, "draft", "final", lineterm="", n=1))
    same = difflib.SequenceMatcher(None, a, b).ratio()
    lines = [f"# Edit diff - Chapter {number}: {title}", "",
             f"- words: {word_count(original)} -> {word_count(final)}",
             f"- sentences unchanged: {same:.0%}"]
    lines += [f"- {note}" for note in notes]
    lines += ["", "```diff"] + (diff or ["(no changes)"]) + ["```", ""]
    return "\n".join(lines)


# Lines of the edit notes worth surfacing beside the chapter: where the
# editor gave up on something, not the routine "revision accepted".
_GAVE_UP = ("rejected", "failed", "discarded", "no progress", "could not be read")


def _repair_copy(n, source, text, notes, label):
    """Split words the model fused while copying `source` ("againsther"),
    in place of rejecting a revision or polish over a missing space."""
    text, fixes = repair_fused_words(source, text)
    if fixes:
        shown = ", ".join(f"{a} -> {b}" for a, b in fixes[:5])
        print(f"[EDITOR] Chapter {n}: repaired {len(fixes)} fused word(s) in "
              f"the {label} ({shown}).")
        notes.append(f"{label}: repaired fused words ({shown})")
    return text


def _revision_rejected(n, rnd, why, notes, left):
    """Tell the author a revision was not used, why, and what happens next.

    `why` is a plain phrase ("it removed Dan from the chapter"). Every
    rejection ends the revising for the chapter (the caller breaks out of the
    loop) and the polish still runs on the version that was kept, so say so.
    The note keeps the word "rejected": short_note picks those up."""
    still = (f" {left} problem(s) are still open (details in "
             f"{chapter_filename('diff', n)})." if left else "")
    print(f"[EDITOR] Chapter {n}: revision round {rnd} was not used - {why}. "
          f"Kept the previous version and stopped revising.{still} "
          "Moving on to the polish.")
    notes.append(f"round {rnd}: revision rejected ({why}); kept the previous "
                 "version and stopped revising")


def _redraft_known_text(n):
    """Everything the book has said up to the re-draft: names in a fresh
    draft that appear nowhere here are inventions."""
    parts = [str(STORY.get("seed") or ""), json.dumps(STORY.get("bible") or {}),
             str((STORY.get("research") or {}).get(n) or "")]
    parts += [str(c.get("title", "")) + " " + str(c.get("summary", ""))
              for c in STORY.get("chapters") or []]
    for key in ("drafts", "final"):
        parts += [str(body) for body in (STORY.get(key) or {}).values()]
    return "\n".join(parts)


def _what_got_worse(old_lint, new_lint, introduced):
    """A short account of what a rejected revision added: lint checks it
    newly trips and the issues its re-review blamed on it. A run's notes
    said only "problem score 7 -> 9", which left nobody able to tell a
    reviewer's mistake from a bad revision."""
    old_checks = Counter(f["check"] for f in old_lint)
    new_checks = Counter(f["check"] for f in new_lint)
    parts = [f"lint {check}" for check in sorted(new_checks - old_checks)]
    parts += [f"[{i.get('type', '?')}] "
              + _short(str(i.get("description", "")), 120)
              for i in introduced]
    return "; ".join(parts)


def _short(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _try_redraft(n, title, draft, lint, verdict, issues, full_lint, notes,
                 reviewer_on, min_words=0):
    """After a revision made chapter n worse: drop the findings its outline
    itself calls for, then write it once afresh and keep whichever version
    has fewer problems. Returns (draft, lint, verdict, issues) for the version
    kept.

    Revising a draft that a revision only made worse tends to repeat the
    failure (a run shipped every chapter so, problem score 8 -> 13); the
    surviving findings in that run were the reviewer objecting to the
    outline's own events, which no revision could fix. A fresh draft is a
    second sample: it must not shrink the chapter past the revision floor or
    bring in names the book has never used, and it must score lower than the
    version kept. It is reviewed into redraft_review_chapter_NN.md, which
    becomes the chapter's review only if the re-draft is used. The first
    draft stays in drafts and the re-draft in interim/: nothing is lost.
    (The garbled-copy check is for edits of a text, so it does not apply.)
    """
    if reviewer_on and issues:
        issues, planned = outline_required(n, issues)
        if planned:
            notes.append(f"{len(planned)} finding(s) dropped: the chapter's "
                         "outline itself calls for them")
    if not lint and not issues:
        print(f"[EDITOR] Chapter {n}: the remaining findings were the "
              "outline's own; keeping this version, no re-draft needed.")
        return draft, lint, verdict, issues
    before = severity(lint, issues)
    problems = ([f.get("detail") or f["check"] for f in lint]
                + [f"{i['type']}: {i['description']}" for i in issues])
    try:
        fresh = redraft_chapter(n, problems)
    except AbortRun:
        raise
    except Exception as e:
        print(f"[EDITOR] Chapter {n}: the re-draft could not run ({e}); "
              "keeping the earlier version.")
        notes.append(f"re-draft failed ({e}); kept the earlier version")
        return draft, lint, verdict, issues
    if not fresh:
        print(f"[EDITOR] Chapter {n}: the re-draft came back unusable; "
              "keeping the earlier version.")
        notes.append("re-draft rejected (no usable chapter came back); kept "
                     "the earlier version")
        return draft, lint, verdict, issues
    fresh = strip_heading(fresh)
    # never lose generated text: the re-draft is kept on disk either way
    save_interim(chapter_filename("redraft", n), render_chapter(n, title, fresh))
    floor = shrink_floor(word_count(draft), MIN_REVISION_RATIO, min_words)
    if word_count(fresh) < floor:
        print(f"[EDITOR] Chapter {n}: the re-draft is {word_count(fresh)} "
              f"words against {word_count(draft)}; keeping the earlier version.")
        notes.append(f"re-draft rejected (only {word_count(fresh)} words); kept "
                     "the earlier version")
        return draft, lint, verdict, issues
    invented = introduced_names(_redraft_known_text(n), fresh, places=True)
    if invented:
        print(f"[EDITOR] Chapter {n}: the re-draft brought in names the story "
              f"never used ({', '.join(invented[:5])}); keeping the earlier "
              "version.")
        notes.append(f"re-draft rejected (new names: {', '.join(invented[:5])}); "
                     "kept the earlier version")
        return draft, lint, verdict, issues
    new_lint = full_lint(fresh)
    new_verdict, new_issues = "pass", []
    if reviewer_on:
        new_verdict, new_issues = run_reviewer(n, title, fresh,
                                               prefix="redraft_review")
        reviewed = list(new_issues)
        if new_verdict == UNREVIEWED:
            print(f"[EDITOR] Chapter {n}: the re-draft's review could not be "
                  "read; keeping the earlier version.")
            notes.append("re-draft rejected (its review could not be read); "
                         "kept the earlier version")
            return draft, lint, verdict, issues
        if new_issues:          # the same filter the kept version had
            new_issues, _ = outline_required(n, new_issues)
    after = severity(new_lint, new_issues)
    if after >= before:
        print(f"[EDITOR] Chapter {n}: the re-draft was no better (problem "
              f"score {before} -> {after}); keeping the earlier version.")
        notes.append(f"re-draft rejected (problem score {before} -> {after}); "
                     "kept the earlier version")
        return draft, lint, verdict, issues
    if reviewer_on:
        write_review(n, title, reviewed)
    print(f"[EDITOR] Chapter {n}: re-drafted from the outline (problem score "
          f"{before} -> {after}); using the new draft.")
    notes.append(f"re-drafted from the outline: accepted (problem score "
                 f"{before} -> {after})")
    return fresh, new_lint, ("revise" if new_issues else "pass"), new_issues


def _polish_rejected(n, why, notes):
    """Tell the author the polish was not used, why, and what was kept."""
    print(f"[EDITOR] Chapter {n}: the polish was not used - {why}. Kept the "
          "unpolished version as the final chapter.")
    notes.append(f"polish rejected ({why}); kept the unpolished version")


def short_note(notes, lint, issues, unreviewed=False):
    """One line on what the edit left undone ('' when it went cleanly), for
    the progress view; the full story is in interim/diff_chapter_NN.md."""
    parts = []
    for note in notes:
        # the first review's status is reported below, from the final verdict
        if note.startswith(("round", "polish")) and any(
                word in note for word in _GAVE_UP):
            text = re.sub(r"^round \d+: ", "", note).split("\n")[0]
            if text not in parts:
                parts.append(text)
    if unreviewed:
        parts.append("no readable review")
    left = len(lint) + len(issues)
    if left:
        kinds = ", ".join(dict.fromkeys(
            [f["check"] for f in lint] + [i["type"] for i in issues]))
        parts.append(f"{left} finding(s) left: {kinds}")
    return "; ".join(parts)


def _bible_reference(bible):
    """Compact bible summary for the editor's consistency check."""
    names = ", ".join(c["name"] for c in bible.get("characters") or [])
    parts = []
    if names:
        parts.append(f"Character names (must be spelled exactly): {names}")
    if bible.get("world"):
        parts.append(f"World: {bible['world'][:800]}")
    constraints = bible.get("constraints") or []
    if constraints:
        parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in constraints))
    if bible.get("notes"):
        parts.append(f"Author notes: {bible['notes']}")
    return "\n".join(parts) or "(no bible)"


def shrink_floor(before_words, ratio, length_words):
    """Fewest words a revision (ratio MIN_REVISION_RATIO, length = the
    chapter minimum) or polish (MIN_POLISH_RATIO, length = the target) may
    return. Shrinking past `ratio` is truncation only while it also goes
    under the length the book asks for; an over-long chapter may be
    tightened down to that length. 1806 -> 438 is still refused."""
    return min(ratio * before_words, length_words or ratio * before_words)


# ---- revisions as sentence edits
#
# Measured on run 20261216-151951-c31f: the first revision of 7 of 8 chapters
# was rejected for leaving the chapter worse. Asked to fix three findings,
# the model rewrote all 2,000 words and changed things nobody asked it to.
# The same model, given "change this sentence to that one", applied 7 of 7
# of an author's corrections and left the rest alone. So a revision is asked
# for as edits ({find, replace}) and code applies each one only where its
# `find` is in the chapter exactly once: text no edit names cannot change.

MAX_EDITS = 15
MIN_FIND_WORDS = 3           # "the" is not a place in the chapter
_QUOTE_FOLD = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"',
                             "\u201d": '"', "\u2014": "-", "\u2013": "-"})


def _folded(text):
    """`text` with quotes and dashes folded and whitespace runs collapsed,
    and for each character of the result its index in `text`."""
    out, index, space = [], [], False
    for i, ch in enumerate(text.translate(_QUOTE_FOLD)):
        if ch.isspace():
            if not space and out:
                out.append(" ")
                index.append(i)
            space = True
            continue
        space = False
        out.append(ch)
        index.append(i)
    return "".join(out), index


def _locate(text, find):
    """(start, end) of the one place `find` is in `text` (exact, or with
    quotes, dashes and spacing folded); None when absent; "many" when it is
    in more than one place."""
    if text.count(find) == 1:
        start = text.index(find)
        return start, start + len(find)
    if text.count(find) > 1:
        return "many"
    folded, index = _folded(text)
    needle = _folded(find)[0].strip()
    if not needle or folded.count(needle) == 0:
        return None
    if folded.count(needle) > 1:
        return "many"
    at = folded.index(needle)
    return index[at], index[at + len(needle) - 1] + 1


def apply_edits(text, edits):
    """Apply [{find, replace}] to `text` in order. Returns (text, applied,
    skipped): skipped is [(find, reason)] for an edit whose `find` is too
    short, not in the text, or in it more than once."""
    applied, skipped = 0, []
    for edit in edits[:MAX_EDITS]:
        if not isinstance(edit, dict):
            continue
        find = str(edit.get("find") or "")
        replace = str(edit.get("replace") or "")
        if len(find.split()) < MIN_FIND_WORDS:
            skipped.append((find, "too short to place"))
            continue
        where = _locate(text, find)
        if where is None:
            skipped.append((find, "not in the chapter"))
        elif where == "many":
            skipped.append((find, "in the chapter more than once"))
        else:
            start, end = where
            text = text[:start] + replace.strip() + text[end:]
            applied += 1
    return text, applied, skipped


def _edits_prompt(number, title, draft, lint, issues):
    return f"""You are correcting Chapter {number} ("{title}") to fix specific, verified findings, by editing only the sentences that need it.

FINDINGS TO FIX
{format_findings(lint, issues)}

CHAPTER:
{prompts.fence(draft, "chapter")}

Return JSON: {{"edits": [{{"find": "a passage copied EXACTLY from the chapter: one or more whole sentences", "replace": "what it becomes"}}]}}

Rules:
- One edit per place that must change; change as little as the fix needs.
- "find" must be copied character for character from the chapter, long enough
  to occur only once (a whole sentence at least).
- To add a missing beat or line, "find" the sentence it should follow and
  "replace" it with that same sentence followed by the new text.
- To cut a passage, "replace" it with "".
- Keep the voice; touch nothing the findings do not need.
- At most {MAX_EDITS} edits. Return ONLY the JSON."""


def _revise_by_edits(number, title, draft, lint, issues, system=None):
    """A revision as sentence edits applied in code: (revised text or None,
    a note for the chapter's diff report). None when no edit could be
    applied: the caller falls back to a rewrite."""
    try:
        raw = generate_prose(_edits_prompt(number, title, draft, lint, issues),
                             system=system, agent="editor")
        edits = extract_json_list(raw, "edits")
    except AbortRun:
        raise
    except Exception as e:
        return None, f"edits unreadable ({e})"
    if not isinstance(edits, list) or not edits:
        return None, "no edits returned"
    revised, applied, skipped = apply_edits(draft, edits)
    note = f"{applied} edit(s) applied" + (
        f", {len(skipped)} skipped (" + "; ".join(
            f'"{f[:50]}": {why}' for f, why in skipped[:4]) + ")"
        if skipped else "")
    if not applied or revised == draft:
        return None, note
    return revised, note


def _revise(number, title, draft, lint, issues, system=None):
    """Ask the model to fix specific findings in a draft."""
    length_note = ""
    wc = next((f for f in lint if f["check"] == "word_count"), None)
    if wc:
        current = word_count(draft)
        minimum = int(wc.get("minimum", 0))
        delta = max(minimum - current, 200)
        length_note = f"""
LENGTH - HARD REQUIREMENT: the draft is {current} words; the minimum is
{minimum}. You MUST return at least {minimum} words (add at least {delta} new
words). Write every beat out
in full scene: dialogue exchanges with back-and-forth, actions in sequence,
senses on the page. If a paragraph summarises what happened, dramatise it
instead. Do NOT pad: no repetition in different words, no filler modifiers,
no restating what the reader knows, no throat-clearing. Every new sentence
must add information, character, or momentum."""
    long_find = next((f for f in lint if f["check"] == "too_long"), None)
    if long_find:
        current, target = word_count(draft), int(long_find.get("target", 0))
        length_note = f"""
LENGTH - TIGHTEN: the draft is {current} words; aim for about {target}. Cut
words, not story: repetition, feelings the reader has already been shown,
beats described twice, redundant tags and filler. Keep every scene, every
event, every character who appears and every fact the chapter establishes.
Never replace a scene with a summary of it."""    # repeated after the chapter: on a long chapter, a local model follows
    # what it read last more reliably than rules 3000 words back
    kinds = ", ".join(dict.fromkeys(
        [f["check"] for f in lint] + [i["type"] for i in issues]))
    length_reminder = (f"; the result must be at least {minimum} words"
                       if wc else "")
    if long_find:
        length_reminder = (f"; tighten to about {target} words without "
                           "losing a scene, event or character")
    prompt = f"""You are revising Chapter {number} ("{title}") to fix specific, verified findings.

FINDINGS TO FIX
{format_findings(lint, issues)}
{length_note}
Rules:
- Fix ONLY the listed findings. Do not rewrite style, add scenes, or change plot beyond the fixes.
  (Exceptions: a LENGTH finding, where you add real scenes and detail - or tighten - as
  directed, and an outline_gap finding, where you add the missing beat as a short scene or
  passage.)
- For repeated_phrase findings, reword each listed phrase with fresh imagery; do not just swap one word.
- For banned words, replace them naturally; for quotas, cut the least-needed instances down to the limit.
- For continuity findings, apply the suggested fix or an equivalent minimal change.
- Keep the chapter's voice and all unaffected content intact.

CHAPTER (current draft):
{prompts.fence(draft, "chapter")}

Reminder: fix only these findings ({kinds}){length_reminder}. Return ONLY the full
revised chapter prose - every paragraph, not just the changed ones - with no
headings and no commentary."""
    revised = clean_llm_text(
        generate_prose(prompt, system=system, agent="editor"))
    if len(revised.split()) < 100:
        print(f"[EDITOR] Revision for chapter {number} too short "
              f"({len(revised.split())} words); discarding.")
        return None
    return revised


def run_editor(only=None, upto=None):
    """
    Review-and-revise loop per chapter, then a final polish pass:
      1. deterministic lint (banned words, quotas, name & chronology checks)
      2. reviewer agent (dead characters, relationship/knowledge/timeline)
      3. bounded revision rounds until findings are fixed
      4. style polish, then a final lint guard
    On any failure the best version so far is kept (nothing is ever lost).

    only: edit just this chapter number (used by the review-as-you-go loop
    in main.py); None edits every chapter not yet edited. upto: leave
    chapters after this number alone (--stop-after). Either way the
    book and lint report are rewritten at the end, so a partial book is
    always on disk.
    """
    if only is None:
        print("[EDITOR] Starting review & edit phase...")
    cfg = get_config()
    bible = STORY.get("bible") or {}
    chapters = STORY.get("chapters", [])
    drafts = STORY.get("drafts", {})
    chronology = STORY.get("chronology") or {}
    constraints = bible.get("constraints") or []
    max_rounds = int(cfg["book"]["revision_rounds"])
    edit_mode = str(cfg["book"].get("revision_mode") or "edits").lower() != "rewrite"
    target_words = int(cfg["book"]["words_per_chapter"])
    tolerance = float(cfg["book"]["word_count_tolerance"])
    min_words = int(target_words * tolerance)
    max_wc_rounds = int(cfg["book"]["extra_length_rounds"])
    max_ratio = float(cfg["book"].get("max_length_ratio") or 0)
    max_words = max_length(target_words, max_ratio)
    reviewer_on = agent_enabled("reviewer")
    reference = _bible_reference(bible)
    name_ignore = cfg["book"]["name_lint_ignore"] or []
    repetition_on = bool(cfg["book"]["repetition_lint"])
    style_cfg = cfg["book"].get("style") or {}
    character_names = [c.get("name", "") for c in bible.get("characters") or []]
    places = seed_places(STORY.get("seed", ""), bible.get("setting", ""))
    alias_map = {c["name"]: c["aliases"] for c in bible.get("characters") or []
                 if c.get("aliases")}
    # role + bible reference live in the system message (identical for every
    # call, so prompt caching applies); the chapter stays in the user message
    revise_system = (f"{prompts.REVISER}{genre.prompt_block('writer', cfg)}"
                     f"\n\nSTORY BIBLE REFERENCE\n{reference}")
    polish_system = f"{prompts.POLISHER}\n\nSTORY BIBLE REFERENCE\n{reference}"
    rules = style_rules(style_cfg, constraints)
    polish_rules = ("- Do not break these rules (they are checked after you):\n"
                    + "\n".join(f"  - {r}" for r in rules) + "\n") if rules else ""

    final = dict(STORY.get("final") or {})
    unreviewed = set(STORY.get("unreviewed") or ())
    for chapter in chapters:
        n, title = chapter["number"], chapter["title"]
        if only is not None and n != only:
            continue
        if upto is not None and n > upto:
            continue
        draft = drafts.get(n)
        if not draft:
            print(f"[EDITOR] No draft for chapter {n}; skipping.")
            continue
        if n in final:
            print(f"[EDITOR] Chapter {n}: already edited; skipping.")
            continue

        print(f"[EDITOR] Chapter {n}/{len(chapters)}: review & edit")
        original = draft
        notes = []
        earlier_texts = _earlier_bodies(n, drafts, final)
        # book.style.pov is checked by the style lint; without it, the person
        # the seed names, or third person, is held instead
        pov, pov_why = (None, "") if str(style_cfg.get("pov") or "").strip() \
            else book_pov(None, [STORY.get("seed", "")] + constraints)

        cast = chapter_cast(chapter.get("summary", ""),
                            bible.get("characters") or [])

        def full_lint(text):
            findings = lint_chapter(n, text, bible, constraints,
                                    ignore_names=name_ignore, style=style_cfg)
            for scene in (cast_finding(text, cast, bible.get("characters") or []),
                          place_finding(text, places)):
                if scene:
                    findings.append(scene)
            before = merge_states(chronology, upto=n)
            findings += check_chronology(n, text, before, alias_map)
            # dates, times, ages and durations against earlier chapters
            own = chronology.get(n) or {}
            findings += check_calendar(n, text, own.get("calendar"),
                                       before["calendar"])
            # ... and against itself: one subject, two values; a clock that
            # runs backwards
            findings += check_calendar_within(own.get("calendar"), text)
            findings += check_clock(text, own.get("clock"))
            # the day it is set on against the days counted since earlier
            # chapters that named theirs
            findings += check_story_day(n, text, chronology)
            if pov:
                slip = pov_slip_finding(text, pov, pov_why)
                if slip:
                    findings.append(slip)
            wc_find = word_count_finding(text, target_words, tolerance,
                                         max_ratio)
            if wc_find:
                findings.append(wc_find)
            if repetition_on:
                rep_find = repeated_phrase_finding(text, earlier_texts,
                                                   character_names)
                if rep_find:
                    findings.append(rep_find)
                gesture = recurring_gesture_finding(text, earlier_texts,
                                                    character_names)
                if gesture:
                    findings.append(gesture)
            echo = voice_echo_finding(text, bible.get("characters") or [])
            if echo:
                findings.append(echo)
            return findings

        print(f"[EDITOR] Chapter {n}: {word_count(draft)} words "
              f"(target {target_words}, min {min_words}"
              + (f", max {max_words}" if max_words else "") + ")")

        # ---- review & revise rounds
        lint = full_lint(draft)
        notes.append(f"lint on the draft: {len(lint)} finding(s)"
                     + ("".join(f"\n  - {f['check']}" for f in lint)))
        last_wc_expansion = word_count(draft)
        tightened = False
        made_worse = False      # a revision rejected for adding problems
        helped = False          # an accepted round that lowered the score
        redrafted = False       # the chapter is a fresh draft, not a revision
        verdict, issues = ("pass", [])
        if reviewer_on:
            print(f"[REVIEWER] Reviewing chapter {n}...")
            verdict, issues = run_reviewer(n, title, draft)
            print(f"[REVIEWER] Chapter {n}: {verdict}"
                  + (f" ({len(issues)} issues)" if issues else ""))
            notes.append(f"reviewer: {verdict}"
                         + (f" ({len(issues)} issues)" if issues else "")
                         + (" - the reply could not be read"
                            if verdict == UNREVIEWED else ""))
        else:
            print(f"[REVIEWER] disabled; deterministic lint only "
                  f"({len(lint)} findings)")

        for rnd in range(1, max_rounds + max_wc_rounds + 1):
            if not lint and not issues:
                break
            needs_length = any(f["check"] == "word_count" for f in lint)
            needs_trim = any(f["check"] == "too_long" for f in lint)
            if rnd > max_rounds and not needs_length:
                break  # extra rounds are reserved for length expansion
            if tightened and not issues and all(
                    f["check"] == "too_long" for f in lint):
                # one tightening pass: cutting harder on a second round is
                # how scenes get summarised away (quality over quantity)
                print(f"[EDITOR] Chapter {n}: still {word_count(draft)} "
                      "words after tightening; accepting.")
                notes.append(f"round {rnd}: still long after one tightening "
                             "pass; accepted")
                break
            if rnd > max_rounds:
                # keep expanding only while the revision is still growing
                wc_now = word_count(draft)
                growth = (wc_now - last_wc_expansion) \
                    / max(last_wc_expansion, 1)
                if rnd > max_rounds + 1 and growth < 0.15:
                    print(f"[EDITOR] Chapter {n}: expansion stalled at "
                          f"{wc_now} words; accepting.")
                    break
                last_wc_expansion = wc_now
            print(f"[EDITOR] Revision round {rnd}/"
                  f"{max_rounds + max_wc_rounds} for chapter "
                  f"{n}: {len(lint)} lint, {len(issues)} review issues")
            try:
                revised = None
                # length needs the whole chapter rewritten; everything else
                # is a sentence edit when book.revision_mode is "edits"
                if edit_mode and not needs_length and not needs_trim:
                    revised, how = _revise_by_edits(n, title, draft, lint,
                                                    issues, system=revise_system)
                    notes.append(f"round {rnd}: {how}"
                                 + ("" if revised is not None
                                    else "; rewrote the chapter instead"))
                if revised is None:
                    revised = _revise(n, title, draft, lint, issues,
                                      system=revise_system)
            except AbortRun:
                raise  # abort rather than silently shipping unedited chapters
            except Exception as e:
                print(f"[EDITOR] Chapter {n}: revision round {rnd} could not "
                      f"run ({e}). Kept the previous version and stopped "
                      "revising. Moving on to the polish.")
                notes.append(f"round {rnd}: revision failed ({e}); kept the "
                             "previous version and stopped revising")
                break
            if revised is None:
                _revision_rejected(n, rnd, "the model's reply was too short "
                                   "to be a chapter", notes,
                                   len(lint) + len(issues))
                break
            revised = _repair_copy(n, draft, revised, notes, f"round {rnd} revision")
            garbled = garbled_words(draft, revised)
            if garbled:
                _revision_rejected(
                    n, rnd, "it garbled some words while copying the text ("
                    + ", ".join(garbled[:5]) + ")", notes,
                    len(lint) + len(issues))
                break
            if word_count(revised) < shrink_floor(
                    word_count(draft), MIN_REVISION_RATIO, min_words):
                _revision_rejected(
                    n, rnd, f"it cut the chapter from {word_count(draft)} to "
                    f"{word_count(revised)} words, which would have lost "
                    "story", notes, len(lint) + len(issues))
                break
            # only a tightening round must keep everyone: fixing a dead
            # character who walks about removes him, so names the findings
            # mention are theirs to change
            asked = " ".join([f.get("detail", "") for f in lint]
                             + [str(i.get("description", "")) + " "
                                + str(i.get("fix", "")) for i in issues])
            lost = [m for m in dropped_names(draft, revised, character_names)
                    if not dropped_names(asked, "", [m])] if needs_trim else []
            if lost:
                _revision_rejected(
                    n, rnd, f"it removed {', '.join(lost)} from the chapter "
                    "while shortening it", notes, len(lint) + len(issues))
                break
            new_lint = full_lint(revised)
            new_verdict, new_issues = verdict, issues
            # re-read when the size moved either way: new text can carry new
            # mistakes, and cut text can be a missing outline beat
            resized = (abs(word_count(revised) - word_count(draft))
                       > REREVIEW_GROWTH * word_count(draft))
            if reviewer_on and (issues or verdict != "pass" or resized):
                # under its own name: the review file must describe the text
                # the run keeps (rewritten below if this one is accepted), and
                # a rejected revision's re-review is what explains it
                new_verdict, new_issues = run_reviewer(
                    n, title, revised, prefix=f"rereview_r{rnd}")
                if new_verdict == UNREVIEWED:
                    # an unreadable re-review is not a clean bill of health:
                    # assume the issues it was meant to confirm are still there
                    new_issues = issues
                    notes.append(f"round {rnd}: re-review could not be read; "
                                 "earlier issues assumed unfixed")
            before, after = severity(lint, issues), \
                severity(new_lint, new_issues)
            noticed, introduced = [], []
            if new_issues is not issues:
                # judge the revision on the old issues it left plus the ones
                # it caused; problems the re-review merely noticed in text
                # the revision did not touch are carried to the next round
                unresolved, introduced, noticed = compare_reviews(
                    issues, new_issues, draft, revised)
                after = severity(new_lint, unresolved + introduced)
                if noticed:
                    notes.append(f"round {rnd}: the re-review found "
                                 f"{len(noticed)} earlier problem(s) the "
                                 "first review missed; carried to the next "
                                 "round")
            if after > before:
                _revision_rejected(
                    n, rnd, "it left the chapter with more or worse problems "
                    f"than before (problem score {before} -> {after})",
                    notes, len(lint) + len(issues))
                worse = _what_got_worse(lint, new_lint, introduced
                                        if new_issues is not issues else [])
                if worse:
                    notes.append(f"round {rnd}: new in the revision: {worse}"
                                 f" (re-review: rereview_r{rnd}_chapter_"
                                 f"{n:02d}.md)")
                made_worse = True
                break
            if needs_trim:
                tightened = True
            if (after == before and not needs_trim
                    and word_count(revised) < word_count(draft)):
                # shorter is fine when it is better; shorter AND no better
                # only loses text (length no longer weighs in severity)
                _revision_rejected(
                    n, rnd, "it made the chapter shorter without fixing any "
                    "of the problems", notes, len(lint) + len(issues))
                break
            # Progress: fewer/lighter findings, or - while expanding for
            # length - more words (the word_count finding stays until the
            # minimum is reached; the stall check above bounds that).
            progress = after < before or (
                needs_length and word_count(revised) > word_count(draft)) or (
                needs_trim and word_count(revised) < word_count(draft))
            notes.append(f"round {rnd}: revision accepted (findings "
                         f"{len(lint) + len(issues)} -> "
                         f"{len(new_lint) + len(new_issues)}, severity "
                         f"{before} -> {after})")
            helped = helped or after < before
            draft, lint = revised, new_lint
            if new_issues is not issues and new_verdict != UNREVIEWED:
                write_review(n, title, new_issues)
            verdict, issues = new_verdict, new_issues
            if not progress and noticed and rnd < max_rounds:
                # nothing it was asked to fix is fixed, but the re-review
                # found problems that were there all along: one more round,
                # on those (bounded by revision_rounds)
                progress = True
            if not progress:
                # not worse, so kept - but another round on the same findings
                # would most likely do the same again: stop spending calls
                print(f"[EDITOR] Chapter {n}: revision round {rnd} was kept "
                      "but did not reduce the problems, so another round "
                      "would likely do the same. Stopped revising; moving "
                      "on to the polish.")
                notes.append(f"round {rnd}: no progress; kept the revision "
                             "and stopped revising")
                break

        if made_worse and helped:
            # Measured on run 20261216-180247-123c (sentence edits): 7
            # re-drafts after a rejected round, 6 refused (4 of them for
            # real place names), and the one kept threw away two rounds of
            # accepted edits for 13 -> 12. A chapter revising has already
            # improved is not a failed chapter; keep it.
            notes.append("no re-draft: an earlier round had already improved "
                         "the chapter")
        elif made_worse and cfg["book"].get("redraft_on_rejection", True):
            kept = draft
            draft, lint, verdict, issues = _try_redraft(
                n, title, draft, lint, verdict, issues, full_lint, notes,
                reviewer_on, min_words)
            redrafted = draft is not kept

        if lint:
            print(f"[EDITOR] Chapter {n}: {len(lint)} findings remain after "
                  f"revision (see lint_report.md)")

        # ---- final polish pass
        # The body only: the heading is ours to render, and asking the model
        # to keep one only gave it something to get wrong. The rules the lint
        # guard enforces are listed, or a polish that brings a banned phrase
        # back is thrown away whole.
        print(f"[EDITOR] Polishing chapter {n}...")
        prompt = f"""Copy-edit Chapter {n} ("{title}") below.

- Fix grammar, spelling, punctuation and clumsy phrasing; smooth a sentence
  that trips the reader.
- This is a copy-edit, not a rewrite: keep every paragraph, every event, the
  dialogue and the author's voice. Do not summarise, shorten, add scenes or
  rename anyone.
{polish_rules}
{prompts.fence(draft, "chapter")}

Return ONLY the edited chapter prose: no heading, no commentary."""
        try:
            # the heading is ours to write: whatever the model did with it
            # ("## Chapter Three", no heading at all) only the body is kept
            body = strip_heading(clean_llm_text(
                generate_prose(prompt, system=polish_system, agent="editor")))
        except AbortRun:
            raise  # abort rather than silently shipping the unpolished draft
        except Exception as e:
            print(f"[EDITOR] Chapter {n}: the polish could not run ({e}). "
                  "Kept the unpolished version as the final chapter.")
            body = draft

        if body is not draft:
            body = _repair_copy(n, draft, body, notes, "polish")
        # deterministic guard: keep whichever version has fewer lint findings
        if body is draft:
            notes.append("polish failed; kept the unpolished version")
        elif word_count(body) < shrink_floor(
                word_count(draft), MIN_POLISH_RATIO,
                target_words if max_words else 0):
            _polish_rejected(n, f"it shortened the chapter from "
                             f"{word_count(draft)} to {word_count(body)} "
                             "words", notes)
            body = draft
        elif garbled_words(draft, body):
            garbled = garbled_words(draft, body)
            _polish_rejected(n, "it garbled some words while copying the text ("
                             + ", ".join(garbled[:5]) + ")", notes)
            body = draft
        elif dropped_names(draft, body, character_names):
            lost = dropped_names(draft, body, character_names)
            _polish_rejected(n, f"it removed {', '.join(lost)} from the "
                             "chapter", notes)
            body = draft
        elif introduced_names(draft, body):
            new = introduced_names(draft, body)
            _polish_rejected(n, "it introduced names that are not in the "
                             f"story ({', '.join(new)})", notes)
            body = draft
        elif severity(full_lint(body)) > severity(full_lint(draft)):
            _polish_rejected(n, "it brought in new style or consistency "
                             "problems", notes)
            body = draft
        else:
            notes.append("polish accepted")

        if reviewer_on and verdict == UNREVIEWED:
            unreviewed.add(n)
            print(f"[EDITOR] Chapter {n}: finished WITHOUT a readable review "
                  "(see review_chapter_NN.md).")
        else:
            unreviewed.discard(n)
        set_story("unreviewed", unreviewed)
        final[n] = body
        set_story("final", final)
        save_state("final", final)
        save_state("unreviewed", sorted(unreviewed))
        note_chapter(n, edited_at=time.time(),
                     note=short_note(notes, lint, issues,
                                     reviewer_on and verdict == UNREVIEWED))
        save_interim(chapter_filename("diff", n),
                     diff_report(n, title, original, body, notes))
        save_interim(chapter_filename("edited", n),
                     render_chapter(n, title, body))
        # replace the draft in the durable per-chapter file with the
        # polished version
        save_chapter(n, title, body)
        if redrafted and only is None:
            # drafting the whole book first: the chapter's summary and story
            # facts still describe the first draft, and later chapters'
            # reviews check against them (review-as-you-go refreshes every
            # chapter after editing anyway)
            refresh_state(n)
        print(f"[EDITOR] Chapter {n} complete.")

    set_story("final", final)
    # one chapter at a time (review as you go): keep rewriting the same book
    # file, or overwrite: false would leave one numbered copy per chapter
    return finalize_book(final, reuse_path=only is not None)


def _in_book_order(bodies):
    """[(number, title, body)] for the chapters in `bodies` ({number: body}),
    in outline order."""
    titles = {c["number"]: c["title"] for c in STORY.get("chapters") or []}
    order = [n for n in titles if n in bodies]
    order += sorted(n for n in bodies if n not in titles)
    return [(n, titles.get(n, ""), bodies[n]) for n in order if bodies[n]]


# The whole-book read: how many characters of prose one call may see. A book
# that fits is read whole; a longer one is read in consecutive parts and the
# part reports are synthesised, the same shape EQ-bench's final judgement uses.
# 48k characters is about 12k tokens at the conservative 4 chars/token.
FINAL_READ_CHARS = 48000


def _final_read_budget():
    """Characters of book one whole-book read call may see."""
    window = (get_config().get("llm") or {}).get("context_window")
    if not window:
        return FINAL_READ_CHARS
    # leave room for the report and the system prompt; llm_client's startup
    # estimate is 3.5 chars/token. No floor: one above a small window made
    # every request overflow, and the read failed (and was retried) each run
    return max(1000, int(int(window) * 0.55 * 3.5))


def _all_chapters_done(bodies):
    planned = [c["number"] for c in STORY.get("chapters") or []]
    return bool(planned) and all(bodies.get(n) for n in planned)


def _pieces(text, size):
    """`text` in consecutive pieces of at most about `size` characters, cut at
    paragraph breaks, else between words."""
    pieces, current = [], ""
    for word in re.split(r"(?<=\s)(?=\S)", text):
        if current and len(current) + len(word) > size:
            cut = current.rfind("\n\n")
            if cut > size // 2:            # prefer the last paragraph break
                pieces.append(current[:cut])
                current = current[cut:].lstrip()
            else:
                pieces.append(current)
                current = ""
        current += word
    if current.strip():
        pieces.append(current)
    return [p.strip() for p in pieces if p.strip()]


def _book_chunks(chapters):
    """[(number, title, block)] in consecutive groups that fit the budget. A
    chapter longer than the budget is split over several blocks, or it alone
    would overflow the context on every run."""
    budget = _final_read_budget()
    chunks, current, size = [], [], 0
    for n, title, body in chapters:
        heading = f"## Chapter {n}: {title}\n\n"
        room = max(200, budget - len(heading) - len(" (continued)") - 2)
        parts = _pieces(body, room) if len(heading) + len(body) + 2 > budget \
            else [body]
        for i, part in enumerate(parts):
            label = heading if i == 0 else heading.replace(
                "\n\n", " (continued)\n\n", 1)
            block = f"{label}{part}\n\n"
            if current and size + len(block) > budget:
                chunks.append(current)
                current, size = [], 0
            current.append((n, title, block))
            size += len(block)
    if current:
        chunks.append(current)
    return chunks


def _read_chunk(chunk, index, total):
    """The report for one consecutive part of the book, or None on failure."""
    first, last = chunk[0][0], chunk[-1][0]
    scope = (f"chapters {first}-{last}" if first != last
             else f"chapter {first}")
    part = (f"part {index} of {total} ({scope})" if total > 1 else
            f"the complete book ({scope})")
    prompt = f"""Read {part} of a finished novel and report on it as a
developmental editor.

Judge what only the whole can show: the shape of the arc, the pacing, whether
each character's change is earned by what they do, threads left unresolved or
contradicted, beats or images that repeat, and whether the ending lands.
Name chapter numbers and quote briefly as evidence. Do not rewrite or
summarise the prose; write the report an editor would give the author.

BOOK:
{prompts.fence(''.join(block for _, _, block in chunk), 'book')}"""
    try:
        # generate_prose: a report cut off at the length limit would be saved
        # in state/ and reused for good
        return generate_prose(prompt, system=prompts.FINAL_READER,
                              agent="editor")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[EDITOR] Whole-book read failed on {scope} ({e}); "
              "the book itself is unaffected.")
        return None


def _synthesise_read(reports):
    """One report from per-part reports, or the single report unchanged."""
    if len(reports) == 1:
        return reports[0]
    prompt = """You are a developmental editor who has read a long novel in
parts. Below are the reports on each part. Combine them into ONE report on the
whole book: the arc, the pacing, the character changes, unresolved or
contradicted threads, repeated beats, and the ending. Name chapter numbers
where the part reports do. Do not list the parts or mention that the book was
read in pieces; write the report an editor would give the author.

PART REPORTS:
""" + "\n\n".join(f"### Part {i}\n{r}" for i, r in enumerate(reports, 1))
    try:
        return generate_prose(prompt, system=prompts.FINAL_READER,
                              agent="editor")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[EDITOR] Could not combine the part reports ({e}); "
              "keeping them separately.")
        return "\n\n".join(f"## Part {i}\n\n{r}"
                           for i, r in enumerate(reports, 1))


def final_read(bodies):
    """Report on the finished book as a whole (book.final_read).

    Report only: nothing here rewrites a chapter or the assembled book. Runs
    once per completed set of chapters (the report is saved in state/, so a
    resume reuses it). Returns the report, or None when it did not run.
    """
    if not bool(get_config()["book"].get("final_read", True)):
        return None
    chapters = _in_book_order(bodies)
    if not chapters or not _all_chapters_done(bodies):
        return None
    numbers = [n for n, _, _ in chapters]
    saved = STORY.get("final_read") or {}
    if saved.get("chapters") == numbers and saved.get("report"):
        return saved["report"]

    chunks = _book_chunks(chapters)
    print(f"[EDITOR] Reading the finished book as a whole "
          f"({len(chapters)} chapters"
          + (f", {len(chunks)} parts" if len(chunks) > 1 else "") + ")...")
    reports = []
    for i, chunk in enumerate(chunks, 1):
        report = _read_chunk(chunk, i, len(chunks))
        if not report:
            return None       # leave state empty so a rerun tries again
        reports.append(report.strip())
    report = _synthesise_read(reports).strip()
    record = {"chapters": numbers, "report": report, "at": time.time()}
    set_story("final_read", record)
    save_state("final_read", record)
    save_interim("final_read.md", "# Final read - the whole book\n\n"
                 + report + "\n")
    print("[EDITOR] Whole-book report written to interim/final_read.md")
    return report


# ------------------------------------------------------- the halfway read
#
# Run 20261216-203504-61f7's whole-book read found the death night given as
# Sunday the ninth in chapters 1-2 and the tenth in chapters 5 and 8, and
# chapters 4 and 7 both set on "Wednesday". By then the slip had been built
# on for six chapters. With review as you go, the first half is read once
# when it is done: the facts it has settled go to every later chapter's
# writer and reviewer, and up to MIDPOINT_FIXES contradictions between its
# chapters (each quoted, the quotes checked in code) are fixed at once by
# strict reworks, before anything else is built on them.

MIDPOINT_MIN_CHAPTERS = 4
MIDPOINT_FIXES = 2
MAX_SETTLED_FACTS = 25


def midpoint_after(chapters):
    """The chapter after which the halfway read runs (None: book too short
    or book.midpoint_read off)."""
    if not bool(get_config()["book"].get("midpoint_read", True)):
        return None
    if len(chapters) < MIDPOINT_MIN_CHAPTERS:
        return None
    return chapters[len(chapters) // 2 - 1]["number"]


def _midpoint_prompt(chunk):
    first, last = chunk[0][0], chunk[-1][0]
    return f"""Read chapters {first}-{last}, the first half of a novel still
being written, as a continuity editor. The second half will be written from
what these chapters have settled.

1. List the SETTLED FACTS later chapters must keep: which day and date each
chapter is set on and how many days pass between them, times that matter,
who was where when, who knows what and who does not yet, how many people,
ages, relationships, what objects are and where they are. One plain sentence
each, with the chapter number. Facts stated in the text, not guesses.

2. List CONTRADICTIONS between these chapters: two places that cannot both
be true (a different day, time, count, name or event). Quote both passages
exactly. Not a character lying or being wrong in what they say.

Return ONLY JSON:
{{"facts": ["Ch1: ..."], "contradictions": [{{"chapter": 5, "quote": "the
exact words in that chapter", "against_chapter": 2, "against_quote": "the
exact words in the earlier one", "instruction": "what to change in chapter 5
so both agree, in one or two sentences"}}]}}
Fix the later chapter unless the earlier one is the odd one out.

CHAPTERS:
{prompts.fence(''.join(block for _, _, block in chunk), 'book')}"""


def _read_midpoint_chunk(chunk, bodies):
    """(facts, fixes) from one part; ([], []) on an unreadable reply. A
    contradiction counts only when both quotes are in the chapters named."""
    try:
        raw = generate_with_wait(_midpoint_prompt(chunk),
                                 system=prompts.FINAL_READER, agent="editor",
                                 json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[EDITOR] The halfway read could not be used ({e}).")
        return [], []
    facts = [" ".join(str(f).split()) for f in data.get("facts") or []
             if isinstance(f, str) and f.strip()]
    fixes = []
    for item in data.get("contradictions") or []:
        if not isinstance(item, dict):
            continue
        try:
            n, m = int(item.get("chapter")), int(item.get("against_chapter"))
        except (TypeError, ValueError):
            continue
        quote = " ".join(str(item.get("quote") or "").split())
        other = " ".join(str(item.get("against_quote") or "").split())
        instruction = " ".join(str(item.get("instruction") or "").split())
        if (n not in bodies or m not in bodies or not quote or not other
                or len(instruction.split()) < 4
                or not quote_in_text(quote, bodies[n])
                or not quote_in_text(other, bodies[m])):
            continue                # evidence that is not in the book
        fixes.append({"chapter": n, "status": "pending",
                      "finding": f'Ch{n} "{quote}" against Ch{m} "{other}"',
                      "instruction": instruction})
    return facts, fixes


def midpoint_read(bodies, after):
    """Read chapters 1..after once (review as you go): save the settled
    facts for the later chapters and fix up to MIDPOINT_FIXES contradictions
    with strict reworks. Saved in state/, so a resume neither reads again
    nor applies a fix twice. Returns the record, or None."""
    record = dict(STORY.get("midpoint_read") or {})
    if record.get("after") != after:
        done = {n: b for n, b in bodies.items() if n <= after}
        chapters = _in_book_order(done)
        if not chapters:
            return None
        print(f"[EDITOR] Reading chapters 1-{after} for the facts the rest "
              "of the book must keep...")
        facts, fixes = [], []
        for chunk in _book_chunks(chapters):
            more_facts, more_fixes = _read_midpoint_chunk(chunk, done)
            facts += more_facts
            fixes += more_fixes
        merged = {}
        for fix in fixes:                       # one rework per chapter
            if fix["chapter"] in merged:
                merged[fix["chapter"]]["instruction"] += \
                    f" Also: {fix['instruction']}"
                merged[fix["chapter"]]["finding"] += f"; {fix['finding']}"
            elif len(merged) < MIDPOINT_FIXES:
                merged[fix["chapter"]] = fix
        record = {"after": after, "facts": facts[:MAX_SETTLED_FACTS],
                  "fixes": list(merged.values())}
        set_story("midpoint_read", record)
        save_state("midpoint_read", record)
        save_interim("midpoint_read.md", _midpoint_markdown(record))
        print(f"[EDITOR] Halfway read: {len(record['facts'])} settled "
              f"fact(s), {len(record['fixes'])} contradiction(s) to fix "
              "(interim/midpoint_read.md).")
    pending = [f for f in record.get("fixes") or []
               if f.get("status") == "pending"]
    if pending:
        from agents.rework import rework_chapter  # rework imports this module
        for fix in pending:
            print(f"[EDITOR] Halfway fix, chapter {fix['chapter']}: "
                  f"{fix['instruction'][:160]}")
            code = rework_chapter(fix["chapter"], fix["instruction"],
                                  strict=True)
            fix["status"] = "applied" if code == 0 else "not used"
            set_story("midpoint_read", record)
            save_state("midpoint_read", record)
        save_interim("midpoint_read.md", _midpoint_markdown(record))
    return record


def _midpoint_markdown(record):
    lines = [f"# The halfway read (chapters 1-{record['after']})", "",
             "Settled facts given to the writer and reviewer of every later "
             "chapter (book.midpoint_read):", ""]
    lines += [f"- {f}" for f in record.get("facts") or []] or ["(none)"]
    lines += ["", "## Contradictions fixed at once", ""]
    for f in record.get("fixes") or []:
        lines += [f"### Chapter {f['chapter']}: {f['status']}", "",
                  f"- Finding: {f['finding']}",
                  f"- Instruction: {f['instruction']}", ""]
    if not record.get("fixes"):
        lines.append("(none found)")
    return "\n".join(lines) + "\n"


# ------------------------------------------- acting on the whole-book report

def _fix_plan_prompt(report, chapters, limit):
    outline = "\n".join(f"{n}. {title}" for n, title, _ in chapters)
    return f"""A developmental editor has read a finished novel and written
the report below. Turn its findings into at most {limit} targeted fixes, each
one a change to ONE chapter that the author could make without rewriting the
others.

Give {limit} fixes when the report has that many a chapter can make; two
fixes may be in the same chapter (the report's most serious problems are
often in the ending).

Pick the findings that matter most to a reader and that one chapter can fix:
a repeated beat or image, an unearned change of heart, a thread left hanging
or contradicted, a weak ending to a chapter. Skip findings about the whole
arc that would need many chapters rewritten, and praise. Each instruction
says exactly what to change and where, in one to three sentences, quoting the
passage when the report does; it must not add characters or change what
later chapters rely on.

THE BOOK'S CHAPTERS:
{outline}

THE REPORT:
{prompts.fence(report, "report")}

Return ONLY a JSON object:
{{"fixes": [{{"chapter": 3, "finding": "the report's point, briefly", "instruction": "what to change in that chapter"}}]}}
Use {{"fixes": []}} when no finding can be fixed in one chapter."""


def plan_final_fixes(report, chapters, limit):
    """[{chapter, finding, instruction}] from the whole-book report, at most
    `limit` findings, every chapter one the book has. [] on any failure:
    acting on the report is a bonus, never a reason to stop.

    Findings for the same chapter become one fix (one rework with both
    instructions). Two runs asked for 2 fixes and got 1: both of the
    report's worst problems were in the last chapter, and a second fix for a
    chapter already chosen was dropped."""
    numbers = {n for n, _, _ in chapters}
    try:
        raw = generate_with_wait(_fix_plan_prompt(report, chapters, limit),
                                 system=prompts.FINAL_READER, agent="editor",
                                 json_mode=True)
        items = extract_json_list(raw, "fixes")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[EDITOR] Could not turn the whole-book report into fixes ({e}).")
        return []
    fixes, by_chapter, taken = [], {}, 0
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            n = int(item.get("chapter"))
        except (TypeError, ValueError):
            continue
        instruction = " ".join(str(item.get("instruction") or "").split())
        if n not in numbers or len(instruction.split()) < 4:
            continue
        finding = " ".join(str(item.get("finding") or "").split())
        if n in by_chapter:
            fix = by_chapter[n]
            if instruction in fix["instruction"]:
                continue
            fix["instruction"] += f" Also: {instruction}"
            fix["finding"] = "; ".join(x for x in (fix["finding"], finding) if x)
        else:
            by_chapter[n] = {"chapter": n, "instruction": instruction,
                             "finding": finding, "status": "pending"}
            fixes.append(by_chapter[n])
        taken += 1
        if taken >= limit:
            break
    return fixes


def _fixes_markdown(fixes):
    lines = ["# Acting on the whole-book report", "",
             "Fixes taken from interim/final_read.md (book.final_read_fixes). "
             "A replaced chapter's previous version is in "
             "interim/before_rework_chapter_NN_*.md.", ""]
    for f in fixes:
        lines += [f"## Chapter {f['chapter']}: {f['status']}", "",
                  f"- Finding: {f['finding'] or '(not given)'}",
                  f"- Instruction: {f['instruction']}", ""]
    return "\n".join(lines)


def act_on_final_read(bodies):
    """Turn the whole-book report into targeted chapter reworks
    (book.final_read_fixes, default 2; 0 = report only). Each fix goes through the
    rework path in strict mode (no truncation, no invented names, no
    garbled copy), so a bad one is refused and the chapter kept. The plan
    and each fix's outcome are saved with the report in state/, so a resume
    carries on where it stopped and never applies a fix twice. Returns the
    fixes ([] when none ran)."""
    limit = int(get_config()["book"].get("final_read_fixes", 2) or 0)
    record = dict(STORY.get("final_read") or {})
    if limit <= 0 or not record.get("report"):
        return []
    chapters = _in_book_order(bodies)
    if record.get("fixes") is None:
        print(f"[EDITOR] Acting on the whole-book report (up to {limit} "
              "chapter fix(es))...")
        record["fixes"] = plan_final_fixes(record["report"], chapters, limit)
        set_story("final_read", record)
        save_state("final_read", record)
        if not record["fixes"]:
            print("[EDITOR] The report holds no finding one chapter can fix.")
    pending = [f for f in record["fixes"] if f.get("status") == "pending"]
    if not pending:
        return record["fixes"]
    from agents.rework import rework_chapter    # rework imports this module
    for fix in pending:
        print(f"[EDITOR] Whole-book fix, chapter {fix['chapter']}: "
              f"{fix['instruction'][:160]}")
        code = rework_chapter(fix["chapter"], fix["instruction"], strict=True)
        fix["status"] = "applied" if code == 0 else "not used"
        set_story("final_read", record)
        save_state("final_read", record)
    save_interim("final_read_fixes.md", _fixes_markdown(record["fixes"]))
    applied = sum(f["status"] == "applied" for f in record["fixes"])
    print(f"[EDITOR] Whole-book fixes: {applied} of {len(record['fixes'])} "
          "applied (interim/final_read_fixes.md). The report describes the "
          "book before them.")
    return record["fixes"]


def finalize_book(bodies, reuse_path=False):
    """Re-emit the lint report and the assembled book. Idempotent.
    bodies: {chapter number: body text}. reuse_path: see save_book()."""
    _write_lint_report(bodies)
    saved = save_book(bodies, reuse_path=reuse_path)
    try:
        final_read(bodies)
        # a fix re-saves the book itself (agents/rework.py)
        act_on_final_read(bodies)
    except AbortRun:
        raise
    except Exception as e:      # a report must never cost the book
        print(f"[EDITOR] Whole-book read skipped ({e}).")
    return saved


def _write_lint_report(bodies):
    """Final deterministic lint report across the whole book."""
    cfg = get_config()
    bible = STORY.get("bible") or {}
    constraints = bible.get("constraints") or []
    target_words = int(cfg["book"]["words_per_chapter"])
    tolerance = float(cfg["book"]["word_count_tolerance"])
    min_words = int(target_words * tolerance)
    max_words = max_length(target_words, cfg["book"].get("max_length_ratio"))
    chapters = _in_book_order(bodies)
    full_text = "\n\n".join(render_chapter(n, t, b) for n, t, b in chapters)
    findings = lint_book(
        full_text, bible, constraints,
        cfg["book"]["name_lint_ignore"] or [],
        {n: b for n, _, b in chapters} if cfg["book"]["repetition_lint"]
        else None,
        style=cfg["book"].get("style") or {})

    # per-chapter word counts (wc -w semantics)
    counts = []
    for n, _, body in chapters:
        wc = word_count(body)
        flag = " **SHORT**" if wc < min_words else (
            " **LONG**" if max_words and wc > max_words else "")
        counts.append(f"- Chapter {n}: {wc} words{flag} (min {min_words}"
                      + (f", max {max_words}" if max_words else "") + ")")

    lines = ["# Lint Report (final book)", "",
             f"Chapters: {len(chapters)}  "
             f"Words: {word_count(full_text)}  "
             f"Target/chapter: {target_words} (min {min_words})", "",
             "## Chapter word counts", ""]
    lines += counts or ["(none)"]
    missed = sorted(n for n in STORY.get("unreviewed") or () if n in bodies)
    if missed:
        lines += ["", "## Not reviewed", "",
                  "The reviewer's reply could not be read for these chapters, "
                  "so they were not checked for continuity, outline or "
                  "constraint problems: "
                  + ", ".join(str(n) for n in missed)]
    # the last chapter's own set-ups are its ending, not loose threads
    waiting = [s for s in open_setups(STORY.get("chronology") or {})
               if not chapters or s["chapter"] < chapters[-1][0]]
    if waiting:
        lines += ["", "## Set-ups never paid off", "",
                  "Details a chapter drew attention to that no later chapter "
                  "used (as the extractor read them; a deliberate loose end "
                  "is fine):", ""]
        lines += [f'- Ch{s["chapter"]}: {s["item"]} ("{s["quote"]}")'
                  for s in waiting]
    chronology = STORY.get("chronology") or {}
    days = render_days({n: chronology[n] for n in chronology if n in bodies})
    if days:
        # the book's timeline as the extractor counted it, for the author
        lines += ["", "## Story days", "", days]
        for n, _, body in chapters:
            findings += [{**f, "detail": f"Ch{n}: {f['detail']}"}
                         for f in check_story_day(n, body, chronology)]
    lines += ["", "## Findings", ""]
    if not findings:
        lines.append("No deterministic findings. "
                     "(LLM continuity reviews are in review_chapter_NN.md)")
    else:
        lines += [f"- [{f['check']}] {f['detail']}" for f in findings]
    save_interim("lint_report.md", "\n".join(lines) + "\n")


def save_book(bodies, reuse_path=False):
    """Assemble and write the book + story bible to the output directory.
    bodies: {chapter number: body text}; headings come from the outline.

    With output.overwrite off each call normally writes a NEW numbered file.
    reuse_path=True rewrites the file this run already wrote instead, for
    callers that save the same growing book repeatedly."""
    cfg = get_config()
    out_dir = Path(cfg["output"]["directory"])
    out_dir.mkdir(parents=True, exist_ok=True)

    filename = cfg["output"]["filename"]
    out_path = out_dir / filename
    previous = STORY.get("output_path")
    if reuse_path and previous and not cfg["output"]["overwrite"]:
        out_path = Path(previous)
    elif not cfg["output"]["overwrite"] and out_path.exists():
        stem, suffix = out_path.stem, out_path.suffix or ".txt"
        i = 1
        while (out_dir / f"{stem}-{i}{suffix}").exists():
            i += 1
        out_path = out_dir / f"{stem}-{i}{suffix}"

    title = STORY.get("title") or "Untitled"
    book = (f"# {title}\n\n" + "\n\n".join(
        render_chapter(n, t, b) for n, t, b in _in_book_order(bodies)) + "\n")
    try:
        atomic_write_text(out_path, book)
        set_story("output_path", str(out_path))
        print(f"[EDITOR] Final book saved to {out_path}")
    except OSError as e:
        print(f"[EDITOR] Error saving book: {e}")
        return book

    # human-readable copy of the story bible for easy inspection
    bible = STORY.get("bible") or {}
    try:
        bible_path = out_dir / "story_bible.md"
        atomic_write_text(bible_path, format_bible_markdown(bible))
        print(f"[EDITOR] Story bible saved to {bible_path}")
    except OSError as e:
        print(f"[EDITOR] Warning: could not save story bible: {e}")

    return book
