"""Knowledge check: does a character act on a secret nobody told them?

Runs as part of the review (book.review_checks: knowledge, agent `knowledge`).

The reviewer has to spot this inside one broad review of eight error types, and
on a 27B model it caught it in about one run in three. The facts it needs are
already recorded: the extractor saves `secret_revealed` events (who learned
what, in which chapter). So code does the bookkeeping and the model gets one
narrow question per (secret, chapter):

    SECRET: the letter names her heir to the chapel
    LEARNED IT: Elizabeth Hale        NOT TOLD: Tom Baker, Anna Cole
    Does any NOT-TOLD character speak or act as if they know it, without being
    told in this chapter? -> {"answer": true/false, "who": ..., "quote": ...}

A "yes" counts only when its quote is really in the chapter and `who` is one of
the characters asked about (deterministic code checks the model). Only
characters who are NAMED in the chapter are asked about, so a chapter that
leaves the outsiders out costs no call.

agents/reviewer.py calls check_chapter() and adds its issues to the review, so
the editor's revise loop handles them like any other. Measured on a 27B model
(tools/knowledge_eval.py, ROADMAP.md): it found every error in a sound case, the
broad reviewer 1 of 8, with no false positives, at about 19 s a chapter.
"""

import re

from shared import prompts
from shared.llm_client import AbortRun, generate_with_wait
from shared.llm_utils import extract_json
from shared.story_state import canonical_name, strip_title
from shared.web_search import quote_in_text


# A `secret_revealed` event that is really a private realisation ("She
# recognises...", "He learns, from Gillian asking...") is not a shared secret:
# nobody was told, so asking who else knows it only produces noise. An event
# that also tells/hides something ("...decides not to tell Stuart") stays.
# agents/writer.py's extractor prompt now asks for real secrets only; this is
# the guard for records already on disk and for a model that still adds them.
_PRIVATE = re.compile(
    r"^\s*(?:she|he|they|[A-Z][a-z]+)\s+"
    r"(?:recogni[sz]es?|reali[sz]es?|notices?|understands?|learns?|decides?|"
    r"thinks?|wonders?|remembers?|feels?|knows?)\b", re.I)
_DISCLOSURE = re.compile(
    r"\b(?:tell|tells|told|say|says|said|admit|admits|admitted|"
    r"confess|confesses|confessed|reveal|reveals|revealed|announce|announces|"
    r"announced|explain|explains|explained|mention|mentions|mentioned|"
    r"overhear|overhears|overheard|secret|secrets|hide|hides|hidden|kept|"
    r"keep|confide|confides|confided|warn|warns|warned|inform|informs|"
    r"informed)\b", re.I)


def is_private_realisation(detail):
    """True when a recorded 'secret' is only a character's private thought."""
    return bool(_PRIVATE.match(detail or "")) and not _DISCLOSURE.search(detail or "")


# Content words a verified quote must share with the secret itself. A real
# finding usually repeats a name, place or object from the secret ("heir",
# "chapel", "the letter"); a quote with no content in common ("You brought
# the spreadsheet") is the model noticing a character acting suspiciously,
# not acting on this secret. Character names are ignored, as are common
# function words and -ing forms: they match by accident. One distinctive
# shared word is enough for the planted cases in tools/knowledge_cases.py
# ("chapel"), while the noise shares only "table", "since" or "pretending".
_CONTENT = re.compile(r"[a-z]{4,}")
_STOP = frozenset("""
    that this with from have been they them their there what when which will
    would could should about into over under after before because while where
    your yours mine hers his her him she and the for not but was were has had
    are is it its you our we us i
    also just only even still very much more most less least own same other
    another any some each every all none nobody something anything nothing
    everything someone anyone everyone since until during again once then than
    now here down back away out off on in at by to of
    said says say told tell knew know knows thought think thinks
    went goes going come comes came get gets got make makes made
    take takes took give gives gave look looks looked
    want wants wanted like liked feel feels felt seem seems seemed
    could would should might must may can
    have has had having do does did done
    front table room door hand night day time thing things way ways
""".split())


