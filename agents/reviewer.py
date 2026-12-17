"""
Reviewer Agent
Reviews each chapter draft on up to five axes (book.review_checks):

  continuity   against the accumulated story state (who is alive, who has met
               whom, relationship progression, timeline) plus the story bible
  outline      does the chapter actually deliver the beats its outline entry
               and lore brief promise?
  constraints  does it obey the author's rules that a word-counting linter
               cannot check (point of view, tense, content and style rules)?
  knowledge    does anyone act on a secret nobody told them? (its own narrow
               call per recorded secret: agents/knowledge_check.py)
  canon        does it contradict a firm fact of the author's brief? (one narrow
               call per fact the chapter touches: agents/canon_check.py)

Returns a structured verdict + issues; the editor agent feeds the findings
into bounded revision rounds.
"""

import re

from agents import canon_check, knowledge_check
from shared import genre, prompts
from shared.story import STORY, render_settled
from shared.llm_client import (AbortRun, generate_with_wait,
                               get_config)
from shared.llm_utils import extract_json
from shared.web_search import quote_in_text
from shared.output import chapter_filename, save_interim
from shared.story_calendar import render_days
from shared.story_state import (merge_states, render_story_facts,
                                render_story_so_far)

# the three the broad review prompt covers, then the separate narrow calls
PROMPT_CHECKS = ("continuity", "outline", "constraints")
ALL_CHECKS = PROMPT_CHECKS + ("knowledge", "canon")
# canon is opt-in: on run 20261216-203504-61f7 it asked 395 questions on
# chapters 4-8 (about 2.5 minutes a chapter) and confirmed none, while the
# whole-book read found the same muddled death night and more. A replay
# caught chapter 1's "third night" twice, so it stays for those who want it.
DEFAULT_CHECKS = tuple(c for c in ALL_CHECKS if c != "canon")
# run_reviewer()'s verdict when the reply could not be read
UNREVIEWED = "unreviewed"

CONTINUITY_TYPES = ("dead_resurrection", "relationship_regression",
                    "relationship_leap", "knowledge", "timeline", "setting")
_TYPES_BY_CHECK = {"continuity": CONTINUITY_TYPES,
                   "outline": ("outline_gap",),
                   "constraints": ("constraint",)}

_CONTINUITY_CHECKS = """\
1. DEAD RESURRECTION: a character who died earlier acting, speaking, or being present as alive (memories/dreams/dialogue ABOUT them are fine).
2. RELATIONSHIP REGRESSION: characters who have already met (see facts) acting like strangers, or intimate characters suddenly formal/distant without cause - e.g. reintroducing themselves, "pleased to meet you", surprise at knowing each other, or lovers who forget their history.
3. RELATIONSHIP LEAP: characters closer/more intimate than their recorded state allows (they cannot be lovers if they only met last chapter with no escalation shown).
4. KNOWLEDGE ERRORS: a character knowing a secret that was never revealed to them, or forgetting something they personally witnessed.
5. TIMELINE ERRORS: impossible ordering, time of day/date contradicting the timeline, injuries healed instantly, day/night mismatches.
6. SETTING ERRORS: characters in places they cannot have reached, or locations contradicting earlier chapters."""

_OUTLINE_CHECK = """\
OUTLINE_GAP: a key beat or event that the CHAPTER OUTLINE or its plot beats require is ENTIRELY ABSENT from the draft, or the chapter does not end where the outline says it should. A beat that is present but brief or understated is NOT a gap. Name the missing beat and say where a short passage could deliver it."""

_CONSTRAINT_CHECK = """\
CONSTRAINT: the draft breaks one of the AUTHOR CONSTRAINTS below in a way a word counter cannot detect - point of view, tense, content rules, style rules. Skip mechanical rules (banned words, quotas); a linter checks those. Quote the offending passage and say how to fix it."""


# Quoted spans in an issue's description: "..." or curly quotes, 15+ chars
# (shorter ones are single words or titles, not evidence).
_QUOTED = re.compile(r"\"([^\"]{15,})\"|\u201c([^\u201d]{15,})\u201d")


def quotes_found(description, draft):
    """False when the description quotes the draft but NONE of its quotes
    is really in it - the reviewer invented the evidence. True otherwise,
    including when there is no quote at all (an outline gap describes
    something absent, so it has nothing to quote). One real quote is enough:
    a reviewer may also quote the outline or a rule it compares against."""
    quotes = [a or b for a, b in _QUOTED.findall(description)]
    if not quotes:
        return True
    return any(quote_in_text(q, draft) for q in quotes)


