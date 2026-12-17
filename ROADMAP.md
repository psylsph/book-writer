# Roadmap

What is planned, and what is known to be missing or imperfect. Nothing here is
promised; it is a list of honest gaps and good next steps, roughly in the order
worth doing them. Tick a box (and move it to the README if it needs
documenting) when it ships.

## Planned

### Pipeline
- [ ] **Parallel research.** Lore briefs are independent per chapter, and so are
  the claim verifications within a chapter. Run them concurrently when the
  server has spare slots (llama.cpp `--parallel`, vLLM). Writing and editing
  stay sequential because each chapter builds on the last. The LLM statistics
  and atomic file writes are already thread-safe; the cross-chapter
  `seen_queries` de-duplication and SearXNG status cache are not.
- [ ] **Per-agent `base_url`.** `agents.<name>.model` already lets an agent use a
  different model, but all models must live on one server. A per-agent URL (and
  key) would allow, say, a hosted reviewer with a local writer. Needs per-URL
  endpoint waiting and preflight.
- [ ] **Token-aware prompt budget.** The recap is windowed by *chapter count*
  (`book.summary_window`). Now that the context guard calibrates characters per
  token, trim the recap, story facts and bible to a token budget instead.
- [x] **JSON mode for array replies.** Shipped: the planner outline, the
  claim list and the verifier's verdicts are asked for wrapped in an object
  (`{"chapters": [...]}` ...) and sent with `json_mode`; a bare array is still
  read (`llm_utils.extract_json_list`).
- [ ] **Adaptive chapter length.** One `words_per_chapter` for every chapter. Let
  the outline mark a chapter as short/long, or derive targets from its beats.
- [x] **Per-agent sampling.** Shipped: `agents.<name>.sampling` (top_p, top_k,
  min_p, the penalties, DRY, XTC...) and `agents.<name>.seed`, each sent only
  when set.
- [x] **Reproducible runs.** Shipped: `llm.seed` (and per agent), sent to
  servers that honour it. A server batching several requests may still vary.
- [x] **Refresh what a rework makes stale.** Shipped
  (`shared/stale_facts.py`, run by `--rework`): a number attached to a noun
  that the rework changed ("two hundred and forty people" -> "six") is
  looked for in the bible's voice samples and the other chapters' lore
  briefs and text. A voice sample, and the brief of a chapter not yet
  written, lose the stale sentence; the rest (written chapters, the bible's
  own text, the seed) is reported in `stale_after_rework_chapter_NN.md`.
  On run 20261216-130323-cc83's reworks it found exactly the population
  change and the voice sample and chapter that kept it. Open: only numbers
  are compared, so a changed name, place or relationship is not followed.
- [x] **Time within one chapter.** Shipped: the extractor lists the times
  of day a chapter's present action reaches (`clock`, with a day number and
  quote) and a clock that runs back half an hour to six hours on the same
  day is a `clock` finding; one subject given two values in a chapter is a
  `calendar` finding. Open: "dead for hours" against wet blood is not a
  time of day, and is still the reviewer's.
- [x] **The day each chapter is set on.** Shipped (`story_day` in the
  extractor; `shared/story_calendar.py`): days counted from chapter 1, and
  named weekdays and dates checked against the count in code. Prompted by
  run 20261216-203504-61f7 (two chapters on "Wednesday" two days apart; the
  death on the ninth and the tenth). Open: measure how often the
  extractor's after_previous is right; a chapter spanning several days is
  checked only on its opening day.
- [x] **Read the first half before writing the second.** Shipped
  (`book.midpoint_read`, review as you go): settled facts to the later
  chapters, up to two quoted contradictions fixed at once. Open: measure it
  on a full run; a batch run (drafts first) does not get it.
- [x] **Two reads for the first review.** Shipped (`book.review_passes: 2`):
  the re-reviews of run 20261216-180247-123c found 1-3 problems the first
  review missed in nearly every round. Open: measure how many of the second
  read's extra findings are real.