def shares_secret_content(quote, detail, names=()):
    """True when a quoted sentence and the secret share a distinctive content
    word (names and common words do not count)."""
    ignored = {w for name in names for w in _CONTENT.findall(str(name).lower())}

    def content(text):
        return {w for w in _CONTENT.findall(str(text).lower())
                if w not in _STOP and w not in ignored and not w.endswith("ing")}

    return bool(content(quote) & content(detail))


# A chapter with more than this many "never told" findings is more likely to
# have a bad secret record than a chapter full of mistakes. The editor also
# caps how much the score they carry can weigh (agents/editor.py).
MAX_ISSUES_PER_CHAPTER = 3


def _variants(name, aliases):
    """The ways a chapter may name a character: the full name, the first name
    and the surname ('Dr Cole'), and the bible's declared nicknames."""
    words = strip_title(name).split()
    found = {name, strip_title(name)}
    if len(words) > 1:
        found.update(w for w in (words[0], words[-1]) if len(w) > 2)
    found.update(aliases.get(name, []))
    return sorted(v for v in found if v)


def named_in(draft, name, aliases=None):
    """True when the chapter names the character (whole word, case-sensitive
    so a dead 'Rose' does not match 'the sun rose')."""
    return any(re.search(rf"\b{re.escape(v)}\b", draft)
               for v in _variants(name, aliases or {}))


def outsiders(secret, draft, bible, dead=()):
    """Characters named in `draft` who, by the record, were never told
    `secret` (and are alive: the dead cannot act in the chapter).

    Everyone present when the secret was revealed counts as told. Without
    this, a public line ("Edith tells him, in front of the table...") records
    only the named learner, and every later chapter flags the witnesses. In
    one real run that produced 54 knowledge issues, mostly on people who
    were in the room when the "secret" was said aloud.
    """
    canon = [c["name"] for c in bible.get("characters", []) if c.get("name")]
    aliases = {c["name"]: c.get("aliases") or []
               for c in bible.get("characters", []) if c.get("name")}
    knowers = {canonical_name(w, canon, aliases)
               for w in secret.get("who") or ()}
    knowers |= {canonical_name(w, canon, aliases)
                for w in secret.get("witnesses") or ()}
    return [name for name in canon
            if name not in knowers and name not in dead
            and named_in(draft, name, aliases)]


def _prompt(secret, asked, record, number, draft):
    others = "; ".join(f"Ch{s['chapter']}: {' & '.join(s['who'])} learned "
                       f"'{s['detail']}'" for s in record if s is not secret)
    return (
        f"A secret was revealed in an earlier chapter.\n\n"
        f"SECRET (Chapter {secret['chapter']}): {secret['detail']}\n"
        f"LEARNED IT: {', '.join(secret['who'])}\n"
        f"NOT TOLD: {', '.join(asked)}\n"
        + (f"Other revelations on record: {others}\n" if others else "")
        + f"\nCHAPTER {number}:\n{draft}\n\n"
        "In this chapter, does any NOT-TOLD character speak, think or act as "
        "if they already know the secret's content, WITHOUT being told it "
        "inside this chapter? Being present when someone ELSE tells or "
        "mentions it in the chapter is fine, and so is a NOT-TOLD character "
        "who only asks about it or guesses. Reply with JSON: "
        '{"answer": true or false, "who": "the character", "quote": "the '
        'exact sentence copied from the chapter"}. If the answer is false, '
        'use "" for who and quote.')


