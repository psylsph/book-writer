"""Tests for the MCP server (web/mcp_server.py, `main.py --mcp`).

The server is a JSON-RPC front end on the web GUI's job layer, so these use
the same setup as tests/test_web_app.py: a temporary config and output
directory, and a stubbed spawn (no pipeline, LLM or network).
"""

import importlib
import io
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from shared import webanswer  # noqa: E402
from web import mcp_server  # noqa: E402

SEED = "# The Marsh Light\n\nA surveyor finds a letter.\n"


@pytest.fixture
def mcp(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "llm:\n  model: test-model\n  base_url: \"http://llm.test:8080\"\n"
        "book:\n  num_chapters: 3\n  words_per_chapter: 900\n"
        "  seed_review: ask\n",
        encoding="utf-8")
    monkeypatch.setenv("BOOKWRITER_CONFIG", str(cfg))
    monkeypatch.setenv("BOOKWRITER_WEB_OUTPUT", str(tmp_path / "web"))
    from web import app as web_app
    module = importlib.reload(web_app)          # re-reads the env paths
    module._jobs.clear()
    spawned = []

    def fake_spawn(job, options=None, rework=None):
        spawned.append((job, options or job.options or {}))
        job.rework = rework
        job.started = 1.0

    monkeypatch.setattr(module, "_spawn", fake_spawn)
    return SimpleNamespace(module=module, spawned=spawned, root=tmp_path)


def call(name, **arguments):
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": arguments}})
    result = reply["result"]
    text = result["content"][0]["text"]
    if result["isError"]:
        return SimpleNamespace(error=text, data=None)
    return SimpleNamespace(error=None, data=json.loads(text))


def test_initialize_negotiates_the_protocol_version():
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 7, "method": "initialize",
                               "params": {"protocolVersion": "2025-03-26"}})
    assert reply["id"] == 7
    assert reply["result"]["protocolVersion"] == "2025-03-26"
    assert "tools" in reply["result"]["capabilities"]
    unknown = mcp_server.handle({"jsonrpc": "2.0", "id": 8, "method": "initialize",
                                 "params": {"protocolVersion": "1999-01-01"}})
    assert unknown["result"]["protocolVersion"] == mcp_server.PROTOCOL_VERSIONS[0]


def test_notifications_get_no_reply_and_unknown_methods_an_error():
    assert mcp_server.handle({"jsonrpc": "2.0",
                              "method": "notifications/initialized"}) is None
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "nope"})
    assert reply["error"]["code"] == -32601


def test_every_tool_has_a_valid_schema():
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = reply["result"]["tools"]
    assert {t["name"] for t in tools} == set(mcp_server.TOOLS)
    for tool in tools:
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert set(schema["required"]) <= set(schema["properties"])


def test_serve_speaks_line_delimited_json_and_survives_garbage(mcp):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        "not json",
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "list_books", "arguments": {}}},
    ]
    stdin = io.StringIO("".join((r if isinstance(r, str) else json.dumps(r)) + "\n"
                                for r in requests))
    stdout = io.StringIO()
    import sys
    real_stdout = sys.stdout
    try:
        assert mcp_server.serve(stdin=stdin, stdout=stdout) == 0
    finally:
        sys.stdout = real_stdout
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r.get("id") for r in replies] == [1, None, 2]
    assert replies[1]["error"]["code"] == -32700
    assert json.loads(replies[2]["result"]["content"][0]["text"])["runs"] == []


def test_start_status_and_the_one_book_rule(mcp, monkeypatch):
    started = call("start_book", seed=SEED, chapters=4, seed_review="auto",
                   settings={"book.words_per_chapter": 3000})
    assert started.error is None
    run_id = started.data["id"]
    job, options = mcp.spawned[0]
    assert job.id == run_id and options["chapters"] == 4
    assert options["seed_review"] == "auto"
    assert options["settings"] == {"book.words_per_chapter": 3000}
    assert (job.control / "seed.md").read_text(encoding="utf-8") == SEED

    status = call("book_status", id=run_id)
    assert status.data["id"] == run_id and status.data["title"] == "The Marsh Light"

    books = call("list_books").data["runs"]
    assert [b["id"] for b in books] == [run_id]

    # a second book while one runs is refused, as in the GUI
    job.pid = 4242
    monkeypatch.setattr(mcp.module, "_running", lambda pid, run_id: True)
    second = call("start_book", seed=SEED)
    assert second.error and "already being written" in second.error


