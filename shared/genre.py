"""Genre profiles: book.genre_profile.

Every prompt is genre-agnostic by default, tuned for adult commercial
fiction: the seed review's "a scene runs 1,000-3,000 words" calls a picture
book too short, and the writer's Economy block suits neither a lush romance
nor a read-aloud picture book. A profile (shared/genre_profiles.json, data
not code) supplies, for one genre:

  - the seed review's scene-length rule of thumb (scene_words, scene_text)
    and two or three questions it asks unless the brief settles them (audience, explicitness, the
    genre's core promise);
  - book defaults (min/max chapters, words per chapter) and default
    book.style lint rules - an option config.yaml sets always wins;
  - a block appended to the writer, reviser and reviewer system prompts.

Unset (the default) changes nothing: every function here returns the
built-in behaviour. The seed's own notes and style rules still win over a
profile, and the prompts say so.

Nothing here imports the config module at load time: config_schema reads the
profile names from here, and llm_client imports config_schema.
"""

import copy
import json
import re
from functools import lru_cache
from pathlib import Path

PROFILES_PATH = Path(__file__).with_name("genre_profiles.json")

# The built-in rule of thumb (adult commercial fiction), used without a profile.
DEFAULT_SCENE_WORDS = (1000, 3000)
DEFAULT_SCENE_TEXT = ("A scene in commercial fiction usually runs 1,000-3,000 "
                      "words; a chapter holds one to three scenes")

# book options a profile may default (anything else in its "book" is ignored)
BOOK_DEFAULT_KEYS = ("min_chapters", "max_chapters", "words_per_chapter")
PROMPT_KINDS = ("writer", "reviewer")


@lru_cache(maxsize=1)
def profiles():
    """{name: profile} from genre_profiles.json (keys starting with _ are
    comments)."""
    with open(PROFILES_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def names():
    return sorted(profiles())


def normalise(name):
    """'Middle-grade ' -> 'middle_grade'."""
    return re.sub(r"[\s-]+", "_", str(name or "").strip().lower())


def _cfg(cfg):
    if cfg is None:
        from shared.llm_client import get_config
        cfg = get_config()
    return cfg


def profile_name(cfg=None):
    """The configured profile's name, or "" when unset or unknown."""
    name = normalise((_cfg(cfg).get("book") or {}).get("genre_profile"))
    return name if name in profiles() else ""


def profile(cfg=None):
    """The configured profile dict, or None (unset or unknown)."""
    name = profile_name(cfg)
    return profiles()[name] if name else None


def apply_defaults(cfg):
    """Fill the book options the profile defaults into a raw config dict,
    IN PLACE, before load_config applies the built-in defaults: what the
    user wrote stays. book.style gets the profile's rules under the user's
    own (a rule the user set, or `enabled: false`, wins). Returns messages
    for the [CONFIG] log."""
    book = cfg.get("book")
    if not isinstance(book, dict):
        return []
    raw = book.get("genre_profile")
    if raw in (None, ""):
        return []
    name = normalise(raw)
    if name not in profiles():
        return [f"book.genre_profile '{raw}' is not a known profile ("
                + ", ".join(names()) + "); none is used"]
    book["genre_profile"] = name
    prof = profiles()[name]
    for key in BOOK_DEFAULT_KEYS:
        if key in (prof.get("book") or {}):
            book.setdefault(key, prof["book"][key])
    style = book.get("style")
    if prof.get("style") and (style is None or isinstance(style, dict)):
        book["style"] = {**copy.deepcopy(prof["style"]), **(style or {})}
    return [f"genre profile: {prof.get('label', name)}"]


def scene_words(cfg=None):
    """(low, high) words a scene usually runs in this genre."""
    prof = profile(cfg)
    span = (prof or {}).get("scene_words")
    if isinstance(span, list) and len(span) == 2:
        return int(span[0]), int(span[1])
    return DEFAULT_SCENE_WORDS


def scene_text(cfg=None):
    """The seed review's rule-of-thumb sentence about scene length."""
    prof = profile(cfg)
    return (prof or {}).get("scene_text") or DEFAULT_SCENE_TEXT


def questions(cfg=None):
    """[{question, why, default}] the seed review asks unless the brief
    settles them (they go in its prompt)."""
    prof = profile(cfg)
    return [dict(q) for q in (prof or {}).get("questions") or []]


def prompt_block(kind, cfg=None):
    """The block a profile appends to a system prompt ("" without one).
    kind: 'writer' (the writer and the reviser) or 'reviewer'."""
    prof = profile(cfg)
    text = (prof or {}).get(kind)
    if not text:
        return ""
    if kind == "writer":
        rule = ("These genre conventions take precedence over the general "
                "guidance above; the author's own brief and style notes take "
                "precedence over them.")
    else:
        rule = "The author's own brief and constraints still come first."
    return (f"\n\nGENRE: {prof.get('label', profile_name(cfg))} "
            f"(book.genre_profile). {rule}\n{text}")


def with_genre(system, kind, cfg=None):
    """`system` with the profile's block for `kind` appended."""
    return system + prompt_block(kind, cfg)


# Words in a brief that point at a profile, most specific first: a brief
# that says "erotic romance" is erotica, a "children's mystery" is children.
_HINTS = (
    ("children", r"picture[- ]book|early[- ]reader|bedtime stor|"
                 r"\bages? [2-7]\b|for (?:young|small) children"),
    ("middle_grade", r"middle[- ]grade|\bages? (?:8|9|10)\s*(?:-|to)\s*1[0-3]\b"),
    ("erotica", r"\berotic"),
    ("mystery", r"\bmyster(?:y|ies)\b|whodunn?it|\bdetective\b|cosy crime|cozy crime"),
    ("thriller", r"\bthriller\b|\bsuspense\b"),
    ("romance", r"\bromance\b|\bromantic\b|\blove story\b"),
)


def suggest(seed_text):
    """A profile name the brief's own words point at, or None. Lines that
    name the genre or the audience are read first; otherwise the opening of
    the brief."""
    text = str(seed_text or "")
    named = "\n".join(line for line in text.splitlines()
                      if re.search(r"genre|audience|reader|aimed at", line,
                                   re.IGNORECASE))
    for scope in (named, text[:3000]):
        for name, pattern in _HINTS:
            if scope and re.search(pattern, scope, re.IGNORECASE):
                return name
    return None
