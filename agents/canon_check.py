"""Canon check: does a chapter contradict the author's own brief?

Runs as part of the review (book.review_checks: canon, agent `knowledge`).

Measured on run 20261216-151951-c31f (a mystery, 8 chapters): chapter 1 made
the narrator the 10:10 visitor the brief gives to the culprit, put the
causeway under water at the wrong hour, called the culprit's son the
victim's, and counted the island's people wrongly. The chapter review missed
all four: it compares a chapter with its outline and the earlier chapters,
and the facts it would need sit in a 1,200-word brief it reads as background.

So the brief's firm facts are listed once (`extract_canon`, at the architect
step; a run whose bible predates this gets them on first use), each with a
quote that must be in the brief. Each chapter is then asked one narrow
question per fact it touches ("does this chapter contradict: the late
visitor at ten past ten is Fiona?"), with the chapter first in the prompt so
a server with prompt caching reads it once per chapter. A "yes" counts only
with a quote that is really in the chapter, and a second, stricter call must
confirm it (the pattern of agents/knowledge_check.py, which is where the
narrow question was measured: 1 in 8 found by the broad review, every one by
the narrow call).
"""

import re

from shared import prompts
from shared.llm_client import AbortRun, generate_with_wait
from shared.llm_utils import extract_json, extract_json_list
from shared.output import chapter_filename, save_interim
from shared.resume import save_state
from shared.story import STORY, set_story
from shared.web_search import quote_in_text

MAX_FACTS = 25              # from one brief
# every fact a chapter touches is asked: a cap of 12, ranked by shared words,
# let long facts crowd out short ones, and chapter 1 of run
# 20261216-180247-123c was never asked the visit time or the causeway hours,
# the two errors the check was built for. Re-reviews stay cheap by reusing
# the answer for a fact whose sentences a revision did not touch (STORY["canon_answers"]).
MAX_FACTS_PER_CHAPTER = MAX_FACTS
MAX_ISSUES_PER_CHAPTER = 3

_SENTENCE = re.compile(r"[^.!?\n]+[.!?\"'\u201d\u2019]*")

_WORD = re.compile(r"[A-Za-z][a-z']+|\d+")
_STOP = frozenset("""
    the and for with from that this have been they them their there what when
    which will would could should about into over under after before because
    while where your his her him she was were has had are its not but all any
    some each every one two who whom then than also just only even still very
    much more most less own same other another chapter book story reader
""".split())


def _content(text):
    """Distinctive words of a fact or chapter: names, numbers, nouns."""
    words = _WORD.findall(re.sub(r"['\u2019]s\b", "", str(text)))
    return {w.lower() for w in words if len(w) > 2 or w.isdigit()} - _STOP


def _names(text):
    """Capitalised words not at the start of a sentence: names, places."""
    return {m.group(1).lower() for m in re.finditer(
        r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z]{2,})", str(text))} - _STOP


# ------------------------------------------------------------------ the facts

def _extract_prompt(seed_text):
    return f"""List the FIRM FACTS in this story brief: things every chapter must agree with.

A firm fact is specific and checkable against a chapter: who did what, who is
related to whom, where someone lives or works, a time or date, a count (how
many people, how many days), the order of events, what an object is or where
it is, and the hidden truth the story will reveal (the culprit, the method).
Not tone, style, themes or plans for how chapters should feel.

Return JSON: {{"facts": [{{"fact": "one fact in one plain sentence", "quote": "the exact words of the brief it comes from"}}]}}
At most {MAX_FACTS} facts, most important first. Copy each quote exactly.

BRIEF:
{prompts.fence(seed_text, "brief")}"""


def extract_canon(seed_text):
    """The brief's firm facts: [{fact, quote}] whose quote is in the brief.
    [] when the reply cannot be read (the check is then simply off for the
    run). AbortRun propagates."""
    try:
        raw = generate_with_wait(_extract_prompt(seed_text),
                                 system=prompts.ARCHITECT, agent="architect",
                                 json_mode=True)
        items = extract_json_list(raw, "facts")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[CANON] Could not list the brief's facts ({e}); the canon "
              "check is off for this run.")
        return []
    facts, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        fact = " ".join(str(item.get("fact") or "").split())
        quote = " ".join(str(item.get("quote") or "").split())
        if not fact or not quote or fact.lower() in seen:
            continue
        if not quote_in_text(quote, seed_text):
            continue            # a fact the brief does not say is not canon
        seen.add(fact.lower())
        facts.append({"fact": fact[:300], "quote": quote[:400]})
        if len(facts) >= MAX_FACTS:
            break
    print(f"[CANON] {len(facts)} firm fact(s) from the brief.")
    return facts


def canon_facts():
    """The run's canon (bible["canon"]), listed from the master seed the
    first time it is needed and saved with the bible, so a resumed run or a
    bible made before this check existed is asked once, not per chapter."""
    bible = STORY.get("bible") or {}
    if "canon" not in bible:
        seed = STORY.get("seed") or bible.get("seed") or ""
        bible["canon"] = extract_canon(seed) if seed.strip() else []
        set_story("bible", bible)
        save_state("bible", bible)
    return bible["canon"]


