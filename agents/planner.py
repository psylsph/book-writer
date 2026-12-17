"""
Planner Agent
Produces the chapter outline.

If the seed prompt contains an explicit outline, it is honored directly
(only expanding it via the LLM when the user asks for more chapters).
Otherwise the planner generates a JSON outline from the story bible.
"""

import json
import re

from shared import prompts
from shared import titles
from shared.story import STORY, set_story
from shared.llm_utils import extract_json, extract_json_list, strip_code_fences
from shared.llm_client import AbortRun, generate_with_wait, \
    get_config
from shared.output import save_interim
from shared.resume import save_state

# "## Outline", "# Story Outline:", "Outline:" section headers
_SECTION_HEADER_RE = re.compile(
    r"^\s*#{0,4}\s*\**\s*(?:the\s+)?(?:story\s+)?outline\s*\**\s*:?\s*$",
    re.IGNORECASE,
)
# "Chapter 3: Title - summary" (number optional after we strip bullets)
_CHAPTER_LINE_RE = re.compile(
    r"^(?:[-*\u2022]\s*|\d+[.)]\s*)?\**\s*[Cc]hapter\s+(\d+)\s*\**\s*[:.\-\u2013\u2014]?\s*(.+)$"
)


def _parse_chapter_line(line):
    """Parse an explicit 'Chapter N' line into (number, title, summary) or None."""
    s = line.strip()
    if not s:
        return None
    m = _CHAPTER_LINE_RE.match(s)
    if not m:
        return None
    num, rest = int(m.group(1)), m.group(2).strip()
    rest = rest.strip("*").strip()
    rest = re.sub(r"^[:\-\u2013\u2014\s]+", "", rest).strip()
    title, summary = _split_title_summary(rest)
    if not title:
        return None
    return (num, title, summary)


def _split_title_summary(rest):
    """Split 'Title - summary' on the first separator."""
    rest = rest.strip("*").strip()
    title, summary = rest, ""
    for sep in (" - ", " \u2014 ", " \u2013 ", ": "):
        if sep in rest:
            title, summary = rest.split(sep, 1)
            break
    return title.strip().strip("*").strip(), summary.strip()


def _header_level(line):
    """Markdown heading level of a line, or None if not a heading."""
    m = re.match(r"^\s*(#{1,6})\s", line)
    return len(m.group(1)) if m else None


def _find_outline_span(lines):
    """Return the lines of the Outline section (None if there isn't one).

    The section ends at the first heading of the same or higher level; deeper
    sub-headings (e.g. '### Part One') are kept inside the span.
    """
    for idx, line in enumerate(lines):
        if _SECTION_HEADER_RE.match(line):
            level = _header_level(line) or 0
            for end in range(idx + 1, len(lines)):
                lvl = _header_level(lines[end])
                if lvl is not None and lvl <= level:
                    return lines[idx + 1:end]
            return lines[idx + 1:]
    return None


_BOLD_LINE_RE = re.compile(r"^\*\*[^*]+\*\*:?$")


def _loose_outline_span(lines):
    """The block of lines from the first 'Chapter N' line to the end of the
    last one's notes, or None. Used only when the chapter lines form one
    block: a level 1-2 heading between them means they sit in different
    sections, and their notes can't be told from the sections' text. The
    block ends at the next such heading or at a bold-only line ('**Themes:**')
    that is not itself a chapter."""
    found = [i for i, line in enumerate(lines) if _parse_chapter_line(line)]
    if len(found) < 2:
        return None
    first, last = found[0], found[-1]
    if any((_header_level(line) or 9) <= 2 for line in lines[first:last]):
        return None
    end = len(lines)
    for j in range(last + 1, len(lines)):
        line = lines[j].strip()
        if (_header_level(lines[j]) or 9) <= 2 or _BOLD_LINE_RE.match(line):
            end = j
            break
    return lines[first:end]


def _unheaded(line):
    """The line without its markdown heading marks ('### Chapter 1' ->
    'Chapter 1')."""
    return re.sub(r"^\s*#+\s*", "", line).strip()