- [x] **Real places are not invented names.** Shipped
  (`shared/place_names.json`, re-drafts and whole-book fixes only); and a
  word said on its own ("Grand,") is not a name typo.
- [x] **Planted details that never pay off.** Shipped (`shared/setups.py`):
  the extractor records each chapter's set-ups and which open ones it pays
  off (by number); the last third of the book is told what is still
  waiting and `lint_report.md` lists what never paid off. Open: measure how
  often the extractor's "set-up" is one a reader would agree with.
- [x] **Check chapters against the brief, one fact at a time.** Shipped
  (`agents/canon_check.py`, review check `canon`): the brief's firm facts are
  listed once with quotes that must be in it, and each chapter gets one
  narrow, confirmed question per fact it touches. Prompted by run
  20261216-151951-c31f, where chapter 1 contradicted the brief four ways
  (the culprit's visit given to the narrator, the causeway hours, a
  parent, a head count) and the chapter review saw none. Measured on run
  20261216-180247-123c (25 facts, ~370 questions, 8 of 120 minutes): no
  false alarms, but it missed chapter 1 calling "a woman on the mainland"
  the trust's accountant (the culprit is its treasurer); the whole-book read
  caught it. The fact was asked; the question excludes "a character ...
  being wrong in what they say", which may be why. Each fact's fate is now
  logged (`interim/canon_review_chapter_NN.md`). A 12-question cap ranked
  by shared words let long facts crowd out short ones (chapter 1 of that
  run was never asked the visit time or the causeway hours, the errors that
  motivated the check): every fact a chapter touches is now asked, ranked
  by the share of the fact's words, and a re-review reuses the answers for
  facts whose sentences the revision left alone. Run 20261216-203504-61f7
  then gave 249 answers, all "no", while chapter 1 had the body found the
  morning after Rona's first night (the brief: her third). The question now
  asks what the chapter shows first (count the nights, add up the people),
  and the second look judges that reason, not the quote alone (a quote of
  "In the morning..." contradicts nothing by itself). Replayed twice on
  that run's chapters 1-3: the night caught both times, no false alarms,
  2.5 minutes. The same run's chapters 4-8, with the new question (395
  questions, ~2.5 minutes a chapter): 3 first-look "yes", all dropped by the
  second look; one was real (the death put on "the night of the tenth",
  which the whole-book read also found, with more cross-chapter slips).
  Now opt-in (review_checks must name `canon`). Open: a looser second look
  for reasons drawn from narration (would have kept that one; risks false
  alarms, of which there have been none); once chapter 1 breaks the brief,
  later chapters that follow chapter 1 disagree with the brief too, so a
  finding belongs at the first chapter, not every one. Open: whether the dialogue exclusion hides real
  contradictions; measure it on more books with a harness like
  tools/knowledge_eval.py; facts the brief implies but does not state are
  not listed.
- [x] **Revisions as sentence edits.** Shipped (`book.revision_mode:
  edits`, default): the reviser returns {find, replace} edits applied in
  code where the text occurs exactly once; length findings and unplaceable
  edits fall back to a rewrite. The same run rejected the first rewrite of
  7 of 8 chapters; run 20261216-180247-123c kept 11 of 18 edit rounds (4 of
  12 rewrites before), with one edit in the book not placeable. A rejected
  round no longer triggers a re-draft when an earlier round had helped (6 of
  7 re-drafts there were refused). Open: a polish pass in the same form; the
  re-draft's new-name check refuses real places (Inverness, Clyde).
- [ ] **Post-draft fact-check.** The researcher checks real-world claims *before*
  writing. The reviewer could also extract claims from the finished prose and run
  them through the same verify-with-quote machinery.
- [ ] **Cross-run search cache.** Remember verified claims between runs and
  books so the same fact is not searched twice.
