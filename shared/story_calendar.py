"""The story calendar: dates, clock times, ages and durations, checked in code.

Measured on run 20261216-095752-d05f (8 chapters, Qwen4-35B): the chapter
reviews and the whole-book read kept finding the same class of error. The
sale completed "on the 31st" in one chapter and "in October" in another, a
letter was posted at 8:10 and then at 9:10, and a gardener of forty years
said "nine year". A chapter review sees one chapter against summaries, so it
caught these late or not at all.

The extractor now records each chapter's calendar facts as
{subject, value, quote}. Every quote must really be in the chapter (a value
the model inferred is dropped). The first value stated for a subject stands.
A later chapter that states a different value for the same subject is a lint
finding, decided here in code: same subject by shared content words, and a
different value by the dates, times and numbers in it. A value in a different
unit ("two weeks" against "fourteen days") is not compared. The finding is
raised only while the chapter still contains the quote, so a revision that
fixes the value clears it.

Pure functions, no LLM: shared/story_state.py merges the calendar, and
agents/editor.py lints with check_calendar.
"""

import re

MAX_ENTRIES = 12          # per chapter: the facts later chapters must keep

# The extractor's prompt: the JSON field and its rule.
EXTRACT_FIELD = ('  "calendar": [{"subject": "what the date, time, age or '
                 'duration belongs to", "value": "e.g. 31 August / 9:10 / forty '
                 'years", "quote": "the exact words in the chapter"}],')
EXTRACT_RULE = (
    '- calendar: every specific date, day, clock time, age, year or length of '
    'time the chapter STATES that a later chapter must agree with (when '
    'something happens or happened, how old someone is, how long something '
    'has lasted or will take). Copy the quote exactly from the chapter. Not '
    'vague time ("later", "that evening") and nothing you infer.')

_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "has", "have", "had",
    "was", "were", "been", "will", "would", "into", "onto", "about", "when",
    "how", "long", "much", "many", "what", "which", "who", "her", "his",
    "their", "its", "she", "him", "them", "they", "there", "date", "time",
    "day", "takes", "place", "happens", "happened",
}
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": 100, "a dozen": 12,
}
_MONTHS = ("january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december")
_MONTH_ABBR = {m[:3]: m for m in _MONTHS}
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
         "sunday")
_UNITS = {"year": "year", "yr": "year", "month": "month", "week": "week",
          "fortnight": "fortnight", "day": "day", "hour": "hour",
          "minute": "minute", "min": "minute", "decade": "decade",
          "century": "century", "o'clock": "clock"}
_TIME_RE = re.compile(
    r"\b(\d{1,2})[:.](\d{2})\s*(a\.?m\.?|p\.?m\.?)?(?![\d])", re.IGNORECASE)
