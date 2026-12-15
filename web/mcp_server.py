"""MCP server: drive the book writer from an agent (Hermes, Claude, ...).

Started by `main.py --mcp`. It speaks the Model Context Protocol's stdio
transport: one JSON-RPC 2.0 message per line on stdin, one reply per line on
stdout. That transport is small enough to implement with the standard
library, so it needs no SDK (initialize, ping, tools/list, tools/call).

It is a second front end on the web GUI's job layer (web/app.py), not a new
one: every tool calls the same functions the page's endpoints do. So a book
started here is `main.py` in its own detached subprocess and directory under
output/web/<run>/, exactly like one started from the browser. It keeps being
written when the agent disconnects and this server exits, the GUI lists it
and can watch it, and one book at a time is still enforced across both.

A run takes hours, so no tool waits for it: start_book returns a run id, and
the agent polls book_status / read_log, answers the seed review's questions
(get_question / answer_question: the same file handshake the page uses,
shared/webanswer.py), and reads the result with read_file.

stdout is the protocol channel: anything else printed on it would corrupt
the stream, so serve() points sys.stdout at stderr and keeps the real stdout
for replies. Children write to their own run.log, never to this process.
"""

import json
import sys
from pathlib import Path

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "multi-agent-book-writer"
SERVER_VERSION = "0.1.0"
LOG_LINES = 200             # read_log's default: enough to see what it is doing
MAX_CHARS = 40000           # read_file's default slice (a chapter is ~10-60k)

INSTRUCTIONS = """\
Writes whole books from a seed prompt with a local multi-agent pipeline
(seed review -> story bible -> outline -> research -> drafts -> edit). A book
takes minutes to hours, so tools return at once: start_book gives a run id,
then poll book_status (chapter counts, ETA) or read_log. While the seed review
runs in 'ask' mode it waits for answers: check get_question and reply with
answer_question (unanswered questions time out after ~15 minutes and the seed
is kept as written). Only one book is written at a time. Read the results
with read_file using a path from book_status's `files` list. Runs are shared
with the book writer's web GUI and keep going if this server exits."""


class ToolError(Exception):
    """A tool failed in a way the agent should be told about (isError)."""


def _web():
    # Imported on first use: web.app needs the optional `web` extra, and the
    # error should arrive as a tool result, not kill the server at startup.
    from web import app
    return app


def _call(fn, *args, **kwargs):
    """Run a web-layer function, turning its HTTP errors into tool errors."""
    from fastapi import HTTPException
    from pydantic import ValidationError
    try:
        return fn(*args, **kwargs)
    except HTTPException as e:
        raise ToolError(str(e.detail)) from None
    except ValidationError as e:
        raise ToolError(f"invalid arguments: {e}") from None