- [x] **Genre profiles.** Shipped: `book.genre_profile` (children,
  middle_grade, romance, erotica, mystery, thriller; data in
  `shared/genre_profiles.json`, code in `shared/genre.py`). A profile sets the
  seed review's scene span and the questions it asks unless the brief settles
  them, appends genre conventions
  to the writer, reviser and reviewer prompts, and defaults the chapter
  bounds, words per chapter and a few style rules; config.yaml and the seed's
  own notes win. Unset leaves every prompt unchanged (tested). Open: measure
  each profile on a real book, and more genres (literary, fantasy, horror).
- [x] **A story calendar.** Shipped (`shared/story_calendar.py`): the
  extractor records each chapter's dates, clock times, ages and durations
  with a quote that must be in the chapter; the first value per subject
  stands, the writer sees the calendar, and a later contradiction is a
  `calendar` lint finding decided in code. Prompted by run
  20261216-095752-d05f (completion on the 31st / in October; 8:10 / 9:10;
  forty years / "nine year"). Open: relative time ("three days later") is
  not tracked, so a weekday that cannot follow the previous chapter's is
  still missed; subjects are matched by shared words, so a reworded subject
  can slip through.
- [x] **Recurring gestures across a book.** Shipped
  (`consistency.recurring_gestures`, under `book.repetition_lint`): from
  chapter 3 on, a 4-word phrase with a person in it (names and pronouns
  normalised) that two or more earlier chapters used goes to the reviser.
  On the same run's final text it flagged "hand in his pocket", "she wiped
  her hands" and "neither of them said anything"; requiring a person in the
  phrase removed the place names ("at the west end") that were most of the
  noise.
- [x] **Atomic fact-check claims.** Shipped: the claim prompt asks for one
  checkable fact per claim with an example, and a compound claim is cut back
  to its first clause in code (`researcher.atomic_claim`). Not yet measured
  on a real run: the verified share before was 0 of 3 for most chapters.

### Output
- [ ] **PDF export** (pandoc). EPUB is done: `make_epub.py` (see the README).
- [x] **Web GUI** for starting a run, watching it and answering the seed
  review's questions: `web/` (FastAPI, one `main.py` subprocess per book) and
  the Docker image. Shipped: see the README. Runs survive a server restart
  (on-disk journal, interrupt/resume, optional auto-resume) and the page is
  phone-first. No seed *editing* yet beyond the text box and the review's own
  questions, one book at a time, and no accounts (an optional shared
  token, `BOOKWRITER_TOKEN`, is the only access control).
