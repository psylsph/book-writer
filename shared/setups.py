"""Set-ups and pay-offs: details a chapter plants for later, tracked across
the book.

Measured on run 20261216-130323-cc83 (an 8-chapter mystery): the whole-book
read listed five details the book drew attention to and never used - a damp
cloth test "if anybody thought to try", a scrubbed stair, a padlock, an
envelope, a mug. Each chapter was written from the outline and the story so
far, and nothing told the last chapters what was still waiting.

The extractor records what each chapter plants ({item, quote}; the quote
must be in the chapter) and which of the set-ups still open it uses (by
number, from a list it is shown). The writer of the book's last chapters is
told which are still waiting, and the final lint report lists the ones the
book never used.

Pure functions, no LLM: agents/writer.py extracts and prompts,
agents/editor.py reports.
"""

MAX_SETUPS = 3            # per chapter: the details a reader expects to matter
LATE_SHARE = 1 / 3        # the last third of the book hears about open ones
MIN_LATE = 2              # ... and never fewer than the last two chapters

EXTRACT_FIELD = ('  "setups": [{"item": "a detail planted for later, in a few '
                 'words", "quote": "the exact words in the chapter"}],')
PAYOFF_FIELD = '  "payoffs": [numbers from OPEN SET-UPS],' 
EXTRACT_RULE = (
    '- setups: at most three details this chapter deliberately draws '
    'attention to that a reader will expect to matter later and that are not '
    'used up here: a clue, an object, a test someone could try, a threat, a '
    'promise. Not scenery, not a character\'s habit, rule or way of talking, '
    'and not anything already resolved in this chapter. Copy the quote '
    'exactly.')
PAYOFF_RULE = (
    '- payoffs: the numbers of the OPEN SET-UPS below that this chapter '
    'RESOLVES: the clue is examined and leads somewhere, the object is used, '
    'the test is tried, the promise kept or broken. A set-up that is only '
    'mentioned again, remembered or still pending is NOT paid off. [] if '
    'none.')


def _found(quote, text):
    flat = " ".join(str(text).split()).lower()
    quote = " ".join(str(quote).split()).lower()
    return bool(quote) and quote in flat


def normalize_setups(raw, text):
    """The extractor's set-ups for a chapter: [{item, quote}] whose quote is
    really in the chapter, at most MAX_SETUPS."""
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        item = " ".join(str(entry.get("item") or "").split())
        quote = " ".join(str(entry.get("quote") or "").split())
        if item and quote and _found(quote, text):
            out.append({"item": item[:120], "quote": quote[:300]})
        if len(out) >= MAX_SETUPS:
            break
    return out


def normalize_payoffs(raw, open_setups):
    """The extractor's pay-offs, as the open set-ups they name: numbers into
    `open_setups` (1-based). Anything else is ignored: an item the model
    paraphrased cannot be matched safely."""
    picked = []
    for value in raw if isinstance(raw, list) else []:
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= index <= len(open_setups):
            entry = open_setups[index - 1]
            key = {"item": entry["item"], "chapter": entry["chapter"]}
            if key not in picked:
                picked.append(key)
    return picked


def open_setups(chronology, upto=None):
    """Set-ups planted before chapter `upto` (all chapters when None) that
    no later chapter before it has paid off: [{item, quote, chapter}] in
    story order."""
    chapters = sorted(k for k in chronology if upto is None or k < upto)
    paid = set()
    for n in chapters:
        for payoff in (chronology[n] or {}).get("payoffs") or []:
            paid.add((payoff.get("item"), payoff.get("chapter")))
    return [{**entry, "chapter": n} for n in chapters
            for entry in (chronology[n] or {}).get("setups") or []
            if (entry["item"], n) not in paid]


def is_late(number, total):
    """True for the chapters that should start paying set-ups off."""
    late = max(MIN_LATE, int(round(total * LATE_SHARE)))
    return total > 0 and number > total - late


def render_open(setups, number, total):
    """The writer's note on set-ups still waiting ("" when none or too
    early)."""
    if not setups or not is_late(number, total):
        return ""
    listing = "; ".join(f'{s["item"]} (Ch{s["chapter"]}: "{s["quote"]}")'
                        for s in setups[-12:])
    if number >= total:
        ask = ("This is the last chapter: use each one or close it on the "
               "page, unless the outline says to leave it open.")
    else:
        ask = ("Where this chapter's outline allows, use one or more of them; "
               "do not plant new ones you cannot pay off.")
    return f"SET-UPS STILL WAITING for a pay-off: {listing}. {ask}"


def render_payoff_list(setups):
    """The numbered list the extractor picks pay-offs from."""
    return "\n".join(f"{i}. {s['item']} (Ch{s['chapter']})"
                     for i, s in enumerate(setups, 1))