def _parse_outline_span(span):
    """Parse the lines of an outline section into chapter dicts.

    - explicit 'Chapter N' lines are chapters
    - bare '- Title - summary' bullets are chapters ONLY when the section
      contains no explicit 'Chapter N' lines (otherwise they are treated as
      fold-in beats/notes and appended to the previous chapter)
    - deeper sub-headings (e.g. '### Part One') become 'part' labels
    - any other non-blank line is a wrapped continuation of the previous
      chapter's summary
    """
    has_numbered = any(_parse_chapter_line(_unheaded(ln)) for ln in span)
    chapters, current_part = [], ""
    for line in span:
        stripped = line.strip()
        if _header_level(line) is not None:
            # "### Chapter 1: Broken Panes" is a chapter written as a heading
            # (its summary on the lines below), not a part label: read as a
            # part, a seed's whole outline vanished and the planner wrote its own
            parsed = _parse_chapter_line(_unheaded(line))
            if parsed:
                chapters.append({"number": parsed[0], "title": parsed[1],
                                 "summary": parsed[2], "part": current_part})
            else:
                current_part = _unheaded(line)
            continue
        if not stripped:
            continue
        parsed = _parse_chapter_line(line)
        if parsed:
            chapters.append({"number": parsed[0], "title": parsed[1],
                             "summary": parsed[2], "part": current_part})
            continue
        m = re.match(r"^(?:[-*\u2022]\s*|\d+[.)]\s*)(.+)$", stripped)
        if m and not has_numbered:
            title, summary = _split_title_summary(m.group(1).strip())
            chapters.append({"number": None, "title": title,
                             "summary": summary, "part": current_part})
            continue
        if chapters:  # wrapped continuation or fold-in beat
            # "* **Plot:** ..." -> "Plot: ...": markup means nothing in a summary
            piece = re.sub(r"^(?:[-\u2022]|\*(?!\*))\s*", "", stripped)
            piece = piece.replace("**", "")
            chapters[-1]["summary"] = (chapters[-1]["summary"]
                                       + " " + piece).strip()
    return chapters


def _sanitize_numbers(chapters):
    """Ensure chapter numbers are unique and strictly increasing."""
    out, prev = [], 0
    for ch in chapters:
        n = ch.get("number")
        n = n if isinstance(n, int) and n > prev else prev + 1
        entry = {"number": n, "title": ch["title"],
                 "summary": ch.get("summary", ""),
                 "part": ch.get("part", "")}
        if str(ch.get("pov") or "").strip():
            # whose point of view, when the planner names one (multi-POV
            # books): the writer gives that character's voice sample
            entry["pov"] = str(ch["pov"]).strip()
        out.append(entry)
        prev = n
    return out


def extract_seed_outline(seed_text):
    """Pull an explicit chapter outline out of the seed prompt, if any.

    First looks for a dedicated Outline section (supporting Parts,
    wrapped summaries and fold-in beats); otherwise scans the whole seed
    for explicit 'Chapter N:' lines (requiring at least two).

    Returns a list of {"number", "title", "summary", "part"} (possibly empty).
    """
    if not seed_text:
        return []

    lines = seed_text.splitlines()

    # Pass 1: dedicated outline section
    span = _find_outline_span(lines)
    if span is not None:
        chapters = _parse_outline_span(span)
        if chapters:
            return _sanitize_numbers(chapters)

    # Pass 2: explicit "Chapter N" lines without an Outline heading (e.g. under
    # "**Plot Roadmap:**"). The lines under each one are its summary: taking
    # the chapter lines alone gave every chapter an empty summary, and the
    # seed's outline wins over the planner's, so the writer got none.
    span = _loose_outline_span(lines)
    if span is not None:
        chapters = _parse_outline_span(span)
        if len(chapters) >= 2:
            return _sanitize_numbers(chapters)
    loose = [p for p in (_parse_chapter_line(ln) for ln in lines) if p]
    if len(loose) >= 2:
        return _sanitize_numbers(
            [{"number": n, "title": t, "summary": s, "part": ""}
             for n, t, s in loose])
    return []