def relevant_facts(facts, draft, limit=MAX_FACTS_PER_CHAPTER):
    """The facts a chapter touches: a name in the fact the chapter also uses,
    or two of its distinctive words, most shared first. A chapter that never
    mentions the causeway is not asked about its hours."""
    words = _content(draft)
    scored = []
    for i, fact in enumerate(facts or []):
        common = _content(fact["fact"]) & words
        shared = len(common)
        if shared >= 2 or common & _names(fact["fact"]):
            scored.append((shared, i, fact))
    # most of the fact's own words first, not most words: a long fact shares
    # more words with any chapter without being more to the point
    scored = [(shared / max(1, len(_content(fact["fact"]))) * -1, i, fact)
              for shared, i, fact in scored]
    scored.sort(key=lambda t: (t[0], t[1]))
    return [fact for _, _, fact in scored[:limit]]


# ------------------------------------------------------------- the questions

def _question(number, draft, fact):
    # the chapter first: the same prefix for every fact of a chapter
    return f"""CHAPTER {number}:
{prompts.fence(draft, "chapter")}

FACT FROM THE AUTHOR'S BRIEF: {fact["fact"]}
(the brief says: "{fact["quote"]}")

First work out what the chapter shows about this fact, including what its
narration implies without saying: count the nights and days between events,
add up the people present, follow who is related to whom and where each
event happens. Then decide: does the chapter CONTRADICT the fact, so that
something in its narration or events cannot be true if the fact is true (a
different time, day, person, place, count or relationship)? A title or a
character's line that agrees with the fact does not cancel narration that
does not. These are NOT contradictions: the chapter not mentioning the
fact; keeping it hidden because the story reveals it later; a character
guessing, lying or being wrong in what they say.
Reply with JSON, in this order: {{"chapter_shows": "what the chapter shows
about the fact, in one or two sentences", "contradicts": true or false,
"quote": "the exact sentence from the chapter where it shows the
contradiction (for a wrong day or time, the sentence where the event
happens)", "why": "one short sentence"}}. If false, use "" for quote and
why."""


def _confirm(number, fact, quote, why, draft):
    """A second, stricter look at a positive: True, False, or None for an
    unreadable reply (which keeps the positive: a failed confirmation must
    not hide a real error).

    It is given the first answer's reason, not only its quote: a chapter
    that has the body found the morning after Rona's first night contradicts
    "found on her third night" across several sentences, and a second look
    shown one of them alone ("In the morning the wind had shifted north")
    rightly found nothing wrong with it and dropped a real finding. The
    chapter comes first, as in the question, so its prefix is cached."""
    prompt = f"""CHAPTER {number}:
{prompts.fence(draft, "chapter")}

FACT FROM THE AUTHOR'S BRIEF: {fact["fact"]}
A FIRST READER SAYS THE CHAPTER CONTRADICTS IT, at: "{quote}"
THEIR REASON: {why or "(none given)"}

The quote only marks where to look. Check the REASON against the chapter as
a whole: does the chapter's narration or its events really show something
that cannot be true if the fact is true? Answer false if the reason misreads
the chapter, rests on a character's guess, lie or mistake, or if the chapter
agrees with the fact.
Reply with JSON: {{"answer": true or false}}"""
    try:
        data = extract_json(generate_with_wait(
            prompt, system=prompts.KNOWLEDGE, agent="knowledge",
            json_mode=True), expect="object")
    except AbortRun:
        raise
    except Exception:
        return None
    answer = data.get("answer")
    return answer if isinstance(answer, bool) else None


def _ask(number, draft, fact):
    """One question: (result, what happened). result is {"quote", "why"}
    for a confirmed contradiction, False for none, None for an unreadable
    reply; what happened is one line for the check's log."""
    try:
        data = extract_json(generate_with_wait(
            _question(number, draft, fact), system=prompts.KNOWLEDGE,
            agent="knowledge", json_mode=True), expect="object")
    except AbortRun:
        raise
    except Exception:
        return None, "the reply could not be read"
    answer = data.get("contradicts")
    if not isinstance(answer, bool):
        return None, "the reply could not be read"
    shows = " ".join(str(data.get("chapter_shows") or "").split())
    if not answer:
        return False, "no contradiction" + (
            f" (the chapter shows: {_short(shows)})" if shows else "")
    quote = " ".join(str(data.get("quote") or "").split())
    why = " ".join(str(data.get("why") or "").split())
    said = f'"{_short(quote)}"' + (f" ({_short(why)})" if why else "")
    if not quote or not quote_in_text(quote, draft):
        # invented evidence is not a finding
        return False, f"said yes, but its quote is not in the chapter: {said}"
    confirmed = _confirm(number, fact, quote, why, draft)
    if confirmed is False:
        return False, f"said yes; the second look said no: {said}"
    note = "" if confirmed else " (the second look could not be read)"
    return {"quote": quote, "why": why}, f"CONTRADICTION{note}: {said}"


