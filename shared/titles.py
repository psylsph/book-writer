"""Is an outline's chapter title usable as a chapter heading?

A chapter title is not a label on a planning document: it is the heading a
reader sees, and the writer is also given it as context for the chapter. Models
put their own working notes in that slot -- a real run shipped "runs to two
movements only", "shape settled" and "[title TBC]" as chapter titles -- so the
plan is checked before anything is drafted.

The rules are deliberately blunt: a title that trips one is replaced, and a
plain "Chapter N" is always available when a replacement cannot be had.
"""

import re

MAX_WORDS = 8

# Words that only ever mark planning language, never a title. Kept to the
# unambiguous ones: "plot", "word", "beat" and "movement" are ordinary English
# ("The Gunpowder Plot", "The Last Word") and an author's title is not a bug.
PLANNING_WORDS = {"tbc", "tbd", "pov", "synopsis", "outline"}

# Counted structure ("two movements", "3 beats", "2,000 words"): a plan's
# arithmetic, not a heading.
_COUNTED = re.compile(
    r"\b(?:\d[\d,]*|one|two|three|four|five|six)\s+"
    r"(?:movements?|beats?|scenes?|words?|sections?)\b", re.IGNORECASE)

# A title that opens with one of these and runs on reads as an instruction to
# the writer ("Runs Stuart's survey section followed by ...").
VERB_OPENERS = {"runs", "continues", "covers", "opens", "closes", "follows",
                "appends", "begins", "carries", "moves", "shows", "adds",
                "creates", "returns", "uses", "ends", "sets", "gives"}

_WRAP = "*_`\"'“”‘’# \t"


def scrub(title):
    """The title as it should be printed: no markdown, no stray punctuation."""
    text = str(title or "").strip().strip(_WRAP)
    text = re.sub(r"\s+", " ", text)
    text = text.strip(_WRAP + ".;:—-")
    return text


def problems(title, seen=()):
    """Why `title` cannot be a chapter heading; empty string when it can.

    `seen` holds the casefolded titles already used by earlier chapters.
    """
    text = scrub(title)
    if not text:
        return "empty"
    if "[" in text or "]" in text or "{" in text or "}" in text:
        return "placeholder markup"
    words = text.split()
    if len(words) > MAX_WORDS:
        return f"{len(words)} words (max {MAX_WORDS})"
    lowered = [w.strip(".,;:!?").lower() for w in words]
    hits = PLANNING_WORDS.intersection(lowered)
    if hits:
        return f"planning language: {', '.join(sorted(hits))}"
    if _COUNTED.search(text):
        return "planning language: a counted structure"
    # Headings start with a capital; every working note a real run shipped
    # ("runs to two movements only", "shape settled") started lower case. Only
    # an all-lowercase first word counts: "iPhone Summer" and "eBay Lot 42" are
    # styled names, not notes.
    first = words[0].strip(_WRAP + ".,;:!?")
    if first.isalpha() and first.islower():
        return "not capitalised like a heading"
    if lowered[0] in VERB_OPENERS and len(words) > 5:
        return "reads as an instruction"
    if text.endswith(".") or ";" in text:
        return "reads as a sentence"
    if text.casefold() in seen:
        return "duplicate of an earlier chapter"
    return ""


def plain(number):
    """The heading always available when nothing better can be had."""
    return f"Chapter {number}"