def _fallback_line_parse(raw):
    """Last-resort outline parsing from free-form LLM text."""
    chapters = []
    for line in strip_code_fences(raw).splitlines():
        parsed = _parse_chapter_line(line)
        if parsed:
            chapters.append({"number": parsed[0], "title": parsed[1],
                             "summary": parsed[2], "part": ""})
    return _sanitize_numbers(chapters)


# A thinking model now and then ends its turn with an empty or unusable reply
# (seen in the web GUI: two runs in a row stopped here with "empty outline"
# while the same prompt replayed by hand gave a valid one). A fresh sample is
# cheap next to stopping the whole book, so ask again before giving up.
PLANNER_ATTEMPTS = 3


def _ask_for_outline(prompt):
    """The model's outline as a list of chapter dicts, asking up to
    PLANNER_ATTEMPTS times. Raises ValueError when no reply held one."""
    for attempt in range(1, PLANNER_ATTEMPTS + 1):
        raw = generate_with_wait(prompt, system=prompts.PLANNER,
                                 agent="planner", json_mode=True)
        try:
            chapters = extract_json_list(raw, "chapters")
        except ValueError:
            # still merged with the author's fixed chapters and held to the
            # requested count by the caller, like a JSON reply
            print("[PLANNER] JSON parse failed; falling back to line parsing.")
            chapters = _fallback_line_parse(raw)
        if isinstance(chapters, list) and chapters:
            return chapters
        # keep what came back: with it gone a failure like this cannot be
        # diagnosed (the replies are not in the run log)
        save_interim(f"planner_reply_{attempt}.txt",
                     raw or "(the reply was empty)")
        print(f"[PLANNER] Reply {attempt} of {PLANNER_ATTEMPTS} held no "
              f"outline ({len(raw or '')} characters)"
              + ("; asking again." if attempt < PLANNER_ATTEMPTS else "."))
    raise ValueError("planner returned an empty outline")