def test_bad_arguments_are_tool_errors_not_crashes(mcp):
    assert "seed" in call("start_book").error
    assert "seed_review" in call("start_book", seed=SEED, seed_review="maybe").error
    assert "cannot be set" in call("start_book", seed=SEED,
                                   settings={"llm.base_url": "x"}).error
    assert "no run" in call("book_status", id="missing").error
    assert "bad run id" in call("book_status", id="../etc").error
    assert "unknown tool" in call("delete_everything").error
    assert mcp.spawned == []


def test_a_question_is_read_and_answered(mcp, monkeypatch):
    run_id = call("start_book", seed=SEED).data["id"]
    job = mcp.module._job(run_id)
    job.pid = 4242
    monkeypatch.setattr(mcp.module, "_running", lambda pid, run_id: True)
    asked = webanswer.write_question(job.control / "ask", "Who wrote the letter?",
                                     default="unknown")
    pending = call("get_question", id=run_id).data["pending"]
    assert pending["id"] == asked["id"] and pending["live"] is True

    stale = call("answer_question", id=run_id, question_id="old", answer="x")
    assert "no such pending question" in stale.error
    assert asked["id"] in stale.error
    done = call("answer_question", id=run_id, question_id=asked["id"],
                answer="Her sister")
    assert done.data["answered"] is True
    assert webanswer.read_answer(job.control / "ask", asked["id"]) == "Her sister"


def test_a_retry_after_the_answer_was_read_is_not_an_error(mcp, monkeypatch):
    """Re-sending an answer the child already consumed succeeded; only a
    different answer to the same id is a conflict."""
    run_id = call("start_book", seed=SEED).data["id"]
    job = mcp.module._job(run_id)
    job.pid = 4242
    monkeypatch.setattr(mcp.module, "_running", lambda pid, run_id: True)
    asked = webanswer.write_question(job.control / "ask", "Who wrote it?")
    call("answer_question", id=run_id, question_id=asked["id"], answer="Her sister")

    # the child consumes it: the file is gone, the record remains
    assert webanswer.read_answer(job.control / "ask", asked["id"]) == "Her sister"
    assert not (job.control / "ask" / "answer.json").exists()

    again = call("answer_question", id=run_id, question_id=asked["id"],
                 answer="Her sister")
    assert again.data.get("duplicate") is True
    other = call("answer_question", id=run_id, question_id=asked["id"],
                 answer="Her brother")
    assert "different answer" in other.error


def test_get_question_says_when_an_answer_is_already_waiting(mcp, monkeypatch):
    """While the child has not yet read answer.json, a second send is a
    duplicate: the question reports answered: true."""
    run_id = call("start_book", seed=SEED).data["id"]
    job = mcp.module._job(run_id)
    job.pid = 4242
    monkeypatch.setattr(mcp.module, "_running", lambda pid, run_id: True)
    asked = webanswer.write_question(job.control / "ask", "Who wrote it?")
    assert call("get_question", id=run_id).data["pending"]["answered"] is False
    call("answer_question", id=run_id, question_id=asked["id"], answer="Her sister")
    assert call("get_question", id=run_id).data["pending"]["answered"] is True


