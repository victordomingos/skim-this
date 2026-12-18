# Skim This — developers and reference

For extending the tool or embedding it in another program: the Python API,
the architecture, how the pieces work, the tests and the project status.
For the user guides, see the [README](../README.md), the
[command-line guide](cli.md) and the [web interface guide](web.md).

## Contents

- [Using it as a library](#using-it-as-a-library)
- [Architecture](#architecture)
- [How it works](#how-it-works)
- [Tests](#tests)
- [What we have, don't have, and plan to build](#what-we-have-dont-have-and-plan-to-build)

## Using it as a library

Everything is importable from `skim_this.api` (see its `__all__`). It reads no environment variables (except the
`resolve_*` helpers, meant for entry points such as a GUI) and prints nothing: you pass the values, and you get data
and events back.

```python
from skim_this.api import summarize

report = summarize("https://youtu.be/XXXXXXXXXXX", provider="ollama", model="llama3", lang="pt",
                   output_language="Portuguese", sections=("summary", "keypoints"))
print(report.summary)
print(report.keypoints)
```

`summarize(url)` alone uses LM Studio on `localhost:1234` (it does not look for a server); `think=True` and `max_tokens=N` work as `--think` and
`--max-tokens`. Pass `llm=` to use a session you built yourself (`make_llm(provider, model, api_base, api_key,
think=…, max_tokens=…)`, or a `LazyLlm` that loads in the background).
``no_llm=True`` (an option) runs the source without an LLM — metadata and transcript only: no session is built and the database stays out.
``store=False`` (an option) keeps the database out entirely — no history check, no cache, no saving; that is what the CLI passes.
``follow_up(report, question)`` answers a follow-up about a finished report — the request carries the title, description and transcript (fitted to the model context) plus the conversation pairs that fit; the CLI's ``-c`` REPL uses it.

To find a running server as the command line does, call `discover()`. It returns a `Found` (`provider`, `base_url`,
`model`, `loads` — true only for the Ollama exception —, `max_chars` — 10 000 for `fm serve` — and `note`, the line
to show, or `None` for LM Studio), or raises `NoServerFound` (an `LlmError` whose text is the whole message).
`DISCOVERY_PROVIDERS` lists the providers in the order they are asked, and `provider_chosen(option, env=None)` says
whether a provider was given (a non-blank option or `LLM_PROVIDER`).

For progress and a "Stop" button, call `run()` directly. It returns `(report, usage)` and takes events, all optional:

| Event | When |
|---|---|
| `on_metadata(video)` / `on_transcript(transcript)` | after each fetch |
| `on_stage_start(stage, detail)` / `on_stage_end(stage, detail, result, usage, elapsed)` | around each step (`fetch`, `part`, `condense`, `summary`, `keypoints`, `combined`, `chapters`, `chapter`, `question`, `analysis`); `part`, `condense`, `chapters` and `chapter` (one missing chapter, asked again) have the detail `(index, total)` |
| `on_chapters(chapters)` | once, with the finished `Report.chapters` list, before the questions (only when `"chapters"` is in `sections`) |
| `on_llm_token(token)` | each piece of streamed text |
| `on_notice(message)` | the transcript was cut or split into parts to fit the model; a part was left out; a group of notes could not be condensed; a chapter request failed, or some chapters got no summary; section detection failed for a part, or found nothing; a reply stopped at the reply limit or started repeating itself (`reply_notices(label, usage)` gives the texts) |
| `on_prompt(label, system, prompt)` / `on_debug(message)` | what `--debug` prints |

The usage dict has one entry per request group: `part_1`…`part_N` and `condense_1`…`condense_M` for a long
transcript, then `summary`, `keypoints` or `combined`, `chapters_1`…, `chapters_retry_N` (chapter N asked again), `question_1`…, `analysis`. `LlmUsage.truncated` and `LlmUsage.repeating` say a reply was cut. A part that was left out keeps the
requests it made (with no tokens).

Pass `cancel=threading.Event()` and set it from another thread to stop: `run` raises `Cancelled` between steps, while
the model loads, or at the next streamed token (every request streams, also the ones never shown).

To show results, `skim_this.render` turns a `Report` into Markdown, JSON or plain text.

**Chapters.** `Video.chapters` holds the YouTube chapters (`Chapter(start, end, title)`, from the metadata, no LLM).
With `sections=("summary", "chapters")`, `Report.chapters` holds one `ChapterSummary(start, end, title, summary,
source)` per chapter, with a summary of one or two sentences in the output language (`source="youtube"`). A
video without chapters gets the detected sections instead (`source="detected"`), or `[]`. Without `"chapters"` it
is `None`. `parse_sections("sc")` reads the same `-s` format as the CLI and raises `SectionsError` for unknown items (`.unknown`, and `.reasons` with why each run of letters is invalid; `SECTION_CHOICES` lists the sections and their letters). `run(analysis_dimensions=…)` takes any subset of the five dimensions (`sentiment`, `tone`, `structure`, `clarity`, `rhythm`); the CLI always asks the first three and the web page asks all five. `video.url_at(seconds)` gives the link to
the video at that point (`https://www.youtube.com/watch?v=ID&t=Ns`); `render.chapter_section(chapters, video=…)`
puts it on each chapter title line as `Line.link`.

**Cache and history.** One SQLite database holds what this computer stored — the web page and library callers;
the command line stores nothing (2026-12-16, plano-cli-efemero). `YoutubeCache(path)` keeps YouTube
metadata (7 days) and transcripts (forever), and remembers for 7 days that a video has no transcript. The path is
the one database (`storage.STORE_FILE`, `skim-this.sqlite`), which `service.open_cache()` and
`service.open_history()` open in the data folder (`resolve_data_dir()`: `SKIM_DATA_DIR` when set, else
`~/Library/Application Support/skim-this` on macOS, `~/.local/share/skim-this` on Linux, `%LOCALAPPDATA%\skim-this`
on Windows) — the same file holds the report history, the chat and the page settings. `cached_fetchers(cache)`
returns a `(fetch_metadata, fetch_transcript)` pair to pass to `run()`, so a video already seen does not go back to
YouTube; `refresh=True` fetches again and updates the cache, and `on_hit(kind)` says what came from it (`"metadata"`
or `"transcript"`). A broken or unwritable cache never stops a run: it just fetches. `resolve_cache_dir()`
(`SKIM_CACHE_DIR`, else the system cache folder) is the folder of the chapter thumbnails and of the low-quality
videos fetched to draw them. On a metadata hit the `Video` has no `caption_tracks`, so the yt-dlp fallback for
transcripts is not used in that run.

**Report history.** `ReportHistory(path)` keeps whole reports in the one database (`resolve_data_dir() /
storage.STORE_FILE`) and never forgets them. `history_key(video_id=…, provider=…, model=…, lang=…, output_language=…,
sections=…, size=…, max_chars=…, questions=…, analysis_dimensions=…, think=False, max_tokens=None)` gives the same text key for the same request
(the order of the sections does not matter, the order of the questions does). `put(key, report, provider=…, model=…,
sections=…)` stores a report, `get(key)` gives it back, `entries()` lists them newest first (`HistoryEntry`: key,
video, title, channel, time, provider, model, sections), and `delete(key)` / `clear()` remove them.
`report_to_data` / `report_from_data` turn a `Report` into JSON-safe data and back, transcript lines included;
`entry(key)` reads one entry and `count()` counts them (`YoutubeCache.counts()` gives the videos and transcripts). The CLI keys a report by the request (the model as asked for, `None` when automatic),
so the same request shows the stored report without loading the model.

## Architecture

### Files

| File | Purpose |
|---|---|
| `src/skim_this/__init__.py` | Version string (`__version__`). |
| `src/skim_this/__main__.py` | Entry point: `python -m skim_this …`. |
| `src/skim_this/api.py` | The public API: everything a script or a GUI needs (`__all__`), plus `summarize(url)`. |
| `src/skim_this/cli.py` | Typer CLI on top of `api.py`: argument parsing, validation by provider capabilities, terminal painting from the pipeline events, `--timing` footer, `--debug`. Ephemeral — every facade call carries `store=False`, no database (2026-12-16). Escapes untrusted text for Rich and strips control characters. |
| `src/skim_this/cli_sources.py` | Source detection and validation for the CLI: which kind the arguments and flags give (YouTube, webpage, file, text) and that there is exactly one. |
| `src/skim_this/pipeline.py` | The one orchestrator, `run()`: metadata → transcript → LLM calls, for every output format. Reports progress through events, and stops on `cancel`. Returns `(Report, usage_dict)`. |
| `src/skim_this/service.py` | The request wiring of the web page: `SummaryRequest`, `open_cache()` / `open_history()`, the background model build. The CLI no longer uses it (it stores nothing). No UI and no environment. |
| `src/skim_this/config.py` | `resolve()`: option > `LLM_*` variable > default; `cache_dir()` / `data_dir()` (`SKIM_CACHE_DIR` / `SKIM_DATA_DIR`, else the system folders). The only place that reads the environment. |
| `src/skim_this/storage.py` | The one SQLite database behind the web page and the library callers (`skim-this.sqlite` in the data folder; the CLI stores nothing): the schema of its tables and the one-time migration of the legacy files (on the web page's first start). |
| `src/skim_this/cache.py` | The per-system cache and data folders (pure functions), `YoutubeCache` (SQLite) and `cached_fetchers` for `run()`. |
| `src/skim_this/history.py` | The report history: `ReportHistory` (SQLite), `history_key`, `report_to_data` / `report_from_data`. |
| `src/skim_this/digest.py` | The rolling internal digest of a chat conversation that outgrows the model context (never shown to the user). |
| `src/skim_this/about.py` | The `--version` data (`environment_info()`) and its text (`format_environment()`). |
| `src/skim_this/render/` | Markdown, JSON and plain-text output (no Rich), including the chapter section (`chapter_section`) and the time formats. |
| `src/skim_this/sections.py` | `parse_sections`: the `-s` names and one-letter abbreviations. |
| `src/skim_this/tasks/` | One module per task (`summary`, `keypoints`, `combined`, `questions`, `analysis`), each with a pure `build_prompt` and `parse`; `parts.py` (`split_lines`, `split_chapters`, `lines_by_chapter`) and `notes.py` (the notes and condense prompts, `join_notes`, `group_notes`) for long transcripts; `chapters.py` (the chapter summaries: blocks, groups, prompt, `parse`); `detect.py` (section detection: timed text, prompt, `parse`, `to_summaries`); `replies.py` (JSON in replies); `sizes.py` (`--size` tables); `system_prompt()`; `languages.py`. |
| `src/skim_this/models.py` | Dataclasses: `TranscriptLine`, `Transcript`, `Chapter`, `Video` (with the YouTube chapters), `ChapterSummary`, `Report`. |
| `src/skim_this/youtube.py` | URL parsing, metadata (and chapters) via yt-dlp, transcripts via youtube-transcript-api (requested language → English → any). |
| `src/skim_this/sources.py` | One adapter per source kind; each returns the `(Content, Transcript | None)` pair that `pipeline.run` already consumes. |
| `src/skim_this/llm/__init__.py` | `make_llm()` factory and the notes / condense / summary / key points / combined / chapters / question / analysis calls. |
| `src/skim_this/llm/selection.py` | Model selection: partial matching, scoring, automatic choice, one-token probe (`resolve_model`). |
| `src/skim_this/llm/budget.py` | Transcript budget from the model context, the cut (`transcript_budget`, `fit_transcript`) and the cut / split notices; the chat conversation limit (`fit_conversation`). |
| `src/skim_this/llm/repetition.py` | Looping-reply detection: `RepetitionGuard` (streaming and whole replies) and `trim_repetition`. |
| `src/skim_this/llm/providers/` | One provider per server (LM Studio, Ollama, MTPLX, OpenAI, custom) plus in-process `mlx`; registry `get_provider()`. |
| `src/skim_this/llm/base.py` | `Llm` protocol, `LlmConfig`, `LlmUsage`, `LlmError`, `NotSupportedError`, `Cancelled`. |
| `src/skim_this/llm/lazy.py` | `LazyLlm`: a session built on a background thread, so the model loads while the video is fetched. |
| `src/skim_this/llm/mlx_local.py` | The in-process MLX session (Apple Silicon); hides the `<think>` block. |
| `src/skim_this/llm/openai_http.py` | `OpenAiCompatibleLlm`: httpx client with SSE streaming and a non-streaming fallback (protocol only). |

The web page (`src/skim_this/web/`):

| File | Purpose |
|---|---|
| `src/skim_this/web/__init__.py` | The entry point: `skim-this-serve` (or `python -m skim_this.web`) starts a server on 127.0.0.1 and opens the page in the browser; picks Starlette when available. |
| `src/skim_this/web/core.py` | The HTTP behaviour: `WebCore.handle()` checks Host, token and routes (page, static files, API endpoints for info, settings, models, runs, cancellation, events, history, translation, storage: `GET /api/storage` and `POST /api/storage/clear`). |
| `src/skim_this/web/events.py` | The run's events as JSON-safe dicts and the SSE wire format; builders for every event type and `error_message()`. |
| `src/skim_this/web/jobs.py` | One run at a time: `Job` (events, streaming, always one final event), `JobManager` (start, get, cancel; keeps the last 10 runs), and `run_summary` (settings → automatic discovery (history → discover) or chosen provider → summary request → history → runner). |
| `src/skim_this/web/settings.py` | The page's settings: `WebSettings` stored in the one database; page choices beat `LLM_*` env variables; `list_models` queries the server (no model loaded). |
| `src/skim_this/web/chapter_thumbnails.py` | The chapter thumbnails: one JPEG frame per chapter start, generated with `ffmpeg` from the cached video; `ThumbnailCache` and its limits (7 days, 100 MB). |
| `src/skim_this/web/video_fetch.py` | The low-quality video download the thumbnails need (`ensure_video`), skipped when the file is already there. |
| `src/skim_this/web/server_stdlib.py` | The built-in HTTP server: a thin adapter over `ThreadingHTTPServer` (daemon threads, HTTP/1.1, body capped at 1 MiB, listens on 127.0.0.1 only). |
| `src/skim_this/web/server_starlette.py` | Starlette + uvicorn: the recommended server; `make_app` and `make_server` with the same interface as the built-in server (port binding, shutdown). |
| `src/skim_this/web/static/` | The client files: `index.html` (page structure), `app.js` (logic), `view.js` (the run's events turned into what the page shows, no DOM), `style.css` (look). |

## How it works

The mechanics behind what the user guides describe — model selection, streaming, long transcripts, chapters:

- **Auto model detection**: when `--model` is omitted, queries the server and picks a model: prefers the loaded one, skips reasoning models when larger non-reasoning ones exist, and falls back to the best reasoning model when all are tiny (< 5B). Decimal-aware size parsing (`1.7b` → 1.7, not 7).
- **Partial model matching**: `-m qwen3.8` picks the best match by MoE > Splash > dFlash > MTP > quantization > size. An exact name (case-insensitive, with or without the `owner/` prefix) always wins. With local servers, each candidate gets a 1-token probe in that order, and the first one the server accepts is used. While a model loads, the probe waits (up to `--timeout`) instead of starting other loads. With `openai`, there is no probe (it would be a paid request). `-mm` shows the same order.
- **Model listing**: `-lm`, `-mm` and auto-detection send the API key (`-k` or `LLM_API_KEY`). They use `/v1/models`, falling back to Ollama's native `/api/tags`.
- **Background model loading**: in terminal mode the video header is printed while the model loads.
- **Combined call (automatic)**: when both summary and key points are requested, `json` and `markdown` ask for them in one LLM call, so the transcript is sent once (if the JSON reply cannot be parsed, two calls are made instead). The terminal makes two calls so each section streams as it is written. Questions and analysis are always separate calls.
- **Streaming with fallback**: SSE streaming with `stream_options.include_usage`, so token stats come from the stream when the server supports it (otherwise they stay at zero; no extra request is made). If the stream ends before any text (some LM Studio reasoning models only send `reasoning_content`), one non-streaming request is made. If it fails after text was shown, the error is reported instead of printing the text twice. An error sent inside the stream (as `fm serve` does) is reported at once, with no second request.
- **Reasoning models**: `reasoning_content` (chain of thought) is never streamed to the console; it is used only when a non-streaming reply has no `content`.
- **Reasoning and the reply limit**: the reasoning counts against the reply limit, and on 2026-11-08 a reasoning
  model used 4032 of 4096 tokens thinking and left every chapter summary empty. So answers come **without
  reasoning by default** where the model allows it: LM Studio says which models can turn it off
  (`GET /api/v1/models`, `capabilities.reasoning.allowed_options`), and those get `reasoning_effort: "none"`
  (measured: 12 s instead of 46 s, same quality). Other providers and models get nothing extra. `--think` lets the
  model reason and raises the limit to 16384; `--max-tokens N` (or `LLM_MAX_TOKENS`) sets it for every request.
  Both are part of the report history key.
- **Cut replies**: when a reply stops at the limit, stderr says which one and why, e.g. `The reply for chapter
  group 1 of 1 stopped at the reply limit (4096 tokens, 4032 of them reasoning); --max-tokens raises it.`
- **Replies that loop**: a small model can repeat the same text until the limit. When the end of a reply is the
  same block (20 to 400 characters) four times in a row, the stream stops at once (so the server stops writing),
  the extra copies are dropped, and stderr says `The reply for … started repeating itself and was cut.`
- **Usage tracking**: `usage` (prompt / completion / reasoning tokens) and `stats` (draft model, accepted draft tokens), server timing fields when reported, and client-side TTFT.
- **Language resolution**: `--lang` accepts ISO 639 codes, expanded to full English names (`pt-br` → "Brazilian Portuguese", `zh-cn` → "Simplified Chinese"). 92 codes are mapped; see `-ll`.
- **Long transcripts**: a transcript that does not fit the model is processed in parts, so nothing is dropped.
  - **Budget:** with LM Studio, it comes from the model's context (`/api/v0/models`: `loaded_context_length`, else `max_context_length`) and is `max(4000, (context − 3000) × 3)` characters. With `fm serve` (found or chosen) it is 10 000. With other providers there is no automatic budget: pass `--max-chars N`. `--max-chars 0` sends the whole transcript.
  - **Parts:** the caption lines are grouped into parts of up to the budget, cut at the pauses between lines. When the video has YouTube chapters, the cuts fall at chapter boundaries: small chapters in a row share a part, and only a chapter longer than the budget is split.
  - **Notes:** each part gets one request for short notes (facts, numbers, names, conclusions), written in the transcript's language and not streamed. The summary, key points and questions are then written from the notes of all parts, in the output language.
  - **Notes that do not fit:** when the joined notes are longer than the budget, consecutive parts' notes are condensed once more, one request per group. If they still do not fit, the final requests cut them.
  - **Failures:** a part that is too big for the model's context is split in two halves. A part that still fails is left out, with a notice; if every part fails, the run stops with the first error.
  - **Still cut:** the analysis (`-a`) always uses the cut transcript (the first two thirds of the budget and the end). The cut is also used when the budget is under 1000 characters, when the transcript would need more than 50 parts, or when no summary, key points or questions are requested.
  - **Notices and progress:** one line on stderr says when the transcript was split or cut. While the parts run, stderr shows `part i/n …` (and `notes i/m …` while condensing), also with `-f json`.
- **Chapter summaries** (`-s c`): the header shows how many chapters the video has (`· 12 chapters`), even without
  the section. With it, after the summary and key points, each YouTube chapter is listed with its start, title and
  length, and a summary of one or two sentences in the output language.
  - **Requests:** consecutive chapters share one request while they fit the budget; the reply is JSON. A chapter
    longer than the budget is cut, like the transcript. stderr shows `chapters i/n …`.
  - **Failures:** a cut JSON reply keeps the chapters it holds complete. Each chapter still missing then gets one
    request of its own, in plain text (stderr: `missing chapter k/m …`); a request that fails (an error from the
    server) is not retried, and an error in these single requests ends them. The chapters left without a summary
    get one notice; the titles and times still show. Without an LLM or a transcript, the chapters show without
    summaries.
  - **Videos without chapters:** the LLM detects 3 to 8 sections from the transcript, which it receives with a time
    mark `[mm:ss]` about every minute. They show under `Sections (detected)` (in JSON, `"source": "detected"`), each
    with its start, a short title, its length and a summary. A long transcript is sent in parts, one request each,
    and a section is only kept when its start falls inside its part. The first section starts at 0:00, each one ends
    where the next starts, and sections in a row with the same title are merged. If nothing usable comes back,
    `No chapters in this video.` shows, with a notice. The header count stays for YouTube chapters only.
  - **Output:** a `Chapters` section in the terminal and in Markdown; a `chapters` list in JSON (only when requested).
    Each chapter links to the video at its start: a Markdown link on the timestamp, a `"url"` in JSON, and a
    terminal hyperlink (OSC 8) on the title line where the terminal supports it.
- **Conversation digest**: when a chat conversation outgrows the model's context, the dropped turns are summarised
  into a rolling internal digest (never shown to the user) that travels with the request; `fit_conversation`
  reserves space for it.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

The suite runs offline (YouTube and the LLM are mocked), and `tests/conftest.py` refuses any real request to a local
LLM server (ports 1234, 11434, 8000, 1976 for `fm serve` and 11435 for Perspective Server), so a test can never load a model on yours. It also points `SKIM_CACHE_DIR` and `SKIM_DATA_DIR` at a temporary
folder for every test, so no test reads or writes your real cache or history. It covers CLI rendering and markup safety, URL parsing, transcript language fallback, the HTTP client (streaming, fallback, errors, model listing against a local fake server), model resolution, transcript budgets, the pipeline, long transcripts in parts, cancelling, chapters, the YouTube cache and the report history.

## What we have, don't have, and plan to build

Skim This started as a YouTube summarizer and grew into a multi-source skimmer with two interfaces (the command
line and the local web page). The tables below list what is implemented and what is deferred.

### ✅ Implemented

- YouTube video summarization (metadata + transcript → LLM → summary + key points)
- 3 output formats: terminal (streaming), markdown, json
- 3 output sections: `summary`, `keypoints`, or both (`--sections`); with both, `json`/`markdown` use one combined call
- Custom questions (`-q`, up to 10)
- Long transcripts processed in parts (YouTube chapters as boundaries), with progress on stderr
- Chapter summaries (`-s c`) from the YouTube chapters, or detected sections when there are none, and `-s` letters (`-s sc`); each chapter links to the video at its start
- 6 LLM presets: `lmstudio` `ollama` `mtplx` `openai` `custom` `mlx` (Apple Silicon in-process)
- 5 verbosity levels: `xs`, `s`, `m`, `l`, `xl`
- `--lang` output language (ISO codes expanded for the LLM)
- `--timing` per-stage times + model / token / reasoning stats, server timing, client-side TTFT
- Auto model detection, partial model matching, background model loading
- Streaming with a single non-streaming fallback; chain of thought never shown
- A reply limit per request (4096, 16384 with `--think`, or `--max-tokens` / `LLM_MAX_TOKENS`); answers without
  reasoning by default where the model allows it; notices for cut replies; a guard that stops replies that loop
- Post-generation text analysis via `--analyze` / `-a` (the CLI asks sentiment, tone and pacing; the web page analyses five dimensions: sentiment, tone, structure, clarity, pacing)
- `--debug` / `--debug-full`
- A local YouTube cache (the one SQLite database in the system data folder — the web page and library callers):
  video info for 7 days, transcripts for good, so a video already seen does not go back to YouTube; `SKIM_CACHE_DIR`
- A report history (the same database, for the web page): the same request shows the stored report without the
  LLM; `SKIM_DATA_DIR`
- An importable library, `skim_this.api`, with progress events and cancelling
- Four sources per run: YouTube, webpage, local text file, pasted text (worked out from what you give it, overridable with flags)
- Chat: a REPL in the terminal (`-c`, after any run or free-form) and a chat tab in the web page, with the conversations saved with the report
- The command line is ephemeral (2026-12-16): no history, no cache, no database — every run fetches fresh; `--no-llm` works on all four sources
- Translation in the web page: the transcript (a YouTube track first, the model otherwise) and the description, stored with the report
- Chapter thumbnails in the web page (generated on demand with `ffmpeg` from the cached video)
- One-line error messages and exit codes 0 / 1 / 2
- A local web page (`skim-this-serve`): URL, sections, language, size, custom questions, "Ask again"; result streams as written; settings (provider, API base, model, max tokens, think) stored in the one database; security (loopback-only Host, token check, CSP header); its own history and YouTube cache (the CLI is ephemeral).

### ❌ Not implemented — Deferred

| Feature | Status | Reason |
|---|---|---|
| **Media and office files** (audio/video/PDF/docx/xlsx) | Deferred indefinitely | Requires `whisper` + multiple parsers (~2–5 GB models). Plain text files are done (`--input-file`, the File tab). |
| **Web page processing** (RSS feeds, whole sites) | Deferred | Single pages are done (`--webpage`, or any non-YouTube URL); feeds would need `feedparser`. |
| **YouTube Audio Descriptions** (AD transcript) | **Blocked** (investigated) | ADs are audio-only tracks. `yt-dlp` has no AD support. Would require a full ASR pipeline (~2–5 GB). |
| **Desktop GUI (native window)** | Not built | The web page (`skim-this-serve`) is the GUI for now; `skim_this.api` has what a native app would need (progress events, a background model load, `cancel`). |