def _critique_outline(bible, chapters, fixed_prefix=None):
    """One reflection pass over the model's outline (book.plan_critique).

    A plan can be structurally complete and still read like a model wrote it.
    The planner has no way to see its own habits, so a second call names them
    and revises only where they weaken the story. The author's fixed chapters
    are context and are never in the returned list. Any failure keeps the
    first outline: this pass improves a plan, it must not lose one.
    """
    if not chapters:
        return chapters
    fixed_block = ""
    if fixed_prefix:
        fixed_block = (
            "These chapters are FIXED (the author's own outline) and must "
            "not be changed:\n"
            + json.dumps([{"title": c.get("title", ""),
                           "summary": c.get("summary", "")}
                          for c in fixed_prefix], indent=2) + "\n\n")
    prompt = f"""Critique this chapter outline before the novel is written.

TITLE: {bible.get('title', '')}
GENRE: {bible.get('genre', '')}
PREMISE: {bible.get('premise', '')}

{fixed_block}THE PLAN SO FAR (the chapters you may revise):
{prompts.fence(json.dumps(chapters, indent=2), 'plan')}

Find the places where this plan has fallen into a language model's habits:
- every thread tied with a bow, a safe or over-explained ending;
- a twist or shock that exists to surprise but was never set up;
- escalation for spectacle rather than for consequence;
- characters acting to serve the plot instead of their own motives;
- a middle that repeats the same beat, or summarises instead of dramatising;
- avoiding the difficult scene the premise promises.

Revise ONLY where one of these weakens the story. Keep the author's material,
names, order and chapter count; do not add or remove chapters. If the plan is
sound, return it unchanged.

Return ONLY JSON (no fences, no commentary):
{{"critique": "2-4 sentences: what you changed and why, or why nothing changed",
  "chapters": [{{"title": "short evocative title",
                "summary": "1-2 sentences: what happens and how the arc advances"}}]}}

The chapters array must have exactly {len(chapters)} objects, in the same order."""
    try:
        raw = generate_with_wait(prompt, system=prompts.PLANNER_CRITIC,
                                 agent="planner", json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[PLANNER] Plan critique failed ({e}); keeping the first outline.")
        return chapters
    revised = data.get("chapters")
    if not isinstance(revised, list) or len(revised) != len(chapters):
        print("[PLANNER] Plan critique returned a different chapter count; "
              "keeping the first outline.")
        return chapters
    out = []
    for old, new in zip(chapters, revised):
        if not isinstance(new, dict) or not str(new.get("title", "")).strip():
            print("[PLANNER] Plan critique returned an unusable chapter; "
                  "keeping the first outline.")
            return chapters
        out.append({
            "title": str(new["title"]).strip(),
            "summary": str(new.get("summary") or old.get("summary", "")).strip(),
            "pov": old.get("pov", ""),
        })
    changed = sum(
        1 for old, new in zip(chapters, out)
        if (old.get("title"), old.get("summary"))
        != (new["title"], new["summary"]))
    critique = str(data.get("critique", "")).strip()
    save_interim("plan_critique.md",
                 "# Plan critique\n\n" + (critique or "(no comment)") + "\n\n"
                 + "## Revised outline\n\n"
                 + "\n".join(f"{i}. **{c['title']}** - {c['summary']}"
                             for i, c in enumerate(out, 1)) + "\n")
    print(f"[PLANNER] Plan critique revised {changed} of {len(out)} chapter(s)"
          + (f": {critique}" if critique else "."))
    return out


def _plan_with_llm(bible, target, fixed_prefix=None):
    """Ask the LLM for a JSON outline, honoring any fixed seed chapters."""
    characters = "\n".join(
        f"- {c.get('name', '?')}"
        + (f" ({c.get('role')})" if c.get("role") else "")
        + (f": {c.get('description')}" if c.get("description") else "")
        for c in bible.get("characters") or []
    )

    fixed_block = ""
    if fixed_prefix:
        fixed = [{"number": c["number"], "title": c["title"],
                  "summary": c["summary"]} for c in fixed_prefix]
        fixed_block = (
            "These chapters are FIXED (they come from the author's outline) "
            "and must appear first, unchanged:\n"
            + json.dumps(fixed, indent=2)
            + f"\nGenerate {target - len(fixed)} more chapters that continue the "
              "story naturally, up to the story's conclusion.\n\n"
        )

    seed = str(bible.get("seed") or STORY.get("seed") or "")
    seed_block = (f"THE AUTHOR'S BRIEF (the story material to distribute across "
                  f"the chapters):\n{prompts.fence(seed[:16000], 'brief')}\n\n"
                  if seed else "")
    answers = [c for c in bible.get("clarifications") or [] if c.get("answer")]
    answers_block = ("AUTHOR'S CLARIFICATIONS:\n" + "\n".join(
        f"- {c.get('question', '')} {c['answer']}" for c in answers) + "\n\n"
        if answers else "")
    prompt = f"""You are planning the chapter outline of a novel.

TITLE: {bible.get('title', '')}
GENRE: {bible.get('genre', '')}
PREMISE: {bible.get('premise', '')}
CHARACTERS:
{characters or '(see premise)'}

WORLD:
{bible.get('world', '')}

{seed_block}{answers_block}{fixed_block}Return ONLY a JSON object whose "chapters" list holds exactly {target} objects, one per chapter in story order:
{{"chapters": [{{"number": 1, "title": "short evocative title", "summary": "1-2 sentences: what happens and how the arc advances", "pov": "the point-of-view character's name if the book has more than one narrator, else empty"}}]}}

The chapters must form a complete dramatic arc (setup, rising action, climax, resolution).
Give every chapter its own distinct story material from the brief; do not split one scene across chapters to fill the count, and do not repeat a beat.
No markdown fences, no commentary - JSON only."""

    chapters = _ask_for_outline(prompt)

    normalized = []
    for ch in chapters:
        if not isinstance(ch, dict) or not str(ch.get("title", "")).strip():
            continue
        normalized.append({
            "title": str(ch["title"]).strip(),
            "summary": str(ch.get("summary", "")).strip(),
            "pov": str(ch.get("pov") or "").strip(),
        })
    if not normalized:
        raise ValueError("planner outline had no usable chapters")

    if get_config()["book"].get("plan_critique", True):
        normalized = _critique_outline(bible, normalized, fixed_prefix)

    if fixed_prefix:
        # the author's chapters win verbatim; the model only supplies the rest
        # (it may or may not have echoed the fixed ones back)
        extra = target - len(fixed_prefix)
        new = (normalized[len(fixed_prefix):target]
               if len(normalized) >= target else normalized[:extra])
        normalized = [dict(c) for c in fixed_prefix] + new

    # enforce the requested count
    if len(normalized) > target:
        normalized = normalized[:target]
    elif len(normalized) < target:
        print(f"[PLANNER] Warning: asked for {target} chapters, "
              f"got {len(normalized)}; continuing with {len(normalized)}.")

    return _sanitize_numbers(normalized)


def suggest_chapter_count(seed_text, bible):
    """Ask the LLM to read the seed and propose a chapter count.

    Honors any length the seed states (e.g. "novella, 5 to 10 chapters"),
    otherwise sizes the book from the story's scope and the configured
    words_per_chapter. The answer is clamped to book.min_chapters /
    book.max_chapters; on any failure book.num_chapters is used.
    """
    book = get_config()["book"]
    fallback = int(book["num_chapters"])
    lo = int(book["min_chapters"])
    hi = max(lo, int(book["max_chapters"]))
    words = int(book["words_per_chapter"])

    prompt = f"""You are planning the structure of a novel from the creative seed below.
Decide how many chapters the book should have.

- If the seed states a desired length or chapter count (e.g. "novella, 5 to 10 chapters"), stay within it.
- Otherwise size the book to the story: number of plot movements, characters and arcs.
- Each chapter will be about {words} words; choose a count that lets the story reach a satisfying conclusion at that size without padding or rushing.

Return ONLY JSON: {{"chapters": <integer>, "reason": "one sentence"}}

Creative seed:
{prompts.fence(seed_text[:6000], "brief")}
"""
    try:
        data = extract_json(
            generate_with_wait(prompt, system=prompts.PLANNER,
                               agent="planner", json_mode=True),
            expect="object")
        count = int(data["chapters"])
    except AbortRun:
        raise  # the server is down; don't plan around a guess
    except Exception as e:
        print(f"[PLANNER] Could not get a chapter-count suggestion ({e}); "
              f"using book.num_chapters = {fallback}.")
        return fallback
    clamped = min(max(count, lo), hi)
    note = f" (clamped from {count} to {lo}-{hi})" if clamped != count else ""
    print(f"[PLANNER] LLM suggests {clamped} chapters{note}: "
          f"{str(data.get('reason', '')).strip()}")
    return clamped


def _ask_for_titles(bad):
    """Replacement titles for the chapters in `bad`, or an empty dict.

    One call for all of them. Any failure returns nothing and the caller falls
    back to a plain number: a heading that reads oddly is better than a book
    that will not start.
    """
    listing = "\n".join(
        f"Chapter {ch['number']} - summary: {ch.get('summary', '')[:400]}"
        for ch, _ in bad)
    prompt = f"""The chapter headings below are unusable: each is empty, a
placeholder, too long, a repeat, or a note to the writer rather than a title.
Give every chapter a title of one to five words, the kind a reader would see
printed above the chapter.

{listing}

Return ONLY a JSON object mapping the chapter number (as a string) to its
title, for example {{"3": "Cold Water", "7": "The Long Night"}}.
No markdown fences, no commentary."""
    try:
        raw = generate_with_wait(prompt, system=prompts.PLANNER,
                                 agent="planner", json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[PLANNER] Could not get replacement titles ({e}); "
              f"falling back to plain headings.")
        return {}
    return {str(k): str(v) for k, v in (data or {}).items()
            if isinstance(v, str)}


def _repair_titles(chapters, keep=()):
    """Make every chapter heading usable before a word is drafted.

    A title is printed in the book, so a model's working note must not become
    one. Unusable ones are asked for again once; if that fails the chapter gets
    a plain "Chapter N". Returns the same list, edited in place.

    `keep` holds (number, title) pairs from the seed's own outline: the
    author's titles are verbatim, never checked or rewritten (they still
    count as taken when a later chapter is checked for a duplicate).
    """
    seen, bad = set(), []
    for ch in chapters:
        if (ch.get("number"), ch.get("title")) in keep:
            seen.add(titles.scrub(ch["title"]).casefold())
            continue
        ch["title"] = titles.scrub(ch.get("title", ""))
        problem = titles.problems(ch["title"], seen)
        if problem:
            bad.append((ch, problem))
        else:
            seen.add(ch["title"].casefold())
    if not bad:
        return chapters
    print("[PLANNER] Unusable chapter title(s): "
          + "; ".join(f"{ch['number']} ({why})" for ch, why in bad))
    replacements = _ask_for_titles(bad)
    for ch, problem in bad:
        proposed = titles.scrub(replacements.get(str(ch["number"]), ""))
        if proposed and not titles.problems(proposed, seen):
            ch["title"] = proposed
        else:
            ch["title"] = titles.plain(ch["number"])
            print(f"[PLANNER] Chapter {ch['number']}: plain heading kept "
                  f"({problem})")
        seen.add(ch["title"].casefold())
    return chapters


def _outline_markdown(chapters):
    """Human-readable outline for interim output."""
    lines = [f"# Outline ({len(chapters)} chapters)", ""]
    for ch in chapters:
        part = f"  *({ch['part']})*" if ch.get("part") else ""
        lines.append(f"{ch['number']}. **{ch['title']}**{part}")
        if ch.get("summary"):
            lines.append(f"   {ch['summary']}")
        lines.append("")
    return "\n".join(lines)


def run_planner(num_chapters=None):
    """
    Produce the chapter outline for the book.

    Priority for chapter count:
      1. explicit num_chapters argument (from --chapters / CLI)
      2. the number of chapters in the seed's own outline
      3. the LLM's suggestion after reading the seed (book.auto_chapters)
      4. config book.num_chapters

    Returns the chapter list (possibly empty on failure).
    """
    print("[PLANNER] Planning chapter outline...")
    cfg = get_config()
    bible = STORY.get("bible") or {}
    seed_outline = extract_seed_outline(STORY.get("seed", ""))

    # Resuming: keep the saved outline so chapter numbers keep matching the
    # drafts on disk (a fresh LLM suggestion/outline could differ).
    existing = STORY.get("chapters")
    if existing and num_chapters in (None, len(existing)):
        print(f"[PLANNER] Reusing the saved outline ({len(existing)} chapters).")
        return existing

    target = num_chapters
    if target is None:
        if seed_outline:
            target = len(seed_outline)
        elif cfg["book"]["auto_chapters"]:
            target = suggest_chapter_count(STORY.get("seed", ""), bible)
        else:
            target = cfg["book"]["num_chapters"]

    chapters = []
    if seed_outline:
        if len(seed_outline) >= target:
            if len(seed_outline) > target:
                print(f"[PLANNER] Seed outline has {len(seed_outline)} chapters; "
                      f"using the first {target}. "
                      f"(Run with --chapters {len(seed_outline)} to keep them all.)")
            chapters = seed_outline[:target]
            print(f"[PLANNER] Using the seed prompt's outline "
                  f"({len(chapters)} chapters).")
        else:
            print(f"[PLANNER] Seed outline has {len(seed_outline)} chapters; "
                  f"expanding to {target} with the LLM.")
            try:
                chapters = _plan_with_llm(bible, target, fixed_prefix=seed_outline)
            except AbortRun:
                raise
            except Exception as e:
                print(f"[PLANNER] Expansion failed ({e}); "
                      "keeping the seed outline as-is.")
                chapters = seed_outline
    else:
        print(f"[PLANNER] No outline found in seed; "
              f"generating {target} chapters from the story bible.")
        try:
            chapters = _plan_with_llm(bible, target)
        except AbortRun:
            raise
        except Exception as e:
            print(f"[PLANNER] Error: {e}")
            return []

    chapters = _repair_titles(chapters, keep={(c.get("number"), c.get("title"))
                                              for c in seed_outline or ()})
    set_story("chapters", chapters)
    save_state("outline", chapters)
    save_interim("outline.md", _outline_markdown(chapters))
    print(f"[PLANNER] Outline ready ({len(chapters)} chapters):")
    for ch in chapters:
        print(f"  {ch['number']}. {ch['title']}"
              + (f" - {ch['summary'][:70]}" if ch.get("summary") else ""))
    return chapters