def _chapter_quotes(issue, text):
    """The quotes in an issue's description that are in `text`."""
    return [q for q in (a or b for a, b in _QUOTED.findall(
        str(issue.get("description", "")))) if quote_in_text(q, text)]


def _overlap(quotes, others):
    """Two issues quote the same passage (one quote contains the other)."""
    norm = [" ".join(q.lower().split()) for q in others]
    return any(a in b or b in a for q in quotes
               for a in [" ".join(q.lower().split())] for b in norm)


def compare_reviews(old_issues, new_issues, before, after):
    """Line up two reviews of a chapter revised from `before` to `after`.

    A re-review is a fresh sample: it finds some problems the first review
    missed, so counting findings could not tell "fixed both, found two more"
    from "fixed nothing" (a run stopped such chapters as "no progress", and
    rejected others as "worse", leaving the newly found problems unfixed).
    The quotes tell them apart, in code. Returns (unresolved, introduced,
    noticed):

    - unresolved: old issues still standing. One that quotes the chapter is
      resolved when its quoted text is gone from `after`; one with no quote
      (an outline gap) stands while the re-review reports an unquoted issue
      of the same type, and that new issue is the same one, not counted twice
    - noticed: new issues quoting only text `before` already had that no
      old issue quoted: problems the revision did not cause. An old issue
      re-reported (it shares a quote with one) is neither: it is counted
      once, as unresolved
    - introduced: every other new issue
    """
    unresolved = []
    unquoted_new = [i for i in new_issues if not _chapter_quotes(i, after)]
    paired = []
    for issue in old_issues:
        quoted = _chapter_quotes(issue, before)
        if quoted:
            if any(quote_in_text(q, after) for q in quoted):
                unresolved.append(issue)
            continue
        twin = next((i for i in unquoted_new if i.get("type") == issue.get("type")
                     and not any(i is p for p in paired)), None)
        if twin is not None:
            paired.append(twin)
            unresolved.append(issue)
    old_quotes = [_chapter_quotes(i, before) for i in old_issues]
    introduced, noticed = [], []
    for issue in new_issues:
        if any(issue is p for p in paired):
            continue
        quoted = _chapter_quotes(issue, after)
        if quoted and all(quote_in_text(q, before) for q in quoted):
            if not any(_overlap(quoted, earlier) for earlier in old_quotes):
                noticed.append(issue)
        else:
            introduced.append(issue)
    return unresolved, introduced, noticed


def enabled_checks():
    """book.review_checks as an ordered tuple of known names (default
    DEFAULT_CHECKS: every check but the opt-in canon)."""
    wanted = get_config()["book"]["review_checks"]
    if isinstance(wanted, str):
        wanted = [wanted]
    names = [str(w).strip().lower() for w in wanted or ()]
    chosen = tuple(c for c in ALL_CHECKS if c in names)
    return chosen or DEFAULT_CHECKS