def test_a_form_question_takes_a_list_of_answers(mcp, monkeypatch):
    run_id = call("start_book", seed=SEED).data["id"]
    job = mcp.module._job(run_id)
    job.pid = 4242
    monkeypatch.setattr(mcp.module, "_running", lambda pid, run_id: True)
    asked = webanswer.write_question(job.control / "ask", "Round 1",
                                     fields=[{"question": "a", "why": "", "default": ""},
                                             {"question": "b", "why": "", "default": ""}])
    call("answer_question", id=run_id, question_id=asked["id"], answers=["x", ""])
    answer = webanswer.read_answer(job.control / "ask", asked["id"])
    assert webanswer.form_replies(answer, 2) == ["x", ""]


def test_read_log_tails_and_follows(mcp):
    run_id = call("start_book", seed=SEED).data["id"]
    job = mcp.module._job(run_id)
    for n in range(10):
        job.append(f"line {n}")
    tail = call("read_log", id=run_id, max_lines=3).data
    assert tail["lines"] == ["line 7", "line 8", "line 9"] and tail["next"] == 10
    page = call("read_log", id=run_id, since=2, max_lines=4).data
    assert page["lines"] == ["line 2", "line 3", "line 4", "line 5"]
    assert page["next"] == 6 and page["more"] is True


def test_read_file_serves_only_listed_text_in_slices(mcp):
    run_id = call("start_book", seed=SEED).data["id"]
    directory = mcp.module._directory(run_id)
    chapters = directory / "chapters"
    chapters.mkdir()
    (chapters / "01-the-letter.md").write_text("abcdefghij", encoding="utf-8")

    first = call("read_file", id=run_id, path="chapters/01-the-letter.md",
                 max_chars=4).data
    assert first["text"] == "abcd" and first["next_offset"] == 4
    rest = call("read_file", id=run_id, path="chapters/01-the-letter.md",
                offset=4).data
    assert rest["text"] == "efghij" and rest["next_offset"] is None

    # the run's config and job journal are not readable, listed or not
    refused = call("read_file", id=run_id, path="config.yaml")
    assert "no file" in refused.error and "chapters/01-the-letter.md" in refused.error
    assert call("read_file", id=run_id, path="job/seed.md").error


def test_main_dispatches_mcp_before_anything_prints(monkeypatch, capsys):
    import main
    seen = {}

    def fake_serve(config=None):
        seen["config"] = config
        return 0

    monkeypatch.setattr(mcp_server, "serve", fake_serve)
    monkeypatch.setattr("sys.argv", ["main.py", "--mcp", "--config", "other.yaml"])
    with pytest.raises(SystemExit) as stop:
        main.main()
    assert stop.value.code == 0
    assert seen["config"] == "other.yaml"
    assert capsys.readouterr().out == ""


def test_the_web_app_serves_mcp_over_http(mcp):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    client = TestClient(mcp.module.app)
    init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "2025-06-18"}})
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == mcp_server.SERVER_NAME
    note = client.post("/mcp", json={"jsonrpc": "2.0",
                                     "method": "notifications/initialized"})
    assert note.status_code == 202
    started = client.post("/mcp", json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "start_book", "arguments": {"seed": SEED}}}).json()
    assert started["result"]["isError"] is False and len(mcp.spawned) == 1
    assert client.post("/mcp", content=b"{nope").status_code == 400
    assert client.get("/mcp").status_code == 405