_HOUR_AMPM_RE = re.compile(r"\b(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)(?![a-z])",
                           re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z']+")


def _stems(subject):
    """Content-word stems of a subject: 'the sale completes' and 'completion
    of the sale' share {sale, compl}."""
    words = _WORD_RE.findall(str(subject).lower().replace("'s", ""))
    return {w[:5] for w in words if len(w) > 2 and w not in _STOPWORDS}


def same_subject(a, b):
    """True when two subjects name the same thing (shared content words)."""
    sa, sb = _stems(a), _stems(b)
    if not sa or not sb:
        return False
    shared = len(sa & sb)
    jaccard = shared / len(sa | sb)
    return jaccard >= 0.6 if shared >= 2 else jaccard == 1.0


def _clock(hour, minute, ampm):
    hour = int(hour) % 24
    if ampm:
        ampm = ampm.lower().replace(".", "")
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    return f"{hour}:{int(minute):02d}"


def value_key(value):
    """The comparable parts of a value: {times, months, days, numbers,
    units}, each a set."""
    text = " " + str(value).lower() + " "
    times = set()
    for m in _TIME_RE.finditer(text):
        times.add(_clock(m.group(1), m.group(2), m.group(3)))
    rest = _TIME_RE.sub(" ", text)
    for m in _HOUR_AMPM_RE.finditer(rest):
        times.add(_clock(m.group(1), 0, m.group(2)))
    rest = _HOUR_AMPM_RE.sub(" ", rest)
    words = _WORD_RE.findall(rest)
    months = {w for w in words if w in _MONTHS}
    months |= {_MONTH_ABBR[w] for w in words
               if w in _MONTH_ABBR and w not in ("may", "mar")}
    days = {w.rstrip("s") for w in words if w.rstrip("s") in _DAYS}
    units = set()
    for w in words:
        base = w[:-1] if w.endswith("s") and w[:-1] in _UNITS else w
        if base in _UNITS:
            units.add(_UNITS[base])
    numbers = {int(n) for n in re.findall(r"\b(\d+)(?:st|nd|rd|th)?\b", rest)}
    # "forty-one", "twenty five"
    for m in re.finditer(r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|"
                         r"ninety)[\s-](one|two|three|four|five|six|seven|"
                         r"eight|nine)\b", rest):
        numbers.add(_NUMBER_WORDS[m.group(1)] + _NUMBER_WORDS[m.group(2)])
        rest = rest.replace(m.group(0), " ")
    numbers |= {n for w, n in _NUMBER_WORDS.items()
                if re.search(rf"\b{w}\b", rest)}
    if "o'clock" in rest:
        for n in list(numbers):
            if 1 <= n <= 12:
                times.add(f"{n}:00")
    return {"times": times, "months": months, "days": days,
            "numbers": numbers, "units": units}


def values_conflict(a, b):
    """True when two values for one subject cannot both be right."""
    ka, kb = value_key(a), value_key(b)
    for part in ("times", "months", "days"):
        if ka[part] and kb[part] and not ka[part] & kb[part]:
            return True
    if ka["times"] or kb["times"]:
        return False            # the numbers are the clock time's
    if ka["units"] and kb["units"] and not ka["units"] & kb["units"]:
        return False            # two weeks / fourteen days: not compared
    return bool(ka["numbers"] and kb["numbers"]
                and not ka["numbers"] & kb["numbers"])


def _found(snippet, text):
    snippet = " ".join(str(snippet or "").split())
    if not snippet:
        return False
    if len(snippet) >= 12:
        # imported here: story_state (pure) imports this module
        from shared.web_search import quote_in_text
        return quote_in_text(snippet, text, min_chars=8)
    return snippet.lower() in " ".join(str(text).split()).lower()


def normalize_calendar(raw, text):
    """The extractor's calendar, checked against the chapter: each entry a
    {subject, value, quote} whose quote (or, without one, its value) is in
    the text. Anything else is dropped: a date the model inferred would be
    held against later chapters as if the book had said it."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        subject = " ".join(str(item.get("subject") or "").split())
        value = " ".join(str(item.get("value") or "").split())
        quote = " ".join(str(item.get("quote") or "").split())
        if not subject or not value or not _stems(subject):
            continue
        key = value_key(value)
        if not any(key[p] for p in ("times", "months", "days", "numbers")):
            continue            # nothing comparable: "that summer"
        if not (_found(quote, text) if quote else _found(value, text)):
            continue
        out.append({"subject": subject, "value": value, "quote": quote})
        if len(out) >= MAX_ENTRIES:
            break
    return out


def merge_calendar(chronology, upto=None):
    """The book's calendar so far: the FIRST value stated for each subject,
    as [{subject, value, quote, chapter}] in story order. `upto`: only
    chapters before it."""
    merged = []
    for n in sorted(k for k in chronology if upto is None or k < upto):
        for entry in (chronology[n] or {}).get("calendar") or []:
            if any(same_subject(entry["subject"], m["subject"])
                   for m in merged):
                continue
            merged.append({**entry, "chapter": n})
    return merged


def render_calendar(merged, limit=25):
    """One line for the writer's STORY FACTS ("" when empty)."""
    if not merged:
        return ""
    shown = merged[-limit:]
    return ("Calendar (dates, times, ages and durations already stated - keep "
            "to them): " + "; ".join(f"{m['subject']}: {m['value']} "
                                     f"(Ch{m['chapter']})" for m in shown))


def check_calendar(number, text, entries, merged):
    """Lint findings for chapter `number`: each of its calendar entries
    (still in `text`) whose value contradicts the value an earlier chapter
    stated for the same subject."""
    findings = []
    for entry in entries or []:
        if not _found(entry.get("quote") or entry["value"], text):
            continue            # revised away
        for earlier in merged:
            if earlier["chapter"] >= number:
                continue
            if not same_subject(entry["subject"], earlier["subject"]):
                continue
            if values_conflict(entry["value"], earlier["value"]):
                said = entry.get("quote") or entry["value"]
                before = earlier.get("quote") or earlier["value"]
                findings.append({
                    "check": "calendar",
                    "detail": f'"{said}" gives {entry["subject"]} as '
                              f'{entry["value"]}, but Ch{earlier["chapter"]} '
                              f'said {earlier["value"]} ("{before}"). Make '
                              "this chapter agree with the earlier one, "
                              "unless story time has passed to explain it.",
                })
            break               # one earlier value per subject
    return findings


# ---- the clock within one chapter
#
# The calendar compares a chapter with earlier ones; a chapter can also
# contradict itself. Run 20261216-130323-cc83's chapter 1 read a clock at
# seven and then had the ten o'clock check come "next" after a later scene,
# and neither the chapter review nor the revisions noticed. The extractor
# lists the times of day the chapter's present action passes through, and
# code checks they run forwards in the order the text gives them.

CLOCK_FIELD = ('  "clock": [{"time": "e.g. 7 pm / ten o\'clock / 21:40", "day": 1, '
               '"quote": "the exact words in the chapter"}],')
CLOCK_RULE = (
    '- clock: each time of day the chapter\'s PRESENT action reaches, when '
    'the text states it (a clock read, a bell, "by ten it was dark"), in story '
    'order. day: 1 for the chapter\'s first day, 2 once the action has moved '
    'to the next day, and so on. Not times remembered, planned, scheduled or '
    'written down (a tide table, a log entry, an appointment).')
MAX_CLOCK = 12
CLOCK_BACK_MIN = 30          # minutes: a smaller step back is rounding
CLOCK_BACK_MAX = 6 * 60      # minutes: a bigger one is more likely a new day

_EXPLICIT_RE = re.compile(r"a\.?m\b|p\.?m\b|noon|midnight|\b(1[3-9]|2[0-3]|00)[:.h]?\d\d",
                          re.IGNORECASE)


def _minutes(time):
    """(minutes after midnight, explicit) for a time of day, or None. An
    explicit time has am/pm or a 24-hour hour; 'ten o'clock' is not."""
    text = str(time).lower()
    if "midnight" in text:
        return 0, True
    if "noon" in text or "midday" in text:
        return 12 * 60, True
    explicit = bool(_EXPLICIT_RE.search(text))
    times = value_key(text)["times"]
    if len(times) == 1:
        hour, minute = (int(p) for p in next(iter(times)).split(":"))
        return hour * 60 + minute, explicit
    if times:
        return None
    # spoken: "half past six", "quarter to ten", "nearly ten", "seven"
    m = _SPOKEN_RE.search(text)
    hour = _hour(m.group("hour")) if m else None
    if hour is None:
        return None
    offset = {"half past": 30, "quarter past": 15, "quarter to": -15,
              "twenty past": 20, "ten past": 10, "five past": 5,
              "twenty to": -20, "ten to": -10, "five to": -5}.get(
                  " ".join((m.group("part") or "").split()), 0)
    if re.search(r"p\.?m\b|evening|night|afternoon", text) and hour < 12:
        hour, explicit = hour + 12, True
    elif re.search(r"a\.?m\b|morning", text):
        explicit = True
    return (hour * 60 + offset) % (24 * 60), explicit


_HOUR_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight",
               "nine", "ten", "eleven", "twelve")