- [x] **Character-voice conditioning** per point-of-view chapter. Shipped: the
  architect records a 1-2 line voice sample per character and the writer,
  reviewer and knowledge check see it in the bible; a chapter whose narrator
  is known (the planner's `pov` for a multi-POV book, or "Nell's POV" / "(Nell
  POV)" in the outline) gets that narrator's sample in its prompt
  (`scene_checks.chapter_pov`). The samples are copied into the prose, so a
  `voice_echo` lint finding catches six copied words, and the architect is
  told to keep facts out of them (run 20261216-130323-cc83: a sample's
  stale population reached chapter 4 after the author's rework). Open: a
  richer voice set per narrator than one sample (diction, sentence length),
  checked after drafting; a rework cannot change the bible, so a fact in it
  that the author overrides stays until the bible is edited.
- [x] **Act on the whole-book report.** Shipped, on by default (2 fixes)
  since three runs applied only right fixes:
  `book.final_read_fixes: N` turns up to N single-chapter findings into
  strict reworks (no truncation, no invented names, no garbled copy); the
  plan and outcomes are saved with the report so a resume never repeats one.
  On the 8-chapter
  mystery run (20261216-130323-cc83) both of 2 planned fixes were applied
  and both were right (a test a character proposed and never tried; the
  arithmetic of three tide times). Two later runs asked for 2 and got 1: the
  second fix was for a chapter already chosen and was dropped; fixes for one
  chapter are now merged into one rework. Open: re-read the book after the fixes,
  and findings that span chapters (that run's report also found the tide
  table kept in three different places).

### Engineering
- [x] **Explicit `--resume`.** Shipped: fails when there is nothing to resume;
  resuming without it is still automatic.
- [ ] **Remove global state.** The config (`_config`), the web-search status and
  the run statistics are module-level globals, which is why tests must reset
  them. Pass a config object instead.
- [ ] **Prompt evaluation harness.** The system prompts, the refusal guard,
  verdict checking and review-as-you-go are tested with a fake LLM, which proves
  the wiring but not the quality. A small set of golden seeds run against a real
  model, with the outputs diffed after a prompt change, would catch regressions
  the unit tests cannot.
- [x] **CI hardening.** Shipped: `uv lock --check`, then ruff, then pytest
  with a coverage floor (`fail_under = 90` in `pyproject.toml`; 93% when it
  was set) on Python 3.11-3.13.
- [x] **Estimate tokens when the server hides usage.** Shipped: calls without
  usage are kept out of the table and estimated from the text length
  (characters per token calibrated on calls that reported it), with an
  estimated tokens/s per agent, all labelled as estimates.

## Measurements

Everything below was measured with the tools in `tools/` (`extractor_eval.py`,
`verdict_eval.py`, `reviewer_eval.py`, `knowledge_eval.py`, `style_eval.py`) on
one machine: a Ryzen 5 7600, a
Radeon RX 7700 XT (12 GB), a 35B mixture-of-experts model with thinking on as
the main model, and small models run through `tools/run-small-model.sh`. The
chapters and claims are invented. Samples are small (one to four runs per
chapter): treat the numbers as indicative, and re-measure on your own model.

### The verdict second check (`web_search.double_check`), 34 claim/quote pairs

The check asks one model, per verdict, "does this quote, by itself, directly
support / contradict the claim?". A wrong *yes* lets a misread fact reach the
writer (the costly error); a wrong *no* only drops a good fact.

- **A bug, now fixed:** the answer was requested as `{"agrees": true}`. For a
  *contradiction* verdict a model reads that as "does the quote agree with the
  claim?" and answers false to a quote that does contradict it. The main model
  got **0 of 16** contradictions right (accuracy 0.68, 53% good facts dropped);
  with the key renamed `"answer"` it scores **1.00 accuracy, 0.00 false yes,
  0.00 false no**. Contradicted facts are the ones that correct real-world
  errors, so they were being thrown away.
- **Thinking does not help this task** on the main model: thinking off and low
  both score 1.00 / 0.00, at 0.5 s against 7-10 s per check. The verification
  calls now run as their own `verifier` agent, so
  `agents.verifier.enable_thinking: false` takes the speed-up without touching
  the researcher's brief-writing.
- **Small models** (thinking *disabled* with `--reasoning-budget 0`, accuracy /
  false yes / false no): MiniCPM5-2B 0.85 / 0.24 / 0.03 and Phi-4-mini
  0.82 / 0.26 / 0.07 (both with the `strict` prompt in `tools/verdict_prompts.py`),
  Granite 4.2 3B 0.74 / 0.16 / 0.40, LFM2.5-2.6B 0.68 / 0.16 / 0.53. All are weak
  on the "verdict has the sign backwards" trap.
- **LFM2.5-2.6B with thinking on** scored 1.00 / 0.00 / 0.00 (one run of 34
  pairs, ~12 s per check on a busy CPU). Small *thinking* models can do this
  task; forcing them not to think is what made them look poor. It would add a
  different-family second opinion, but the main model already scores 1.00, so
  the value is unproven without real data.
- K2 Horizon 3.7B, the top tiny model on Artificial Analysis, could not be
  tested: this llama.cpp build reports `unknown model architecture`.

### The reviewer, 14 versions of one chapter (4 clean, 10 with a planted error)

| reviewer | found any | right type | false alarms (of clean) | unreadable | s/chapter |
|---|---|---|---|---|---|
| main model, thinking off, previous prompt | 0.70 | 0.50 | 1 of 4 | 3 | 24 |
| main model, thinking off, **evidence prompt (now the default)** | 0.80 | 0.80 | 1 of 4 | 0 | 8 |
| main model, **thinking on (default; the effort setting is ignored by this model)**, evidence prompt, 2 runs | 0.65 | 0.65 | 0 of 8 | 0 | 69 |
| LFM2.5-2.6B (GPU, thinking on), evidence prompt, 2 runs | 0.45 | 0.25 | 0 of 8 | 0 | 31 |
| LFM2.5-2.6B, previous prompt | 0.50 | 0.50 | 0 of 4 | 1 | 32 |
| LFM2.5-2.6B, `sceptical` prompt | 0.60 | 0.30 | 0 of 4 | 1 | 33 |

- The prompt matters as much as the model: requiring the reviewer to quote the
  sentence *and* name the recorded fact, with silence an acceptable answer,
  removed the runaway replies and raised right-type recall from 0.50 to 0.80.
- **A small model is not a good enough reviewer.** LFM never raised a false
  alarm but missed over half the planted errors under every prompt; the same
  ones slip through regardless of wording (a secret a character could not know,
  an injury that healed overnight, a character in the wrong country, a tense
  slip, usually a relationship leap). Because of that, LFM's extraction was not
  re-checked.
- Even the main model misses the "Tom knows what only Elizabeth was told" and
  "Elizabeth is in London" errors, and sends back one clean chapter in four.
  A reviewer is a useful filter, not a guarantee; the deterministic lints
  (dead-character, first-meeting, names, repetition) do not depend on it.
- **Thinking on is not better than thinking off.** This model's chat template
  has no `reasoning_effort` support (the server reports it, and the effort
  levels are a Qwen3.8 feature), so the "medium" run was the model's ordinary
  thinking; the effort setting only matters for models that support it. It
  raised no false alarm in 8 clean reviews (thinking off: 1 of 4) but found
  fewer planted errors (13 of 20 against 8 of 10) and took about nine times
  as long (69 s against 8 s). It caught every dead-character, relationship
  regression, outline and point-of-view/tense error, and missed the secret
  a character could not know, the relationship leap and the wrong weekday
  every time. The samples are small, so the recall gap is within noise; the
  speed gap is not.

### The extractor (10 chapters with known answers, main model)

| setup | runs | invented events | false deaths | real deaths found | s/chapter |
|---|---|---|---|---|---|
| thinking off, checks on | 40 | 12 | 1 | 8/8 | ~4 |
| thinking off, checks off | 40 | 11 | 3 | 8/8 | ~4 |
| thinking off, temperature 0.1 | 40 | 15 | 4 | 8/8 | ~4 |
| thinking off, `strict` extractor prompt | 40 | 10 | 3 | 8/8 | ~4 |
| thinking low (the default), checks on | 10 | 3 | 0 | 2/2 | ~55 |
| Phi-4-mini on CPU (earlier five-chapter set) | 15 | 12 (0.8 per chapter) | 0 | - | ~14 |

- Lowering the temperature did **not** help; the tailored prompt improved which
  characters are listed as present (precision 0.81 to 0.90) more than anything.
- A small CPU model is not worth it as extractor: it invented about four times
  as many events as the main model.
- Fixed after these runs (the re-measure was stopped before it finished):
  the death-confirmation step could *add* a death for a living character
  standing near death language, so an added death now needs a second,
  differently phrased question ("who is still alive?") to agree; titles ("Dr
  Cole") now match the character; a character who died earlier is no longer
  listed as present.
- Also found and fixed along the way: a model answering `"who": "Tom Baker"`
  (a string) created one single-letter "character" per letter.

### Thinking effort on a dense 27B Qwen3.8 (qwen38-27b-abliterated, 24k context)

Every battery at `low`, `medium` and `xhigh` (2 runs each; thinking off where
it was a candidate). `style_eval.py --thinking --max-tokens 16384`: at its
default 2400-token cap, xhigh spent the reply thinking and 9 replies were cut
off at ~280 words.

| agent | low | medium | xhigh | thinking off |
|---|---|---|---|---|
| verifier: accuracy / false yes, s/check | 1.00 / 0, 3.6 | 1.00 / 0, 4.9 | 1.00 / 0, 4.1 | **1.00 / 0, 0.4** |
| reviewer: right type, false alarms, unreadable, s/chapter | **0.95**, 0, 1 of 28, 50 | 0.85-0.90 (3 runs), 0, 0, 58-62 | 0.85, 0, 0, 76 | 0.35, 0, 1 of 28, 4 |
| extractor: presence P, invented, false deaths, s/chapter | 0.94, 1, 0, 28 | 0.98, 3, 0, 37 | 0.96, 0, 0, 58 | - |
| writer: within 20% of length, sentence CV, battery minutes | **0.82 / 0.55**, 0.87-0.96, 21 | 0.64 / 0.55, 0.84-0.94, 24 | 0.64 / 0.45, 0.60-0.61, 42 | - |

- **`low` is the setting.** Higher effort bought nothing measurable and cost up
  to twice the time. xhigh prose was more uniform in sentence length and
  further from the asked length; medium and xhigh scored as more explicit.
- **The reviewer needs thinking on this model** (unlike the 35B MoE above):
  without it, it caught no constraint, dead-character or knowledge error.
  medium missed the "secret a character could not know" in all three runs;
  low caught it both times.
- One reviewer reply in 28 at `low` was unparseable (counted as a pass in a
  run); `llm.json_mode: true` is the guard. With it on (llama-swap/llama.cpp
  accepts it), 0 of 28 were unreadable, 47 s/chapter, right type 0.85: it
  missed the secret twice and one weekday. So low's 0.95 above was partly
  luck - the secret is caught in about one run in three at any effort, and
  low and medium are within noise of each other (0.85-0.95).
- A trap found on the way: the eval tools drop the config's effort for the
  agent they test, so two config files at different efforts measured the
  built-in default twice. `--reasoning-effort LABEL=EFFORT` now sets it.

### The knowledge check (a character acts on a secret nobody told them)

`tools/knowledge_eval.py`, 20 versions of one chapter (4 with the error), 3
runs each, qwen38-27b-abliterated, json_mode on, scored on "was a *knowledge*
issue reported". `agents/knowledge_check.py` asks one question per recorded
`secret_revealed` (code picks the characters never told it; a yes needs a quote
that is really in the chapter). It runs in the pipeline as a reviewer check (`knowledge`
in `book.review_checks`, agent `knowledge`).

| setup | errors found | false positives | unreadable | s/chapter |
|---|---|---|---|---|
| the reviewer, low | 1 of 11 | 0 | 1 | 49 |
| the check, thinking off | 3 of 12 | 0 | 0 | 1 |
| the check, low | 9 of 12 (see below) | 0 | 0 | 19 |
| the check, medium | 9 of 12 (see below) | 0 | 1 | 27 |

- One error case was flawed (Elizabeth said the secret aloud in front of the
  character, which tells them) and every setup missed it. With the case fixed,
  the check finds it 3 of 3 at low and at medium, so the check is 12 of 12 on
  sound cases; the reviewer was 1 of 8 on the other three.
- Thinking is needed: without it the same model answers a blatant case "no" one
  run and "yes" the next.
- Samples are small (4 error chapters, one invented world): treat as a strong
  signal, not a rate. The reviewer's number counts only issues typed
  `knowledge`; it may flag these chapters under another type.

A later real run (Qwen4-35B-A3B-Uncensored, 12 chapters) produced 54
`knowledge` findings, almost all false: the extractor had recorded public
lines ("Edith tells him, in front of the table...", "Andrea tells the table...")
and private realisations as secrets with an incomplete `who`. Every later
chapter then flagged the witnesses, and at severity 5 each burst vetoed the
revision. The check now excludes everyone present when the secret was revealed
(the extractor already records `present`), skips a recorded secret that is only
a private realisation, drops duplicate quotes, and stops at three findings per
chapter; the editor counts at most two knowledge findings in its revision
score. The extractor prompt also asks for real secrets only. This keeps the
high recall on genuine secrets in the eval while removing the false-alarm
bursts.

Re-measured on Qwen4-35B-A3B-Uncensored after these guards and the second
confirmation call (thinking off, one run, the same 20 cases): 4 of 4 planted
errors found, 0 false alarms, 0 unreadable, 2.2 s/chapter. On the real 12-chapter
run the check went from 54 findings to 3 (chapter 12: 10 to 0); the three are
on the Ch2 labour secret and the Ch1 second-starters line and are at least
plausible continuity problems, not a burst. Thinking low was slower on the real
chapters and did not clearly improve the answers, so the production setting
stays off for this model; re-run `tools/knowledge_eval.py` whenever the
`knowledge` agent's model changes.

### Prose style metrics (slop, staccato), 57 finished chapters

Measured with `shared/consistency.py` on the 57 chapters this repo has written
locally (a mix of runs and models), to pick advisory thresholds:

| metric | median | p90 | max | suggested threshold |
|---|---|---|---|---|
| slop index (per 1000 words)* | 11.7 | 38.7 | 54.4 | `max_slop_index: 30` |
| staccato index (per 1000 chars) | 2.8 | 6.5 | 15.9 | `max_staccato_index: 6` |

Those thresholds flag about 10 and 8 of 57 chapters respectively: the visibly
slop-heavy and fragment-heavy ones, not ordinary prose. They are advisory
(severity 1), opt-in, and `tools/style_eval.py` reports both numbers with a
bootstrap interval, so a different model can be measured before its threshold
is set. The slop lists are EQ-bench's (MIT, see CREDITS.md).

\* Measured before the n-grams were matched with stopwords removed, as the
lists are built; that fix scores about 1.26x higher (median per-chapter ratio
on 34 later chapters: slop median 7.6, p90 18.3, max 22.3), so the threshold
was rescaled from 25 to 30. The original 57 chapters are no longer on disk to
re-measure; do that on the next batch of runs.

### The plan critique and the whole-book read (Qwen4-35B-A3B-Uncensored)

One smoke run on the real 12-chapter book, thinking off: the plan critique took
about 35 s and rewrote 2 of 12 chapter summaries (it named four weak points: two
observation-sequence chapters with no forward momentum, a flashback that
summarised a scene the reader never sees, and an ending that over-narrated its
own silence). The whole-book read took about 5.5 min for ~20k words: three
consecutive parts, then a combined report of ~15.8k characters. Its first
finding was the repeated confrontation beat across the middle chapters - a
cross-chapter problem no per-chapter review can see. Both run once per book (the
report is saved in `state/`), not once per chapter.

### Operational findings

- **Runaway replies are real.** A reviewer reply decoded past 9,800 tokens
  (about ten minutes) before being cancelled; the pipeline would then have
  treated the unparseable reply as a pass. The researcher, extractor, verifier
  and reviewer now have built-in output ceilings (6000 / 6000 / 2000 / 8000
  tokens) unless `max_tokens` is set; the writer, editor, architect and planner
  are deliberately not capped.
- **Rejected revisions were hard to diagnose.** On the mystery run, chapters
  1-4 each had their first revision rejected as "worse" and the notes gave
  only the problem score, while the re-review overwrote
  `review_chapter_NN.md` with a review of text the book did not keep. Each
  round's re-review is now `rereview_rK_chapter_NN.md`, the chapter review
  is rewritten only when a revision is accepted, and a rejection notes what
  the revision added. Re-drafts were mostly refused for invented names
  (Balphadric, Kilmichael, Duncan... rightly) and once for "Gran"
  (wrongly; family address words are now not names).
- On the GPU, LFM2.5-2.6B reviewed a chapter in about 31 s; on a busy CPU it
  took 4 to 6 minutes.

## Known limitations

### Accuracy
- **Verdicts can still be wrong.** A fact reaches the writer only if its quote is
  really in the cited result, shares the claim's specific words, and survives an
  independent second check (`web_search.double_check`). None of that proves the
  model *understood* the quote. Read the first `search_chapter_NN.md` files of a
  new book.
- **Search queries are only filtered by a list.** Every query is allowed
  unless it mentions a term in `web_search.banned_terms` or a character's full
  (two-word) name or nickname (`web_search.block_character_names`). Single-word
  names and invented places are not detected (an earlier heuristic that did so
  was removed). The model is told not to put story details in a query, but a
  term you did not list can still be searched. Queries leave the machine via SearXNG's upstream
  engines.
- **Nicknames.** Declared aliases and a built-in table of common short forms are
  resolved in code; a nickname in neither relies on the extractor prompt.
- **Repetition lint is fixed-shape.** It looks for repeated runs of six words,
  with "already used twice" as the per-chapter threshold. Neither is
  configurable, and repeated *ideas* in different words are not detected.
- **Name-typo lint is ambiguous by nature.** A near-miss like `Lissa` for `Lisa`
  could be a typo or a different person; it is flagged, and
  `book.name_lint_ignore` silences it.
- **Reviewer false positives.** Outline and constraint checks can ask for a
  revision the chapter did not need. Edits are rolled back if they make things
  worse, and `diff_chapter_NN.md` shows what happened, but a wasted round costs
  time. `book.review_checks` can switch checks off.
- **Point of view is first-vs-third only.** The person check counts I/me/my in
  the narration (third person unless `book.style.pov` or the seed says first).
  It cannot tell a slip from a deliberate first-person interlude (a letter, a
  diary) and does not notice a change of *whose* head a third-person chapter
  is in.
- **Scene checks are narrow.** The cast check needs a "Couples:" /
  "Characters:" field in the outline and only sees bible characters acting
  (three or more verbs); someone who sits silently in the room, or a minor
  character not in the bible, is not caught. The place check knows UK
  counties only: a wrong town, city or country is not caught. British
  spelling covers a fixed word list.
- **Over-long chapters are tightened once, not held to length.** Some models
  overshoot the brief on every chapter (1,803-3,189 words for 1,400-1,700).
  One tightening pass (`book.max_length_ratio`) is the most the editor will
  try: the check that it kept every scene is the character names plus the
  reviewer's outline check, and a harder cut risks summarising. With the
  reviewer off, only the name check guards a tightening.

### Robustness
- **Crash window in review-as-you-go.** A crash between a chapter's edit and the
  refresh of its story facts leaves that chapter with facts from its first draft
  after resume.
- **Streaming usage.** Not every server reports token usage in a stream; the
  statistics then show those calls as unreported.
- **Language.** Prompts, linting heuristics (stop-words, adverb counting, name
  matching) and the nickname table are English-only.

### Operations
- **SearXNG settings directory ownership.** After the container first starts, the
  Docker image takes ownership of `~/.config/multi-agent-book-writer/searxng/`
  (uid 977), so editing or deleting `settings.yml` needs `sudo`. A named Docker
  volume instead of a bind mount would avoid it. Stop the container with
  `docker stop book-writer-searxng`, remove it with `docker rm`.