def test_mcp_over_http_needs_the_token_when_one_is_set(mcp, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    monkeypatch.setenv("BOOKWRITER_TOKEN", "s3cret")
    client = TestClient(mcp.module.app)
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert client.post("/mcp", json=ping).status_code == 401
    ok = client.post("/mcp", json=ping, headers={"X-Bookwriter-Token": "s3cret"})
    assert ok.status_code == 200 and ok.json()["result"] == {}


def test_stop_after_reaches_the_command_and_status_says_paused(mcp, monkeypatch):
    run_id = call("start_book", seed=SEED, stop_after=2).data["id"]
    job, options = mcp.spawned[0]
    assert options["stop_after"] == 2
    command = mcp.module._command(job, options)
    assert command[command.index("--stop-after") + 1] == "2"

    # the child exits with main.PAUSED: the run is paused, not finished
    import main
    assert mcp.module.PAUSED_EXIT == main.PAUSED
    job.exit_code = main.PAUSED
    status = call("book_status", id=run_id).data
    assert status["state"] == "paused" and status["stop_after"] == 2

    # resuming sets the next stop; resuming without one writes to the end
    call("resume_book", id=run_id, stop_after=3)
    assert mcp.spawned[-1][0].options["stop_after"] == 3
    job.exit_code = main.PAUSED
    call("resume_book", id=run_id)
    options = mcp.spawned[-1][0].options
    assert options["stop_after"] is None
    assert "--stop-after" not in mcp.module._command(job, options)


def test_stop_after_must_be_a_positive_chapter(mcp):
    assert call("start_book", seed=SEED, stop_after=0).error
    assert mcp.spawned == []


def test_rework_chapter_starts_a_rework_job(mcp):
    run = call("start_book", seed="# A Book\n").data["id"]
    job = mcp.module._job(run)
    job.pid = None
    (job.directory / "state").mkdir()
    reply = call("rework_chapter", id=run, chapter=3,
                 instruction="rework scene 2 so it rains", text="My version.")
    assert reply.error is None, reply.error
    assert reply.data["result_file"] == "interim/rework_chapter_03.md"
    assert job.rework["chapter"] == 3
    request = json.loads((job.control / "rework.json").read_text())
    assert request["text"] == "My version." and request["apply"] is True


def test_rework_chapter_explains_a_missing_instruction_or_chapter(mcp):
    run = call("start_book", seed="# A Book\n").data["id"]
    assert "instruction" in call("rework_chapter", id=run, chapter=1).error
    assert call("rework_chapter", id=run, instruction="x").error


def test_the_seed_template_parses_cleanly_and_comes_with_questions():
    reply = call("get_seed_template")
    assert reply.error is None
    template = reply.data["template"]
    assert template.startswith("# ")
    sections = {q["section"] for q in reply.data["interview"]}
    assert {"Characters", "Outline", "Constraints", "Length"} <= sections
    # the template is itself a seed the writer reads without loss
    checked = call("check_seed", seed=template).data
    assert checked["ok"] and checked["problems"] == []
    assert checked["characters"] and checked["outline"] and checked["constraints"]
    assert checked["words_per_chapter"] == [2000]


def test_check_seed_reports_material_the_writer_would_not_read():
    seed = ("No title here\n\n## Characters\n\n- Nell: 36, a gardener.\n"
            "- **Gabriel** - the owner.\n\n## Outline\n\nFirst Nell arrives, "
            "then the storm comes.\n")
    checked = call("check_seed", seed=seed).data
    assert not checked["ok"]
    assert checked["characters"] == ["Gabriel"]
    problems = " ".join(checked["problems"])
    assert "Title" in problems
    assert "1 character bullet(s) have no bold name" in problems
    assert "no chapters were read" in problems
    assert call("check_seed").error


def test_check_seed_suggests_a_genre_profile():
    reply = mcp_server.tool_check_seed({"seed": "# T\n\n## Tone & Style\n\n"
                                                "Genre: a cosy mystery.\n"})
    assert reply["genre_profile_suggestion"] == "mystery"
    template = mcp_server.tool_get_seed_template({})
    assert any("book.genre_profile" in rule for rule in template["rules"])


@pytest.mark.parametrize("name, genre, chapters", [
    ("test_glasshouse_romance.md", "romance", 8),
    ("test_lighthouse_mystery.md", "mystery", 8),
])
def test_the_test_seeds_parse_cleanly(name, genre, chapters):
    """The two end-to-end test seeds (two genres): everything is read."""
    from pathlib import Path
    seed = (Path(__file__).resolve().parent.parent / "seeds" / name).read_text()
    reply = mcp_server.tool_check_seed({"seed": seed})
    assert reply["ok"], reply["problems"]
    assert len(reply["outline"]) == chapters
    assert reply["genre_profile_suggestion"] == genre