def _confirm(secret, who, quote, draft, bible):
    """Second, stricter look at a positive before it becomes a finding.

    The first call is asked about a list of characters and a whole chapter; a
    small model can read any interaction as knowledge. This call shows it the
    quote and the chapter and asks whether the quote itself shows `who` knows
    the secret. A clear "no" drops the finding; an unreadable reply keeps it
    (a failed confirmation must not hide a real error).
    """
    prompt = f"""A first check flagged a possible knowledge error in a chapter.

SECRET (Chapter {secret['chapter']}): {secret['detail']}
LEARNED IT: {', '.join(secret['who'])}
CHARACTER: {who}
QUOTE: "{quote}"

CHAPTER:
{draft}

Does this chapter show that {who} knows the secret, or was {who} told it in
this chapter? Answer true only if the QUOTE itself shows {who} using knowledge
of the secret - not merely being present when someone else says it, asking
about it, or mentioning the same place or object for another reason.
Reply with JSON: {{"answer": true or false}}"""
    try:
        raw = generate_with_wait(
            prompt, system=prompts.with_bible(prompts.KNOWLEDGE, bible),
            agent="knowledge", json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception:
        return True
    return data.get("answer") is not False


def check_secret(secret, asked, record, number, draft, bible=None, names=()):
    """One question. Returns {"who", "quote"} when a NOT-TOLD character acts
    on the secret (quote verified against the chapter), False when not, None
    when the reply could not be read. EndpointUnavailable/AbortRun propagate.

    The bible is shown to the model when the caller has it: a character's role
    ("host", "the newcomer who arranged the evening") is often the reason they
    already know something, and without it the model treats the host as a
    stranger who was never told.
    """
    system = (prompts.with_bible(prompts.KNOWLEDGE, bible) if bible
              else prompts.KNOWLEDGE)
    try:
        raw = generate_with_wait(_prompt(secret, asked, record, number, draft),
                                 system=system, agent="knowledge",
                                 json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception:
        return None
    answer = data.get("answer")
    if not isinstance(answer, bool):
        return None
    if not answer:
        return False
    who = str(data.get("who", "")).strip()
    quote = str(data.get("quote", ""))
    if not quote_in_text(quote, draft):
        return False                      # invented evidence is not a finding
    if not shares_secret_content(quote, secret.get("detail", ""), names):
        return False                      # the quote is not about this secret
    canon = list(asked)
    who = canonical_name(who, canon)
    if who not in canon:
        return False                      # named someone we did not ask about
    if not _confirm(secret, who, quote.strip(), draft, bible):
        return False                      # a second look says it is not knowledge
    return {"who": who, "quote": quote.strip()}


def check_chapter(number, draft, cumulative, bible, unreadable=None):
    """Knowledge issues for chapter `number`, as reviewer-style
    {type, description, fix} dicts. `cumulative` is merge_states(...,
    upto=number). A secret whose question cannot be read is skipped (and
    appended to `unreadable` when a list is passed, so an evaluation can count
    it).

    At most MAX_ISSUES_PER_CHAPTER findings are reported, and the same quote
    is never counted twice: one passage can look like evidence for several
    recorded secrets, and a flood of them used to veto every revision.
    """
    issues = []
    seen = set()
    names = [n for c in bible.get("characters", [])
             for n in [c.get("name", "")] + list(c.get("aliases") or []) if n]
    record = cumulative.get("secrets") or []
    for secret in record:
        if is_private_realisation(secret.get("detail")):
            continue
        asked = outsiders(secret, draft, bible, cumulative.get("dead") or {})
        if not asked:
            continue
        found = check_secret(secret, asked, record, number, draft, bible,
                             names)
        if found is None and unreadable is not None:
            unreadable.append(secret)
        if found:
            quote = " ".join(found["quote"].split())
            key = (found["who"], quote)
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                "type": "knowledge",
                "description": f"{found['who']} acts on a secret they were "
                               f"never told (Ch{secret['chapter']}: "
                               f"{secret['detail']}): \"{found['quote']}\"",
                "fix": f"Remove {found['who']}'s knowledge of it, or have "
                       "someone tell them in the chapter first."})
            if len(issues) >= MAX_ISSUES_PER_CHAPTER:
                break
    return issues