def _run_id(args):
    run_id = args.get("id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ToolError("'id' (a run id from list_books or start_book) is required")
    return run_id.strip()


def _int(args, key, default, low=0):
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or int(value) != value or value < low:
        raise ToolError(f"'{key}' must be a whole number >= {low}")
    return int(value)


# ------------------------------------------------------------------ tools

def tool_get_config(args):
    web = _web()
    reply = _call(web.api_config)
    if args.get("include_models"):
        reply["models"] = _call(web.api_models)
    return reply


def tool_list_books(args):
    return _call(_web().api_runs)


def tool_start_book(args):
    web = _web()
    seed = args.get("seed")
    if not isinstance(seed, str) or not seed.strip():
        raise ToolError("'seed' is required: the book's seed prompt (markdown)")
    fields = {k: args[k] for k in ("chapters", "model", "plan_only",
                                   "seed_review", "settings")
              if args.get(k) is not None}
    if fields.get("seed_review") not in (None, "ask", "warn", "auto", "off"):
        raise ToolError("'seed_review' must be ask, warn, auto or off")
    request = _call(web.RunRequest, seed=seed, **fields)
    with web._start_lock:
        started = _call(web._start, request)
    return {**started, "next": "poll book_status; in seed review 'ask' mode "
                               "check get_question for questions to answer"}


def tool_resume_book(args):
    web = _web()
    request = _call(web.RunRequest, resume=_run_id(args))
    with web._start_lock:
        return _call(web._start, request)


def tool_book_status(args):
    status = _call(_web().api_status, _run_id(args))
    if not args.get("include_summaries"):
        for chapter in status.get("chapters", []):
            chapter.pop("summary", None)
    return status


def tool_read_log(args):
    web = _web()
    job = _call(web._job, _run_id(args))
    limit = _int(args, "max_lines", LOG_LINES, low=1)
    since = args.get("since")
    _, total = job.snapshot()
    start = (_int(args, "since", 0) if since is not None
             else max(0, total - limit))
    lines, total = job.snapshot(start)
    truncated = len(lines) > limit
    return {"lines": lines[:limit], "from": start,
            "next": start + min(len(lines), limit),
            "more": truncated, "state": web._state(job),
            "exit_code": job.exit_code}


def tool_get_question(args):
    return _call(_web().api_question, _run_id(args))


def tool_answer_question(args):
    web = _web()
    qid = args.get("question_id")
    if not isinstance(qid, str) or not qid:
        raise ToolError("'question_id' (the pending question's id) is required")
    if args.get("answers") is not None:
        answers = args["answers"]
        if not isinstance(answers, list):
            raise ToolError("'answers' must be a list of strings")
        # a form question's answer is a JSON list, one string per field
        answer = json.dumps([str(a) for a in answers], ensure_ascii=False)
    else:
        answer = args.get("answer", "")
        if not isinstance(answer, str):
            raise ToolError("'answer' must be a string")
    request = _call(web.AnswerRequest, id=qid, answer=answer)
    return _call(web.api_answer, _run_id(args), request)


def tool_stop_book(args):
    return _call(_web().api_stop, _run_id(args))


def tool_read_file(args):
    web = _web()
    run_id = _run_id(args)
    path = args.get("path")
    if not isinstance(path, str) or not path:
        raise ToolError("'path' is required: one of book_status's `files`")
    directory = _call(web._directory, run_id)
    listed = {f["path"] for f in web._files(directory)}
    # only what the GUI lists: the run's config, job journal and state/ stay out
    if path not in listed:
        raise ToolError(f"no file '{path}' in this run; readable files: "
                        + (", ".join(sorted(listed)) or "none yet"))
    target = (directory / path).resolve()
    if not target.is_relative_to(directory) or not target.is_file():
        raise ToolError(f"no file '{path}' in this run")
    if target.suffix != ".md":
        return {"path": path, "absolute_path": str(target),
                "note": "not a text file; open it from absolute_path"}
    text = target.read_text(encoding="utf-8", errors="replace")
    offset = _int(args, "offset", 0)
    limit = _int(args, "max_chars", MAX_CHARS, low=1)
    part = text[offset:offset + limit]
    end = offset + len(part)
    return {"path": path, "absolute_path": str(target), "text": part,
            "offset": offset, "total_chars": len(text),
            "next_offset": end if end < len(text) else None}


def tool_make_epub(args):
    web = _web()
    run_id = _run_id(args)
    reply = _call(web.api_epub, run_id)
    directory = _call(web._directory, run_id)
    reply["epubs"] = [str(directory / f["path"]) for f in web._files(directory)
                      if f["path"].endswith(".epub")]
    return reply


_ID = {"id": {"type": "string", "description": "run id (from list_books or start_book)"}}

TOOLS = {
    "get_config": (tool_get_config,
                   "The writer's defaults (model, chapters, words per chapter, seed "
                   "review mode) and the per-book settings start_book accepts, with "
                   "their current values, limits and choices.",
                   {"include_models": {"type": "boolean", "description":
                                       "also list the models the LLM endpoint offers"}},
                   []),
    "list_books": (tool_list_books,
                   "Every book run (newest first) with its state (running, finished, "
                   "interrupted), title and chapter counts; `live` lists the running one.",
                   {}, []),
    "start_book": (tool_start_book,
                   "Start writing a new book from a seed prompt. Returns at once with "
                   "the run id; the book is written in the background (minutes to "
                   "hours). Fails if a book is already being written. The seed is "
                   "markdown with sections such as # Title, ## Premise, ## Characters, "
                   "## World, ## Tone & Style, ## Constraints and an optional "
                   "## Outline (### Chapter N: Title + summary).",
                   {"seed": {"type": "string", "description": "the seed prompt (markdown)"},
                    "chapters": {"type": "integer", "minimum": 1, "description":
                                 "number of chapters (default: the seed's outline, "
                                 "else the config)"},
                    "model": {"type": "string", "description": "override llm.model"},
                    "plan_only": {"type": "boolean", "description":
                                  "stop after seed review, story bible and outline; "
                                  "resume_book later writes the book"},
                    "seed_review": {"type": "string",
                                    "enum": ["ask", "warn", "auto", "off"],
                                    "description":
                                    "ask: questions come through get_question; warn: "
                                    "report only; auto: accept every suggestion; off: "
                                    "skip. Default: the config's"},
                    "settings": {"type": "object", "description":
                                 "per-book overrides, dotted keys from get_config's "
                                 "`settings`, e.g. {\"book.words_per_chapter\": 3000}"}},
                   ["seed"]),
    "resume_book": (tool_resume_book,
                    "Continue a stopped, interrupted or plan-only run from its last "
                    "saved step, with the settings it was started with.",
                    _ID, ["id"]),
    "book_status": (tool_book_status,
                    "A run's state, exit code, elapsed seconds, per-chapter progress "
                    "(researched / drafted / edited), ETA and readable `files`.",
                    {**_ID, "include_summaries": {"type": "boolean", "description":
                                                  "include each chapter's outline summary"}},
                    ["id"]),
    "read_log": (tool_read_log,
                 "The run's console output. Without `since`, the last max_lines lines; "
                 "with it, lines from that index on (pass the previous reply's `next` "
                 "to follow the log).",
                 {**_ID, "since": {"type": "integer", "minimum": 0},
                  "max_lines": {"type": "integer", "minimum": 1,
                                "description": f"default {LOG_LINES}"}},
                 ["id"]),
    "get_question": (tool_get_question,
                     "The seed review's pending question, if any: its id, prompt, "
                     "default, and optionally details, choices ([key, label] pairs: "
                     "answer with a key) or fields (a form: answer with `answers`, one "
                     "string per field). `live` false means the run has stopped: "
                     "resume_book first. `context` is the recent log.",
                     _ID, ["id"]),
    "answer_question": (tool_answer_question,
                        "Answer the pending question. An empty answer takes the "
                        "default. For a form question pass `answers` instead.",
                        {**_ID, "question_id": {"type": "string"},
                         "answer": {"type": "string"},
                         "answers": {"type": "array", "items": {"type": "string"},
                                     "description": "a form's answers, one per field "
                                                    "('' takes that field's default)"}},
                        ["id", "question_id"]),
    "stop_book": (tool_stop_book,
                  "Stop a running book. The partial book is saved and resume_book "
                  "continues it later.",
                  _ID, ["id"]),
    "read_file": (tool_read_file,
                  "Read one of a run's text outputs (the book, seed, story bible, "
                  "chapters/NN-*.md, seed review report, research briefs): a path from "
                  "book_status's `files`. Long files come in slices: pass next_offset "
                  "back as offset.",
                  {**_ID, "path": {"type": "string"},
                   "offset": {"type": "integer", "minimum": 0},
                   "max_chars": {"type": "integer", "minimum": 1,
                                 "description": f"default {MAX_CHARS}"}},
                  ["id", "path"]),
    "make_epub": (tool_make_epub,
                  "Build an EPUB of the run's chapters (no LLM) and return its path.",
                  _ID, ["id"]),
}


def tool_list():
    return [{"name": name, "description": description,
             "inputSchema": {"type": "object", "properties": properties,
                             "required": required}}
            for name, (_, description, properties, required) in TOOLS.items()]


def call_tool(name, args):
    """The tools/call result for one tool: never raises for a tool's own
    failure (that is an isError result the agent can read and act on)."""
    entry = TOOLS.get(name)
    if entry is None:
        return _text(f"unknown tool '{name}'", error=True)
    if not isinstance(args, dict):
        return _text("arguments must be an object", error=True)
    try:
        return _text(json.dumps(entry[0](args), indent=1, ensure_ascii=False,
                                default=str))
    except ToolError as e:
        return _text(str(e), error=True)
    except ImportError as e:
        return _text(f"the book writer's web extra is not installed ({e}); "
                     "run `uv sync --extra web` and restart the MCP server",
                     error=True)
    except Exception as e:                  # report it, keep serving
        return _text(f"{type(e).__name__}: {e}", error=True)


def _text(text, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


# --------------------------------------------------------------- JSON-RPC

def handle(message):
    """The reply to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "invalid request")
    msg_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}
    if "id" not in message:                 # notifications get no reply
        return None
    if method == "initialize":
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        return _result(msg_id, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS
            else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": tool_list()})
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _error(msg_id, -32602, "tools/call needs a tool name")
        return _result(msg_id, call_tool(params["name"], params.get("arguments") or {}))
    return _error(msg_id, -32601, f"method not found: {method}")


def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, text):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": text}}


def serve(stdin=None, stdout=None, config=None):
    """Answer requests until stdin closes. `config` replaces the base
    config.yaml every new run copies (default: BOOKWRITER_CONFIG, else the
    repository's config.yaml, as for the web GUI)."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    sys.stdout = sys.stderr                 # keep stray prints off the protocol
    try:
        web = _web()
    except ImportError as e:
        print(f"[MCP] The MCP server needs the web extra ({e}). Run "
              "`uv sync --extra web` (or start it with `uv run --extra web "
              "main.py --mcp`).", file=sys.stderr)
        return 1
    if config:
        web.CONFIG_PATH = Path(config).resolve()
    print(f"[MCP] {SERVER_NAME} serving MCP on stdio", file=sys.stderr)
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            replies = [_error(None, -32700, "parse error")]
        else:
            batch = message if isinstance(message, list) else [message]
            replies = [r for r in map(handle, batch) if r is not None]
        for reply in replies:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