def _build_prompt(number, title, draft, checks, bible):
    chronology = STORY.get("chronology") or {}
    parts = ["Review this chapter draft. Report only real, specific "
             "problems of the kinds listed below; style opinions are not "
             "problems."]
    types = []

    if "continuity" in checks:
        prior = merge_states(chronology, upto=number)  # earlier chapters only
        window = int(get_config()["book"]["summary_window"])
        recap = render_story_so_far(
            {n: s.get("summary", "") for n, s in chronology.items()},
            before=number, window=window) or "(first chapter)"
        days = render_days(chronology, upto=number)
        settled = render_settled(number)
        if settled:
            days = (days + "\n" if days else "") + settled
        parts.append(f"STORY FACTS BEFORE THIS CHAPTER\n"
                     f"{render_story_facts(prior)}"
                     + (f"\n{days}" if days else "") + "\n\n"
                     f"Chapter summaries so far:\n{recap}")
        types += CONTINUITY_TYPES

    if "outline" in checks:
        chapter = next((c for c in STORY.get("chapters") or []
                        if c["number"] == number), {})
        brief = (STORY.get("research") or {}).get(number, "")
        parts.append(f"CHAPTER OUTLINE (what this chapter must deliver)\n"
                     f"{chapter.get('summary') or '(none given)'}"
                     + (f"\n\nLORE BRIEF (plot beats to hit)\n{brief[:1800]}"
                        if brief else ""))
        types.append("outline_gap")

    if "constraints" in checks:
        rules = bible.get("constraints") or []
        parts.append("AUTHOR CONSTRAINTS\n" + (
            "\n".join(f"- {r}" for r in rules) if rules else
            "(none listed; follow the style notes in the story bible)"))
        types.append("constraint")

    parts.append(f'CHAPTER {number} DRAFT TO REVIEW ("{title}"):\n'
                 + prompts.fence(draft, "chapter"))

    checklist = []
    if "continuity" in checks:
        checklist.append("CONTINUITY failures:\n" + _CONTINUITY_CHECKS)
    if "outline" in checks:
        checklist.append(_OUTLINE_CHECK)
    if "constraints" in checks:
        checklist.append(_CONSTRAINT_CHECK)
    parts.append("Check for these specific failures:\n\n"
                 + "\n\n".join(checklist))
    parts.append(
        'Return ONLY JSON (no fences):\n'
        '{"verdict": "pass" or "revise",\n'
        ' "issues": [{"type": "' + "|".join(types) + '", "description": '
        '"what exactly is wrong, with quotes", "fix": "the minimal change '
        'that fixes it"}]}\n\n'
        "Only report real problems with the material above. Empty issues + "
        '"pass" if the chapter is sound.')
    return "\n\n".join(parts)


def _reviewer_role():
    """The reviewer's role prompt, with the genre profile's checks."""
    return prompts.REVIEWER + genre.prompt_block("reviewer")


def _prompt_issues(number, draft, prompt, bible, disabled):
    """One read by the reviewer: its issues whose quotes are in the chapter.
    Raises when the reply cannot be read."""
    raw = generate_with_wait(
        prompt, system=prompts.with_bible(_reviewer_role(), bible),
        agent="reviewer", json_mode=True)
    data = extract_json(raw, expect="object")
    issues = []
    for issue in data.get("issues") or []:
        if isinstance(issue, dict) and issue.get("description"):
            kind = str(issue.get("type", "continuity")).strip()
            if kind in disabled:
                continue
            if not quotes_found(str(issue["description"]), draft):
                # deterministic code checks the model: a finding whose
                # evidence is not in the chapter would send a sound chapter
                # back for revision
                print(f"[REVIEWER] Chapter {number}: ignored a {kind} issue "
                      "whose quotes are not in the chapter.")
                continue
            issues.append({
                "type": kind,
                "description": str(issue["description"]).strip(),
                "fix": str(issue.get("fix", "")).strip(),
            })
    return issues


def merge_issues(issues, more, draft):
    """Add to `issues` (in place) each issue of `more` that is not already
    there: one quoting a passage no kept issue quotes, or an unquoted one
    (an outline gap) of a type no kept unquoted issue has. Returns how many
    were added."""
    added = 0
    for issue in more:
        quotes = _chapter_quotes(issue, draft)
        if quotes:
            seen = any(_overlap(quotes, _chapter_quotes(i, draft))
                       for i in issues)
        else:
            seen = any(i["type"] == issue["type"]
                       and not _chapter_quotes(i, draft) for i in issues)
        if not seen:
            issues.append(issue)
            added += 1
    return added


