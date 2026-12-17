"""Genre profiles (book.genre_profile): data-driven conventions per genre."""

import pytest

from agents import reviewer, seed_review, writer
from shared import genre, llm_client, prompts
from shared.llm_client import load_config
from shared.story import reset_story


def _config(tmp_path, book=""):
    path = tmp_path / "config.yaml"
    path.write_text(f"book:\n{book or '  revision_rounds: 2'}\n"
                    f'output:\n  directory: "{tmp_path / "out"}"\n')
    cfg = load_config(path)
    reset_story()
    return cfg


def _scenes(count):
    return {"scenes": [{"what": f"scene {i}", "quote": "q", "found": True}
                       for i in range(count)]}


def test_every_profile_has_the_parts_the_code_reads():
    assert {"children", "middle_grade", "romance", "erotica", "mystery",
            "thriller"} <= set(genre.names())
    for name, prof in genre.profiles().items():
        assert prof["label"] and prof["writer"] and prof["reviewer"], name
        low, high = prof["scene_words"]
        assert 0 < low < high, name
        assert prof["scene_text"], name
        for q in prof["questions"]:
            assert q["question"] and q["why"] and q["default"], name
        assert set(prof.get("book") or {}) <= set(genre.BOOK_DEFAULT_KEYS), name


def test_an_unset_profile_leaves_every_prompt_unchanged(tmp_path):
    cfg = _config(tmp_path)
    assert genre.profile() is None and genre.profile_name() == ""
    bible = {"title": "T", "characters": []}
    assert writer._writer_system(cfg, bible) == prompts.with_bible(
        prompts.WRITER, bible)
    assert reviewer._reviewer_role() == prompts.REVIEWER
    assert genre.prompt_block("writer") == genre.prompt_block("reviewer") == ""
    text = seed_review.build_prompt("A brief.", None, 5)
    assert "A scene in commercial fiction usually runs 1,000-3,000 words" in text
    assert "Also ask each of these" not in text
    assert seed_review.scene_limits() == (seed_review.CRAMPED_WORDS_PER_SCENE,
                                          seed_review.STRETCHED_WORDS_PER_SCENE)
    assert cfg["book"]["style"] == {}


def test_a_profile_adds_its_block_to_the_writer_and_reviewer(tmp_path):
    cfg = _config(tmp_path, "  genre_profile: mystery")
    bible = {"title": "T", "characters": []}
    system = writer._writer_system(cfg, bible)
    assert "GENRE: Mystery (book.genre_profile)" in system
    assert "Play fair" in system
    # before the bible, after the general guidance it takes precedence over
    assert system.index("Economy:") < system.index("GENRE:") \
        < system.index("STORY BIBLE")
    role = reviewer._reviewer_role()
    assert role.startswith(prompts.REVIEWER) and "fact the reader was never shown" in role


def test_profile_book_defaults_yield_to_what_config_sets(tmp_path):
    cfg = _config(tmp_path, "  genre_profile: Middle-Grade\n"
                            "  words_per_chapter: 1800\n"
                            "  style:\n    max_slop_index: 40\n")
    book = cfg["book"]
    assert book["genre_profile"] == "middle_grade"          # normalised
    assert book["words_per_chapter"] == 1800                # the user's
    assert book["min_chapters"] == 8 and book["max_chapters"] == 30  # profile
    assert book["style"]["max_slop_index"] == 40            # the user's
    assert book["style"]["max_hedges_per_1000"] == 6        # the profile's


def test_style_disabled_by_the_user_stays_disabled(tmp_path):
    cfg = _config(tmp_path, "  genre_profile: romance\n"
                            "  style:\n    enabled: false\n")
    assert cfg["book"]["style"]["enabled"] is False


def test_an_unknown_profile_is_reported_and_ignored(tmp_path, capsys):
    cfg = _config(tmp_path, "  genre_profile: space_opera")
    assert "'space_opera' is not a known profile" in capsys.readouterr().out
    assert genre.profile() is None
    assert cfg["book"]["min_chapters"] == 3                 # built-in default


def test_the_seed_review_uses_the_profiles_scene_span(tmp_path):
    _config(tmp_path, "  genre_profile: children")
    text = seed_review.build_prompt("A brief.", None, 5)
    assert "picture book or early reader runs about 100-500 words" in text
    assert "Also ask each of these" in text and "reading age" in text
    cramped, stretched = seed_review.scene_limits()
    assert (cramped, stretched) == (70, 667)
    # 6 scenes in a 2,400-word picture book: 400 a scene, fine for the genre
    lines, flag = seed_review.arithmetic(
        _scenes(6), {"chapters": 6, "words_per_chapter": 400})
    assert flag is None and "(a scene usually runs 100-500)" in lines[0]
    # the same book at adult lengths is stretched
    _, flag = seed_review.arithmetic(
        _scenes(6), {"chapters": 6, "words_per_chapter": 2000})
    assert flag == "stretched"


def test_settled_genre_questions_are_left_to_the_model(tmp_path, monkeypatch):
    """The profile's questions go in the prompt only: a brief that already
    names the culprit is not asked who did it again."""
    _config(tmp_path, "  genre_profile: mystery\n  seed_review: ask")
    monkeypatch.setattr(seed_review, "generate_with_wait", lambda *a, **k: (
        '{"stated": {}, "scenes": [], "verdict": "about_right", '
        '"questions": [{"question": "Which clue is decisive?"}]}'))
    a = seed_review.assess("Fiona did it.", None, 5)
    assert [q["question"] for q in a["questions"]] == ["Which clue is decisive?"]


@pytest.mark.parametrize("seed, expected", [
    ("Genre: cosy mystery set in a lighthouse", "mystery"),
    ("**Genre:** Erotic romance, non-explicit", "erotica"),
    ("A picture book about a hedgehog, for ages 4-6.", "children"),
    ("Audience: middle-grade readers", "middle_grade"),
    ("Genre: contemporary romance", "romance"),
    ("A literary novel about grief.", None),
])
def test_suggest_reads_the_briefs_own_words(seed, expected):
    assert genre.suggest(seed) == expected


def test_the_seed_review_suggests_a_profile(tmp_path, monkeypatch, capsys):
    _config(tmp_path, "  seed_review: warn")
    monkeypatch.setattr(seed_review, "assess", lambda *a, **k: (_ for _ in ()).throw(
        ValueError("stop here")))
    seed_review.run_seed_review("Genre: a cosy mystery.\n")
    assert "book.genre_profile: mystery" in capsys.readouterr().out


def test_the_web_settings_offer_the_profiles():
    pytest.importorskip("fastapi")
    from web import app
    assert app._clean_settings({"book.genre_profile": "thriller"}) == {
        "book.genre_profile": "thriller"}
    assert app._clean_settings({"book.genre_profile": "none"}) == {
        "book.genre_profile": ""}
    with pytest.raises(Exception):
        app._clean_settings({"book.genre_profile": "western"})


def teardown_module():
    llm_client._config = None
