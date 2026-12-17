"""What a rework leaves out of date: number facts the author changed.

Measured on run 20261216-130323-cc83: the author reworked chapter 1 so the
island's winter population was six, not "two hundred and forty people".
Chapter 4, written later, said "two hundred and forty people" again: the
story bible's voice sample for the policeman carried the old figure into
every prompt, and the research briefs for later chapters were written from
the old text too.

A rework is compared before and after in code: a number attached to a noun
("240 people", "eighteen hours") that the old text had and the new text
gives a different number for is a changed fact. The places later prompts are
built from are then searched for the old figure with the same noun:

- the bible's voice samples (samples of how someone talks, never canon):
  the sentence is removed;
- the lore brief of a chapter not yet written: the sentence is removed;
- anything else (a written chapter, its brief, the bible's own text, which
  can be the author's): reported, for the author to rework.

Pure functions, no LLM: agents/rework.py applies them.
"""

import re
from difflib import SequenceMatcher

from shared.consistency import _FUNCTION_WORDS

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
          "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
          "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
          "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
          "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}
_SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES) | {"dozen"}
# words between a number and its noun that do not change what is counted
_SKIP = {"more", "odd", "or", "so", "other", "old", "full", "whole", "long",
         "of", "the", "his", "her", "their", "our", "its", "extra"}
# what follows a number but is not what it counts ("at six past", "two of
# them", "one day she...")
_NOT_NOUNS = {"past", "there", "here", "then", "now", "she", "they", "you",
              "who", "which", "that", "this", "these", "those", "times",
              "another", "each", "after", "before", "again", "too", "until",
              "till", "into", "onto", "about", "said", "says", "thing",
              "things", "way", "ways", "one", "ones", "something", "nothing",
              # time words: "ten past ten last night" counts nothing
              "last", "next", "tonight", "today", "tomorrow", "yesterday",
              "sharp", "exactly", "precisely", "tonight's", "this",
              # hedges: "half eight, maybe"
              "maybe", "perhaps", "or", "roughly", "about", "around", "ish"}
SAME_SENTENCE = 0.6       # a reworded sentence, not a different one
_TOKEN_RE = re.compile(r"\d[\d,]*|[a-z]+(?:'[a-z]+)?")
_SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]*[\"'”’]?")


def _parse(words):
    """The value of a run of number words ("two hundred and forty")."""
    total, current = 0, 0
    for w in words:
        if w in _UNITS:
            current += _UNITS[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "hundred":
            current = max(current, 1) * 100
        elif w == "thousand":
            total += max(current, 1) * 1000
            current = 0
        elif w == "dozen":
            current = max(current, 1) * 12
    return total + current


def _stem(word):
    word = word.lower()
    for suffix in ("ies", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[:-len(suffix)] + ("y" if suffix == "ies" else "")
            break
    return word[:6]


def number_facts(text, with_bare=False):
    """[(value, noun stem, sentence)] for each number in `text` that counts
    a noun: "two hundred and forty people" -> (240, "people", ...). With
    `with_bare`, numbers that count nothing are listed too, noun None."""
    facts = []
    for sentence in _SENTENCE_RE.findall(str(text)):
        tokens = _TOKEN_RE.findall(sentence.lower().replace("-", " "))
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok[0].isdigit():
                value, j = int(tok.replace(",", "")), i + 1
            elif tok in _NUMBER_WORDS and tok != "dozen":
                j = i
                run = []
                while j < len(tokens) and (tokens[j] in _NUMBER_WORDS or (
                        tokens[j] == "and" and run and j + 1 < len(tokens)
                        and tokens[j + 1] in _NUMBER_WORDS)):
                    run.append(tokens[j])
                    j += 1
                value = _parse(run)
            else:
                i += 1
                continue
            k = j
            while k < len(tokens) and tokens[k] in _SKIP and k - j < 2:
                k += 1
            if k < len(tokens) and tokens[k].isalpha() and len(tokens[k]) > 2 \
                    and tokens[k] not in _NUMBER_WORDS \
                    and tokens[k] not in _FUNCTION_WORDS \
                    and tokens[k] not in _NOT_NOUNS \
                    and not tokens[k].endswith("ly"):      # adverbs
                facts.append((value, _stem(tokens[k]), sentence.strip()))
            elif with_bare:
                facts.append((value, None, sentence.strip()))
            i = max(j, i + 1)
    return facts


def changed_facts(old, new):
    """[(old value, noun, new values)]: counts of a noun the old text gave
    that the new text no longer gives, where either the new text counts the
    same noun differently, or the sentence stating it was reworded (still
    there, at least SAME_SENTENCE alike) and lost it: "one policeman for two
    hundred and forty people" -> "one policeman for an island that had
    shrunk to six". A fact cut with its whole sentence is not a change."""
    old_facts = number_facts(old)
    after = {}
    for value, noun, _ in number_facts(new):
        after.setdefault(noun, set()).add(value)
    new_sentences = [s.strip() for s in _SENTENCE_RE.findall(str(new))
                     if s.strip()]
    changes = []
    for value, noun, sentence in old_facts:
        if value in after.get(noun, ()) or any(
                c[:2] == (value, noun) for c in changes):
            continue
        if noun in after:
            changes.append((value, noun, sorted(after[noun])))
        else:
            # the reworded sentence: changed only if the number left it
            # ("Three gulls" -> "Three terns" is not a new count)
            match = max(new_sentences, default="",
                        key=lambda s: SequenceMatcher(None, sentence, s).ratio())
            if sentence not in new_sentences and match and SequenceMatcher(
                    None, sentence, match).ratio() >= SAME_SENTENCE and \
                    value not in {v for v, _, _ in
                                  number_facts(match, with_bare=True)}:
                changes.append((value, noun, []))
    return changes


def stale_sentences(text, changes):
    """The sentences of `text` that still state one of the changed facts'
    old values, as [(sentence, value, noun)]."""
    wanted = {(value, noun) for value, noun, _ in changes}
    out = []
    for value, noun, sentence in number_facts(text):
        if (value, noun) in wanted and not any(s == sentence for s, _, _ in out):
            out.append((sentence, value, noun))
    return out


def remove_sentences(text, sentences):
    """`text` without the given sentences (whitespace tidied around them)."""
    for sentence in sentences:
        text = text.replace(sentence, "", 1)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r" +([.,;:!?])", r"\1", text).strip()