_SPOKEN_RE = re.compile(
    r"(?:(?P<part>(?:half|quarter|twenty|ten|five)\s+(?:past|to))\s+)?"
    r"\b(?P<hour>" + "|".join(_HOUR_WORDS) + r"|1[0-2]|[1-9])\b")


def _hour(word):
    if word.isdigit():
        return int(word)
    return _HOUR_WORDS.index(word) + 1 if word in _HOUR_WORDS else None


def _position(quote, text):
    """Where `quote` starts in `text` (whitespace and case folded), or -1."""
    flat = " ".join(str(text).split()).lower()
    quote = " ".join(str(quote).split()).lower()
    return flat.find(quote) if quote else -1


def normalize_clock(raw, text):
    """The extractor's clock for a chapter: [{time, day, quote}] whose quote
    is in the text and whose time reads as one time of day."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        time = " ".join(str(item.get("time") or "").split())
        quote = " ".join(str(item.get("quote") or "").split())
        try:
            day = max(1, int(item.get("day") or 1))
        except (TypeError, ValueError):
            day = 1
        if not time or not quote or _minutes(time) is None:
            continue
        if _position(quote, text) < 0:
            continue            # paraphrased or invented: no place in the text
        out.append({"time": time, "day": day, "quote": quote})
        if len(out) >= MAX_CLOCK:
            break
    return out


def check_clock(text, entries):
    """Lint findings for a chapter whose clock runs backwards: two times of
    the same day, in text order, the later one earlier by more than half an
    hour and at most six hours. A time without am/pm is read on a 12-hour
    dial. Entries whose quote has been revised away are skipped."""
    placed = []
    for entry in entries or []:
        pos = _position(entry.get("quote"), text)
        if pos >= 0:
            placed.append((pos, entry))
    placed.sort(key=lambda pair: pair[0])
    findings = []
    for (_, first), (_, second) in zip(placed, placed[1:]):
        if first.get("day", 1) != second.get("day", 1):
            continue
        a, b = _minutes(first["time"]), _minutes(second["time"])
        if a is None or b is None:
            continue
        dial = 24 * 60 if a[1] and b[1] else 12 * 60
        back = (a[0] - b[0]) % dial
        if CLOCK_BACK_MIN <= back <= CLOCK_BACK_MAX:
            findings.append({
                "check": "clock",
                "detail": f'the clock runs backwards in this chapter: '
                          f'"{first["quote"]}" ({first["time"]}) comes before '
                          f'"{second["quote"]}" ({second["time"]}) on the same '
                          "day. Make the times run forwards, or make clear "
                          "that the later passage is a memory or the next day.",
            })
    return findings


def check_calendar_within(entries, text):
    """Findings for one chapter that gives the same subject two values that
    cannot both be right (both quotes still in `text`)."""
    live = [e for e in entries or []
            if _found(e.get("quote") or e["value"], text)]
    findings = []
    for i, first in enumerate(live):
        for second in live[i + 1:]:
            if same_subject(first["subject"], second["subject"]) and \
                    values_conflict(first["value"], second["value"]):
                findings.append({
                    "check": "calendar",
                    "detail": f'this chapter gives {first["subject"]} as '
                              f'{first["value"]} ("{first.get("quote") or ""}") '
                              f'and as {second["value"]} ("'
                              f'{second.get("quote") or ""}"). Make them agree.',
                })
    return findings