def review_chapter(number, title, draft, save_review=True, prefix="review"):
    """Review one chapter draft (see the module docstring for the checks).

    Returns (verdict, issues) where verdict is "pass" or "revise" and issues
    is a list of {type, description, fix} dicts. Raises when the model's
    answer cannot be read (and EndpointUnavailable when the server is down);
    run_reviewer() turns the former into UNREVIEWED so a bad reply never blocks a
    run, but an evaluation needs to tell the two apart.

    save_review=False leaves the run's own review_chapter_NN.md alone; --recheck
    writes its own files so a re-review cannot overwrite what the run recorded.
    `prefix` names the file it writes (review_chapter_NN.md by default).
    """
    bible = STORY.get("bible") or {}
    checks = enabled_checks()
    prompt = _build_prompt(number, title, draft, checks, bible)
    # issue types that belong to a check that is switched off are dropped
    disabled = {t for check, types in _TYPES_BY_CHECK.items()
                if check not in checks for t in types}

    issues = _prompt_issues(number, draft, prompt, bible, disabled)
    passes = int(get_config()["book"].get("review_passes") or 1)
    if prefix == "review" and passes > 1:
        for _ in range(passes - 1):
            # a second read of the same chapter: the re-reviews of run
            # 20261216-180247-123c found 1-3 problems the first review had
            # missed in nearly every round, so revising became a chase
            try:
                more = _prompt_issues(number, draft, prompt, bible, disabled)
            except AbortRun:
                raise
            except Exception as e:      # the first read stands on its own
                print(f"[REVIEWER] Chapter {number}: the second read could "
                      f"not be used ({e}); keeping the first.")
                break
            added = merge_issues(issues, more, draft)
            if added:
                print(f"[REVIEWER] Chapter {number}: the second read found "
                      f"{added} more issue(s).")
    if "knowledge" in checks and not any(i["type"] == "knowledge"
                                         for i in issues):
        # one narrow question per recorded secret; the broad review above
        # caught this in 1 of 8 tries. AbortRun propagates; an unreadable
        # reply for one secret just skips that secret.
        issues += knowledge_check.check_chapter(
            number, draft, merge_states(STORY.get("chronology") or {},
                                        upto=number), bible)
    if "canon" in checks:
        # one narrow question per fact of the author's brief the chapter
        # touches (agents/canon_check.py)
        issues += canon_check.check_chapter(number, draft,
                                            canon_check.canon_facts(),
                                            prefix=prefix)
    verdict = "revise" if issues else "pass"
    scope = ", ".join(checks)
    if save_review:
        _write_review(number, title, issues, scope, prefix)
    return verdict, issues


def write_review(number, title, issues, prefix="review"):
    """Record `issues` as chapter `number`'s review: the editor calls this when
    it adopts a re-draft reviewed under another name."""
    _write_review(number, title, issues, ", ".join(enabled_checks()), prefix)


def _write_review(number, title, issues, scope, prefix):
    """Write one chapter's review file (shared by the run and --recheck)."""
    if not issues:
        save_interim(chapter_filename(prefix, number),
                     f"# Review - Chapter {number}: {title}\n\n"
                     f"**Verdict: PASS** - no issues found "
                     f"(checked: {scope}).\n")
    else:
        body = "\n".join(
            f"- **[{i['type']}]** {i['description']}"
            + (f"\n  Fix: {i['fix']}" if i["fix"] else "")
            for i in issues)
        save_interim(chapter_filename(prefix, number),
                     f"# Review - Chapter {number}: {title}\n\n"
                     f"**Verdict: REVISE** ({len(issues)} issues; "
                     f"checked: {scope})\n\n{body}\n")


def recheck_book():
    """Re-run the enabled checks over the saved chapters; report only.

    The --recheck entry point: nothing is re-drafted, revised or saved over
    the run's own state. The per-chapter reviews go to recheck_chapter_NN.md
    (so review_chapter_NN.md still shows what the run decided at the time) and
    a summary to recheck_report.md. Returns an exit code.
    """
    final = STORY.get("final") or {}
    chapters = STORY.get("chapters") or []
    if not chapters or not final:
        print("[RECHECK] The saved run has no finished chapters to check.")
        return 1
    checks = ", ".join(enabled_checks())
    lines = ["# Recheck report", "",
             f"Re-ran the enabled checks ({checks}) on the saved chapters. "
             "Nothing was rewritten.", ""]
    findings = 0
    checked = 0
    for chapter in chapters:
        n, title = chapter["number"], chapter["title"]
        body = final.get(n)
        if not body:
            lines.append(f"- Chapter {n}: not edited; skipped")
            continue
        print(f"[RECHECK] Chapter {n}/{len(chapters)}: {title}")
        try:
            verdict, issues = review_chapter(n, title, body, save_review=False)
        except AbortRun:
            raise
        except Exception as e:
            print(f"[RECHECK] Chapter {n}: the reply could not be read ({e})")
            lines.append(f"## Chapter {n}: {title} - NOT READ")
            lines.append(f"- The reviewer's reply could not be read ({e}).")
            lines.append("")
            continue
        checked += 1
        findings += len(issues)
        _write_review(n, title, issues, checks, "recheck")
        lines.append(f"## Chapter {n}: {title} - {verdict.upper()}")
        if issues:
            lines += [f"- **[{i['type']}]** {i['description']}"
                      + (f" (fix: {i['fix']})" if i["fix"] else "")
                      for i in issues]
        else:
            lines.append("- No findings.")
        lines.append("")
    lines.insert(3, f"Chapters checked: {checked}  Findings: {findings}")
    save_interim("recheck_report.md", "\n".join(lines) + "\n")
    print(f"[RECHECK] Done: {checked} chapter(s) checked, {findings} "
          "finding(s). Report: interim/recheck_report.md")
    return 0