def _short(text, limit=240):
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def check_fact(number, draft, fact):
    """One question. Returns {"quote", "why"} for a confirmed contradiction,
    False for none, None for an unreadable reply."""
    return _ask(number, draft, fact)[0]


def _touching(fact, draft):
    """The chapter's sentences that share a word with the fact: what a
    revision must change before the fact's answer can change."""
    words = _content(fact["fact"])
    return frozenset(m.group(0).strip() for m in _SENTENCE.finditer(draft)
                     if _content(m.group(0)) & words)


def _ask_or_reuse(number, draft, fact):
    """_ask, unless this chapter was already checked against the fact and
    none of the sentences touching it changed since (a sentence-edit
    revision changes a handful). An unreadable answer is never reused, and a
    contradiction only while its quote is still in the chapter."""
    key = (number, fact["fact"])
    sentences = _touching(fact, draft)
    answers = STORY.setdefault("canon_answers", {})
    seen = answers.get(key)
    if seen and seen[0] == sentences and seen[1] is not None and (
            not seen[1] or quote_in_text(seen[1]["quote"], draft)):
        return seen[1], seen[2] + " (its sentences unchanged since the last " \
            "check: answer reused)"
    found, how = _ask(number, draft, fact)
    answers[key] = (sentences, found, how)
    return found, how


def _log_markdown(number, prefix, entries):
    asked = sum(1 for _, how in entries if not how.startswith("not asked")
                and not how.endswith("answer reused)"))
    reused = sum(1 for _, how in entries if how.endswith("answer reused)"))
    lines = [f"# Canon check: chapter {number} ({prefix})", "",
             f"{asked} question(s) about the brief's firm facts"
             + (f", {reused} answer(s) reused" if reused else "") + " "
             "(agents/canon_check.py). Every fact is listed with what "
             "happened to it, so a contradiction the check missed can be "
             "traced: never asked, answered no, or dropped on a second look.",
             ""]
    for fact, how in entries:
        lines += [f"- {fact['fact']}", f"  - {how}"]
    return "\n".join(lines) + "\n"


def check_chapter(number, draft, facts, prefix="review"):
    """Canon issues for chapter `number`, as reviewer-style {type,
    description, fix} dicts: at most MAX_ISSUES_PER_CHAPTER, one per quote.

    Each fact's fate goes to interim/canon_<prefix>_chapter_NN.md: a run
    flagged nothing in 370 questions while the whole-book read found a
    chapter calling a mainland woman the trust's accountant, and with no
    record of the answers nobody could say whether that fact was asked."""
    picked = relevant_facts(facts, draft)
    chosen = {id(f) for f in picked}
    touching = {id(f) for f in relevant_facts(facts, draft,
                                              limit=len(facts or []))}
    issues, quotes, entries = [], set(), []
    broken = STORY.setdefault("canon_broken", {})
    for fact in picked:
        first = broken.get(fact["fact"])
        if first is not None and first < number:
            # run 20261216-203504-61f7: once chapter 1 broke the brief's
            # night, every later chapter that followed chapter 1 "broke" it
            # too; the fix belongs at the first chapter, not in every one
            entries.append((fact, f"not asked: chapter {first} already "
                            "contradicts it; fix it there"))
            continue
        if len(issues) >= MAX_ISSUES_PER_CHAPTER:
            entries.append((fact, "not asked: the chapter already has "
                            f"{MAX_ISSUES_PER_CHAPTER} contradictions"))
            continue
        found, how = _ask_or_reuse(number, draft, fact)
        if found and found["quote"].lower() in quotes:
            how += " (same quote as an earlier fact; reported once)"
            found = None
        entries.append((fact, how))
        if first == number and found is False:
            del broken[fact["fact"]]            # fixed where it was broken
        if not found:
            continue
        broken.setdefault(fact["fact"], number)
        quotes.add(found["quote"].lower())
        issues.append({
            "type": "canon",
            "description": f'"{found["quote"]}" contradicts the author\'s '
                           f'brief: {fact["fact"]}'
                           + (f' ({found["why"]})' if found["why"] else ""),
            "fix": f"Make the chapter agree with the brief: {fact['fact']}",
        })
    for fact in facts or []:
        if id(fact) in chosen:
            continue
        entries.append((fact, "not asked: over the limit of "
                        f"{MAX_FACTS_PER_CHAPTER} questions a chapter"
                        if id(fact) in touching else
                        "not asked: the chapter shares too little with it"))
    if entries:
        save_interim(chapter_filename(f"canon_{prefix}", number),
                     _log_markdown(number, prefix, entries))
    if issues:
        print(f"[REVIEWER] Chapter {number}: {len(issues)} contradiction(s) "
              "of the author's brief.")
    return issues