def run_reviewer(number, title, draft, prefix="review"):
    """review_chapter(), but a reply that cannot be read never blocks the
    pipeline: it returns (UNREVIEWED, []) so the caller can carry on AND say
    that the chapter was not checked. A server outage still aborts (don't
    silently mark chapters reviewed while it is down). `prefix` names the
    review file, so a candidate text can be reviewed without overwriting the
    review of the text the run kept."""
    try:
        return review_chapter(number, title, draft, prefix=prefix)
    except AbortRun:
        raise
    except Exception as e:
        print(f"[REVIEWER] Could not read the review of chapter {number} "
              f"({e}); the chapter is NOT reviewed.")
        save_interim(chapter_filename(prefix, number),
                     f"# Review - Chapter {number}: {title}\n\n"
                     f"**Verdict: NOT REVIEWED** - the reviewer's reply could "
                     f"not be read ({e}).\n")
        return UNREVIEWED, []


# Issue types worth checking against the plan: a reviewer flagged the outline's
# own events as timeline errors and constraint breaches, and revising them away
# made every chapter of a run worse (problem score 8 -> 13).
PLAN_CHECKED_TYPES = ("timeline", "constraint")


def outline_required(number, issues):
    """Split `issues` into (kept, dropped): dropped are the timeline and
    constraint findings that object to something this chapter's outline
    entry itself calls for. The plan was settled before drafting; a chapter
    that follows it is not wrong, and "fixing" it fights the outline.

    One JSON call for all of them. An unreadable reply drops nothing (the
    findings stand, as before); AbortRun propagates.
    """
    candidates = [(i, issue) for i, issue in enumerate(issues)
                  if issue.get("type") in PLAN_CHECKED_TYPES]
    if not candidates:
        return list(issues), []
    chapter = next((c for c in STORY.get("chapters") or []
                    if c.get("number") == number), {})
    bible = STORY.get("bible") or {}
    constraints = "\n".join(f"- {c}" for c in bible.get("constraints") or []) \
        or "(none)"
    listed = "\n".join(f"{k}. [{issue['type']}] {issue['description']}"
                       for k, (_, issue) in enumerate(candidates, 1))
    prompt = f"""A reviewer raised these findings against Chapter {number}.

CHAPTER {number} OUTLINE ENTRY (the plan the chapter was written to):
{chapter.get('title', '')}: {chapter.get('summary', '(none)')}

AUTHOR CONSTRAINTS:
{constraints}

FINDINGS:
{listed}

For each finding: does the OUTLINE ENTRY itself call for the very thing the
finding objects to (the same event, timing or arrangement)? Answer true only
when the outline plainly requires it; a finding about how the chapter carried
the plan out, or about something the outline does not mention, is false.

Reply with JSON: {{"findings": [{{"n": 1, "outline_requires": true, "why": "..."}}]}}"""
    try:
        raw = generate_with_wait(prompt, system=prompts.with_bible(
            _reviewer_role(), bible), agent="reviewer", json_mode=True)
        data = extract_json(raw, expect="object")
    except AbortRun:
        raise
    except Exception as e:
        print(f"[REVIEWER] Chapter {number}: could not check findings against "
              f"the outline ({e}); keeping them.")
        return list(issues), []
    planned = set()
    for item in data.get("findings") or []:
        if not isinstance(item, dict) or item.get("outline_requires") is not True:
            continue
        k = item.get("n")
        if isinstance(k, int) and not isinstance(k, bool) \
                and 1 <= k <= len(candidates):
            planned.add(candidates[k - 1][0])
    kept = [issue for i, issue in enumerate(issues) if i not in planned]
    dropped = [issue for i, issue in enumerate(issues) if i in planned]
    for issue in dropped:
        print(f"[REVIEWER] Chapter {number}: dropped a {issue['type']} finding "
              f"the outline itself calls for: \"{issue['description'][:100]}\"")
    return kept, dropped
