# Skim This — full documentation

This is the complete reference for Skim This (commands `skim` and `skim-this`): every option, the environment variables, the providers,
how long transcripts are handled, how to use it as a Python library, the architecture and the project status. For a quick introduction, see the
[README](../README.md).

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Sources](#sources)
- [Flags](#flags)
- [Sources](#sources)
- [Environment variables](#environment-variables)
- [Providers and default URLs](#providers-and-default-urls)
- [Using it as a library](#using-it-as-a-library)
- [Architecture](#architecture)
- [Web interface](#web-interface)
- [Known issues](#known-issues)
- [Tests](#tests)
- [What we have, don't have, and plan to build](#what-we-have-dont-have-and-plan-to-build)

## Requirements

- Python **3.11 – 3.14** (`youtube-transcript-api` 1.2.x does not support 3.15 yet).
- A JavaScript runtime for yt-dlp to solve YouTube's challenges: **deno**, **bun** or **node** (any one; yt-dlp uses the first one installed and recent enough).
- An OpenAI-compatible LLM server (LM Studio, Ollama, MTPLX, OpenAI, …), unless you only use `--no-llm`. With no
  option, skim finds a local one by itself (see [Finding a server](#finding-a-server)).

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -e .          # runtime deps
.venv/bin/pip install -e ".[dev]"   # + pytest
.venv/bin/pip install -e ".[mlx]"   # + Apple Silicon native (mlx-lm)
```

The commands are `skim` and `skim-this` (or `python -m skim_this`).

## Quick start

```bash
skim 'https://youtu.be/XXXXXXXXXXX'                  # finds a running server: summary + key points
skim -p ollama -m llama3 -s keypoints 'URL'          # Ollama, key points only
skim -s sc 'URL'                                     # summary + each chapter (or detected sections) summarized
skim -f markdown -o notes.md 'URL'                   # save a Markdown report
skim --no-llm -f json 'URL'                          # metadata + transcript as JSON (pipeable)
skim -b http://192.168.1.50:1234/v1 -m 70b 'URL'     # any OpenAI-compatible server
skim -l pt-pt -tm 'URL'                                # European Portuguese, with timing footer
skim 'https://example.com/article'                       # any other http(s) URL: the webpage, summarized
skim --input-file notes.md                                 # a local text file
skim -t - < pasted-text.txt                                    # text from stdin
skim -c 'URL'                                                 # after the run, keep asking in a chat REPL
skim history                                                       # the reports this computer stored
skim -lm                                             # list models on the server (no URL needed)
```

Quote URLs in zsh: `?` and `&` are glob/shell characters.

Accepted YouTube URLs: `youtube.com/watch?v=`, `/shorts/`, `/embed/`, `/live/`, `/v/`, `youtu.be/`, `m.`/`music.` subdomains, `youtube-nocookie.com`, with or without `https://`, or a bare 11-character video ID. Any other http(s) URL is taken as a webpage and summarized from its text, and a local file path as a text file — see [Sources](#sources).

## Flags

| Flag | Short | Default | Purpose |
|---|---|---|---|
| `--provider` | `-p` | `lmstudio` | LLM backend preset: `lmstudio` `ollama` `mtplx` `openai` `custom` `mlx` |
| `--model` | `-m` | auto | Model name; partial names are matched (e.g. `-m qwen3.8`). Required for `custom`. |
| `--api-base` | `-b` | preset | Base URL override |
| `--api-key` | `-k` | `no-key` | API key |
| `--sections` | `-s` | `summary,keypoints` | What to generate, comma-separated: `summary`, `keypoints`, `chapters`, `questions` (with `-q`), `analysis` (the same as `-a`); or their letters run together: `s`, `k`, `c`, `q`, `a` (`-s sc` = summary + chapters). Only the requested sections are sent to the LLM. An invalid value exits with `2` and says why (`sksaq (the letter "s" is repeated)`, `sx ("x" is not a section letter)`), followed by the sections and their letters. |
| `--lang` | `-l` | English | Output language as an ISO 639 code (e.g. `pt`, `pt-pt`, `pt-br`, `zh-cn`); expanded to a full name for the LLM and also used to choose the transcript language |
| `--size` |  | `l` | Verbosity: `xs` `s` `m` `l` `xl` |
| `--format` | `-f` | `terminal` | Output format: `terminal` `markdown` `json` |
| `--save` | `-o` | — | Write the output to a file (plain text for `terminal`) |
| `--include-transcript` | `-it` | off | Include the transcript text in the output |
| `--no-llm` | `-nl` | off | Metadata + transcript only, no LLM calls; `-q` and `-a` are ignored, with a note on stderr |
| `--refresh` | — | off | Fetch the video info and the transcript from YouTube again and ask the LLM again; update the cache and the report history |
| `--no-cache` | — | off | Do not read or write the YouTube cache or the report history (cannot be used with `--refresh`) |
| `--timing` | `-tm` | off | Elapsed times + model / token / reasoning stats |
| `--timeout` | — | `120` | HTTP timeout in seconds (also the budget for waiting on a model load); every request streams, so it counts between pieces of the reply |
| `--think` | — | off | Let the model reason before answering (slower; the reply limit becomes 16384). Without it, reasoning is turned off for the models that allow it (see "Reasoning and the reply limit") |
| `--max-tokens` | — | `4096` (`16384` with `--think`) | Reply limit per request, in tokens; also `LLM_MAX_TOKENS`. Below 1 → exit 2 |
| `--max-chars` | — | from the model context | Max transcript characters sent to the LLM; `0` = no limit (see "Long transcripts") |
| `--debug` | — | off | Model config, source metadata and LLM prompts (truncated) |
| `--debug-full` | — | off | Like `--debug` with complete prompts; implies `--debug` |
| `--question` | `-q` | — | Ask a custom question about the video (repeatable, up to 10); answered in the output language |
| `--analyze` | `-a` | — | Analyze the sentiment, tone and pacing (a flag, no value; adds the `analysis` section — the CLI asks three dimensions, the web page five); one extra LLM call, after the other sections |
| `--video` | `-vd` | — | Explicit YouTube video ID or URL (overrides the positional) |
| `--webpage` | `-wp` | — | Explicit webpage URL (overrides the positional); see [Sources](#sources) |
| `--input-file` | `-if` | — | Local text file (overrides the positional); see [Sources](#sources) |
| `--text` | `-t` | — | Pasted text; `-` reads it from stdin (overrides the positional) |
| `--chat` | `-c` | off | After a successful run, enter a chat REPL over the same source (Ctrl-C stops the current answer, Ctrl-D leaves) |
| `--from-history` | — | — | Enter a chat REPL over a stored report, by its key (see `skim history`) |
| `--cancel` | — | — | Cancel the run going on in the web page |
| `--list-models` | `-lm` | — | List models on the server and show which one would be auto-selected (no URL needed) |
| `--list-languages` | `-ll` | — | List the supported `--lang` codes (no URL needed) |
| `--match-model` | `-mm` | — | Show which models match a partial name and which one wins (no URL needed) |
| `--cache-info` | — | — | Show where the YouTube cache and the report history are, how many entries they hold and how big they are (no URL needed) |
| `--cache-clear` | — | — | Delete the YouTube cache; the report history stays (no URL needed) |
| `--version` | `-v` | — | Print the version and the environment: Python, platform, packages, optional extras, providers and the `LLM_*` settings (the API key only as set / not set; an invalid `LLM_MAX_TOKENS` is shown and marked invalid). Runs before any other check. |
| `--help` | `-h` | — | Show help |

In `json` and `markdown` formats, stdout carries only the data; status messages go to stderr.

A run takes exactly one source; the CLI works out which one you mean from what you give it, and the flags above override it. See [Sources](#sources).

## Sources

| Source | How to ask for it | What the run fetches |
|---|---|---|
| YouTube | a YouTube URL or a bare 11-character video ID as the positional, or `--video` / `-vd` | metadata, the YouTube chapters and the transcript (requested language → English → any) |
| Webpage | any other http(s) URL as the positional, or `--webpage` / `-wp` | the page's text and metadata (`og:image` / `twitter:image` as the thumbnail); a page with too little text is an error |
| File | a local path as the positional, or `--input-file` / `-if` | the file's contents; only text-like extensions are accepted (`.txt`, `.md`, `.rst`, `.csv`, `.json`, `.html`, source files, …). The title comes from the first `#` heading (`.md`), the `<title>` tag (`.html`) or the file name |
| Text | `--text` / `-t`; `-` reads stdin | the text you paste or pipe in |

The web page has a tab per source (Text, File, Webpage, YouTube), and the
history tells them apart with a badge (YouTube, Webpage, Text, File, Chat).
A source other than YouTube has no YouTube chapters and no duration; with
`-s c`, the sections are the ones the LLM detects from the text (as for a
video without chapters).

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | (empty): find a running server; `lmstudio` when `-m` or `-b` is given | Provider preset name |
| `LLM_MODEL` | (empty) | Model name |
| `LLM_API_BASE` | preset default | Base URL override |
| `LLM_API_KEY` | `no-key` | API key |
| `LLM_MAX_TOKENS` | `4096` (`16384` with `--think`) | Reply limit per request (`--max-tokens`); a value that is not a whole number of 1 or more → exit 2 |
| `SKIM_CACHE_DIR` | the system cache folder | Where the YouTube cache lives (`youtube.sqlite`; library: `resolve_cache_dir()`) |
| `SKIM_DATA_DIR` | the system data folder | Where the report history lives (`history.sqlite`; library: `resolve_data_dir()`) |

Precedence: **flag > env > default**. An empty or blank value counts as not set, and surrounding spaces are removed.
The same rule applies everywhere, including `--list-models` and `--match-model` (which also use `LLM_API_BASE`)
and `--version`. Only the command line reads these variables; the library takes explicit values.

## Providers and default URLs

| Provider | Base URL |
|---|---|
| `lmstudio` | `http://localhost:1234/v1` |
| `ollama` | `http://localhost:11434/v1` |
| `mtplx` | `http://127.0.0.1:8000/v1` |
| `openai` | `https://api.openai.com/v1` |
| `mlx` | in-process, no server (Apple Silicon only; first use downloads ~300 MB for a 0.5B model) |
| `custom` | none: pass `--api-base` and `--model` |

### Finding a server

`skim 'URL'` with no `-p`/`LLM_PROVIDER`, no `-b`/`LLM_API_BASE` and no `-m`/`LLM_MODEL` (and not `--no-llm`) finds
the server to use by itself. With any of them, nothing changes: the provider you chose, or LM Studio when only `-m`
or `-b` is given. The web page works the same way when no provider, base URL or model is chosen.

1. **The history first.** A report already stored for that video and request, from any of the servers below, is
   shown again with no server running and no network. `--refresh` and `--no-cache` skip this, as always.
2. **Then the servers, in this order**, about one second each:

   | Order | Server | Address | Provider |
   |---|---|---|---|
   | 1 | LM Studio | `localhost:1234` | `lmstudio` |
   | 2 | MTPLX | `127.0.0.1:8000` | `mtplx` |
   | 3 | Ollama | `localhost:11434` | `ollama` |
   | 4 | `fm serve` (macOS 27 or later only) | `127.0.0.1:1976` | `custom` |

   The first server with a **loaded** model wins, and skim uses that model.
3. **It never loads a model**, with one exception: when no server has a model loaded but Ollama runs with downloaded
   models, skim uses Ollama's first downloaded model (not an embedding model), and Ollama loads it on the first
   request, which can take a while. LM Studio is never asked to load anything.

What you see:

- With LM Studio, nothing extra.
- With another server, one dim line on stderr, for example
  `LM Studio is not running; MTPLX is not running; using Ollama (qwen3:8b).`
- With no usable server, a message on stderr that lists what was tried, says how to start LM Studio or Ollama (and
  `fm serve` on macOS 27) and how to choose a server with `-p` and `-m`; exit code 1. A server that runs with no
  model gets its own line (for LM Studio: load one in the app, or `lms load <model>`).

When `fm serve` is the server found or chosen, skim applies its 10 000-character limit by itself (see below);
`--max-chars` given still wins. The history key keeps the limit and the model as you asked for them, so an
automatic run that finds LM Studio shares its stored reports with `-p lmstudio`.

### Apple's on-device model (macOS 27)

macOS 27 includes `fm`, a command-line tool for Apple's Foundation Models. Its `fm serve` command runs a local
OpenAI-compatible server, so the `custom` provider works with it as it is. Start the server yourself in another
window; Skim This only connects to it:

```bash
fm serve                                   # listens on 127.0.0.1:1976
skim -p custom -b http://127.0.0.1:1976/v1 -m system 'URL'
```

When `fm serve` is the only server running, `skim 'URL'` is enough: it is found, with `system` and the 10 000-character
limit (see [Finding a server](#finding-a-server)).

- **Before the first use:** turn Apple Intelligence on, and agree once to the `fm` terms with `sudo fm license`.
- **Models:** `system` runs on the Mac. `pcc` runs on Apple's Private Cloud Compute and only works when `fm serve` is
  started from the Terminal app.
- **Context:** the on-device model has about 4096 tokens for the instructions, the transcript and the reply together.
  The `custom` provider does not know that; skim applies the 10 000-character limit whenever the address is
  `fm serve`'s, chosen by hand or found. A Portuguese transcript used about 2400 prompt tokens and the combined
  reply about 170 (measured on 2026-11-06).
  - Longer transcripts are processed in parts of up to 10 000 characters (see "Long transcripts"): one request per
    part, then the summary over the notes. stderr shows `part 3/6 …` while they run.
- **Refusals:** the model applies Apple's default content guardrails. A video on a sensitive topic may be refused.
- **Terms:** the `fm` terms ask you not to access Apple's models programmatically "except as expressly permitted",
  and Apple has not said whether `fm serve` with other programs is covered. Use it at your own discretion. Apple's
  supported route for apps is the Foundation Models framework.

The [Perspective Server](https://github.com/techopolis/perspective-server) app also serves the on-device model, through
Apple's framework, at `127.0.0.1:11435` with the model `apple.local`. It should work the same way (not tested):

```bash
skim -p custom -b http://127.0.0.1:11435/v1 -m apple.local --max-chars 10000 'URL'
```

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

**Cache.** `YoutubeCache(path)` keeps YouTube metadata (7 days) and transcripts (forever) in an SQLite file, and
remembers for 7 days that a video has no transcript. `cached_fetchers(cache)` returns a `(fetch_metadata,
fetch_transcript)` pair to pass to `run()`, so a video already seen does not go back to YouTube; `refresh=True`
fetches again and updates the cache, and `on_hit(kind)` says what came from it (`"metadata"` or `"transcript"`).
A broken or unwritable cache never stops a run: it just fetches. The file goes in
`resolve_cache_dir() / YOUTUBE_FILE`: `SKIM_CACHE_DIR` when set, else the folder of the system
(`~/Library/Caches/skim-this` on macOS, `$XDG_CACHE_HOME/skim-this` or `~/.cache/skim-this` on Linux,
`%LOCALAPPDATA%\skim-this\Cache` on Windows). `resolve_data_dir()` (`SKIM_DATA_DIR`, else
`~/Library/Application Support/skim-this`, `~/.local/share/skim-this` or `%LOCALAPPDATA%\skim-this`) holds the
report history. On a metadata hit the `Video` has no `caption_tracks`, so the yt-dlp fallback for
transcripts is not used in that run.

**Report history.** `ReportHistory(path)` keeps whole reports in an SQLite file (`resolve_data_dir() /
HISTORY_FILE`) and never forgets them. `history_key(video_id=…, provider=…, model=…, lang=…, output_language=…,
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
| `src/skim_this/cli.py` | Typer CLI on top of `api.py`: argument parsing, validation by provider capabilities, terminal painting from the pipeline events, `--timing` footer, `--debug`. Escapes untrusted text for Rich and strips control characters. |
| `src/skim_this/pipeline.py` | The one orchestrator, `run()`: metadata → transcript → LLM calls, for every output format. Reports progress through events, and stops on `cancel`. Returns `(Report, usage_dict)`. |
| `src/skim_this/config.py` | `resolve()`: option > `LLM_*` variable > default; `cache_dir()` / `data_dir()` (`SKIM_CACHE_DIR` / `SKIM_DATA_DIR`, else the system folders). The only place that reads the environment. |
| `src/skim_this/cache.py` | The per-system cache and data folders (pure functions), `YoutubeCache` (SQLite) and `cached_fetchers` for `run()`. |
| `src/skim_this/history.py` | The report history: `ReportHistory` (SQLite), `history_key`, `report_to_data` / `report_from_data`. |
| `src/skim_this/about.py` | The `--version` data (`environment_info()`) and its text (`format_environment()`). |
| `src/skim_this/render/` | Markdown, JSON and plain-text output (no Rich), including the chapter section (`chapter_section`) and the time formats. |
| `src/skim_this/sections.py` | `parse_sections`: the `-s` names and one-letter abbreviations. |
| `src/skim_this/tasks/` | One module per task (`summary`, `keypoints`, `combined`, `questions`, `analysis`), each with a pure `build_prompt` and `parse`; `parts.py` (`split_lines`, `split_chapters`, `lines_by_chapter`) and `notes.py` (the notes and condense prompts, `join_notes`, `group_notes`) for long transcripts; `chapters.py` (the chapter summaries: blocks, groups, prompt, `parse`); `detect.py` (section detection: timed text, prompt, `parse`, `to_summaries`); `replies.py` (JSON in replies); `sizes.py` (`--size` tables); `system_prompt()`; `languages.py`. |
| `src/skim_this/models.py` | Dataclasses: `TranscriptLine`, `Transcript`, `Chapter`, `Video` (with the YouTube chapters), `ChapterSummary`, `Report`. |
| `src/skim_this/youtube.py` | URL parsing, metadata (and chapters) via yt-dlp, transcripts via youtube-transcript-api (requested language → English → any). |
| `src/skim_this/llm/__init__.py` | `make_llm()` factory and the notes / condense / summary / key points / combined / chapters / question / analysis calls. |
| `src/skim_this/llm/selection.py` | Model selection: partial matching, scoring, automatic choice, one-token probe (`resolve_model`). |
| `src/skim_this/llm/budget.py` | Transcript budget from the model context, the cut (`transcript_budget`, `fit_transcript`) and the cut / split notices. |
| `src/skim_this/llm/providers/` | One provider per server (LM Studio, Ollama, MTPLX, OpenAI, custom) plus in-process `mlx`; registry `get_provider()`. |
| `src/skim_this/llm/base.py` | `Llm` protocol, `LlmConfig`, `LlmUsage`, `LlmError`, `NotSupportedError`, `Cancelled`. |
| `src/skim_this/llm/lazy.py` | `LazyLlm`: a session built on a background thread, so the model loads while the video is fetched. |
| `src/skim_this/llm/mlx_local.py` | The in-process MLX session (Apple Silicon); hides the `<think>` block. |
| `src/skim_this/llm/openai_http.py` | `OpenAiCompatibleLlm`: httpx client with SSE streaming and a non-streaming fallback (protocol only). |

### Key features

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
- **Errors**: one-line messages, no tracebacks. Exit codes: `0` ok, `1` runtime error (video not found, LLM failure, YouTube blocking), `2` invalid input (bad URL, bad `--size`, bad `--sections`, negative `--max-chars`, `--max-tokens` below 1, a bad `LLM_MAX_TOKENS`).
- **Videos that cannot be read**: a video that is gone (private, deleted, removed) shows `Video not found (deleted
  or private?)`. Any other refusal from YouTube shows what YouTube said, e.g. `Video unavailable (YouTube: This video
  is not available)` or `Video unavailable (YouTube: Sign in to confirm you're not a bot.)`, without yt-dlp's advice
  about its own options.
- **YouTube blocking**: if YouTube rate-limits the transcript request from your IP, the CLI says so and exits 1 instead of silently summarizing only the title and description.
- **T-shirt sizes**: `--size xs|s|m|l|xl` controls sentence / point counts.
- **Sources**: YouTube, webpage, local text file or pasted text — one per run, worked out from what you give it and overridable with flags (see [Sources](#sources)).
- **Chat**: `skim -c` opens a REPL over the source it just summarized; `--from-history <key>` reopens a stored report (`skim history` lists them). The web page's chat tab does the same, and saves the conversation to the history.

### Timing footer (with `-tm` / `--timing`)

```
  timings: fetch 1.88s, summary 18.44s, keypoints 20.45s (total 40.78s)
  model: qwen3.6-35b-a3b-splash
  tokens: 6866 total (2238 prompt + 4628 completion)
  reasoning: 4481, text: 147
  TTFT: 0.569s
```

With a long transcript, the timings line has a `parts …s` entry right after fetch (the parts and the condensing
together), and with `-s c` a `chapters …s` entry after the summary and key points. The requests and tokens include
them.

### Terminal output

```
  Video Title Here
  Channel Name  ·  Dur. 34m10  ·  12 chapters  ·  2026-10-30

  <streaming summary text in the requested language>

  <streaming key points>
```

Durations display as `Dur. 34m10`, dates as `YYYY-MM-DD`. Without `-tm`, no footer is printed.

## Web interface

Start the web page with `skim-this-serve` (or `python -m skim_this.web`). If you
installed the `web` extra (`pip install -e ".[web]"`), Starlette + uvicorn is used; without the extra
the built-in `ThreadingHTTPServer` starts with a one-line warning on stderr, and
`--server starlette` without the extra exits with code 2. Default port is 8765;
`--no-browser` skips opening the browser. It listens on `127.0.0.1` only.

**What the page does:** the run form (a tab per source — pasted text, a file you drop in, a webpage URL, a YouTube address — plus the sections, language, size, questions and two checkboxes: ignore the stored report, refetch the source), the report (the result appears as it is written, in tabs: Summary, Chapters, Analysis, Chat; the title bar offers Rerun, Discard and Copy as Markdown; Stop cancels it), and the stored reports on the left (newest first; a search box filters by title, channel and model, and two dropdowns filter by source and by model; rows of the same source can be grouped under one header, and an edit mode renames or deletes them). A request already in the history is shown from there, without the LLM; "Ignore the stored report" asks the model again. Only one summary runs at a time: Summarize while one is running shows the running one, and reloading the page during a run shows it again from the start. When no provider, base URL or model is chosen (all three empty), the page finds a running server like `skim 'URL'` does (see [Finding a server](#finding-a-server)): the provider list then shows `automatic`; the server used is shown as a notice; no server gives the same message as an error. When the analysis is asked for, the page also draws the speaking pace along the video (words per minute from the transcript, no model), with dashed lines at the chapters; a bar opens the video at that moment.

**Follow-ups and actions:** the Chat tab answers questions about the report — about its content or the model's own knowledge; clicking an analysis card, or one of its feature chips, pre-fills a follow-up question in the report's language, and Clear chat deletes the conversation while keeping the report on screen. The title bar's Discard deletes the open report from the history, after a confirmation. The Chapters tab fills progressively, group by group, while the run continues; when the video has no chapters of its own the sections are detected from the transcript and the tab carries a notice saying so.

![The run form: a tab per source (Text, File, Webpage, YouTube), the sections, language, size and questions, and the stored reports on the left](screenshots/web-ui-new-report-form.png)

![A finished report: the title bar with Rerun and Copy, the tabs, the video's metadata and links, and the summary](screenshots/web-ui-summary.png)

![The chapters tab: each chapter with its start time and a short summary](screenshots/web-ui-chapters.png)

![The analysis tab: the five dimension cards (sentiment, tone, structure, clarity, pacing) and the speaking-pace chart along the video](screenshots/web-ui-analysis.png)

**Options:** `--port <n>`, `--server {starlette,stdlib}`, `--no-browser`, `--log`, `--log-file <path>`. On the
page: the Settings button opens a panel with the settings (provider, API base
URL, model listed from the server, max tokens, think, theme) stored in `web-settings.json`
in the data folder; the CLI does not read these settings. The page remembers each
provider's address and model, so switching providers does not mean typing them
again. The panel lists the LM Studio, MTPLX and Ollama servers running on this
computer with the models they have loaded (on macOS 27 or later, `fm serve` is also
listed when it has loaded models), and a click uses one; choosing a server that is
not the provider's default keeps its address. The panel also has a Storage block:
the YouTube cache (the videos and transcripts this computer fetched)
and the report history, each with a count and a Clear button; clearing asks for a
confirmation first and is refused while a summary runs.

![The Settings panel: the LLM server, the theme, the running servers and the storage](screenshots/web-ui-settings.png)

The page never stores the API key (it comes from `LLM_API_KEY` when
`skim-this-serve` starts); the panel says when the chosen provider needs one that
is not set (a message appears next to the provider dropdown).

**Security:** only requests with a `Host` of `127.0.0.1:<port>` or
`localhost:<port>` are answered — a request from another site is rejected. Every
request that changes something (anything but GET) must carry the page's token in
the `X-Skim-Token` header. The response header
`Content-Security-Policy: default-src 'self'` blocks external resources.

**Stored reports:** the same SQLite file and keys as the CLI — a request from the
page and a request from the CLI with the same options are the same entry. The
"Stored reports" list on the page shows them, newest first; opening one needs no
LLM and no YouTube call.

### Files

| File | Purpose |
|---|---|
| `src/skim_this/web/__init__.py` | The entry point: `skim-this-serve` (or `python -m skim_this.web`) starts a server on 127.0.0.1 and opens the page in the browser; picks Starlette when available. |
| `src/skim_this/web/core.py` | The HTTP behaviour: `WebCore.handle()` checks Host, token and routes (page, static files, API endpoints for info, settings, models, runs, cancellation, events, history, and storage: `GET /api/storage` and `POST /api/storage/clear`). |
| `src/skim_this/web/events.py` | The run's events as JSON-safe dicts and the SSE wire format; builders for every event type and `error_message()`. |
| `src/skim_this/web/jobs.py` | One run at a time: `Job` (events, streaming, always one final event), `JobManager` (start, get, cancel; keeps the last 10 runs), and `run_summary` (settings → automatic discovery (history → discover) or chosen provider → summary request → history → runner). |
| `src/skim_this/web/settings.py` | The page's settings: `WebSettings` stored in `web-settings.json`; page choices beat `LLM_*` env variables; `list_models` queries the server (no model loaded). |
| `src/skim_this/web/server_stdlib.py` | The built-in HTTP server: a thin adapter over `ThreadingHTTPServer` (daemon threads, HTTP/1.1, body capped at 1 MiB, listens on 127.0.0.1 only). |
| `src/skim_this/web/server_starlette.py` | Starlette + uvicorn: the recommended server; `make_app` and `make_server` with the same interface as the built-in server (port binding, shutdown). |
| `src/skim_this/web/static/` | The client files: `index.html` (page structure), `app.js` (logic), `view.js` (the run's events turned into what the page shows, no DOM), `style.css` (look). |

## Known issues

- **The analysis uses the cut transcript**: with `-a`, a long transcript loses its middle for the analysis only (the summary, key points and questions use the parts).
- **Long transcripts cost more requests**: one per part, plus the condensing when the notes do not fit. On a slow local model this takes minutes; `--timing` shows them.
- **No automatic budget outside LM Studio**: with Ollama, MTPLX, OpenAI or a `custom` on an address other than `fm serve`'s, a transcript longer than the model's context is sent whole. Use `--max-chars` there.
- Without `--lang`, the output is in English, not in the transcript's language.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

The suite runs offline (YouTube and the LLM are mocked), and `tests/conftest.py` refuses any real request to a local
LLM server (ports 1234, 11434, 8000, 1976 for `fm serve` and 11435 for Perspective Server), so a test can never load a model on yours. It also points `SKIM_CACHE_DIR` and `SKIM_DATA_DIR` at a temporary
folder for every test, so no test reads or writes your real cache or history. It covers CLI rendering and markup safety, URL parsing, transcript language fallback, the HTTP client (streaming, fallback, errors, model listing against a local fake server), model resolution, transcript budgets, the pipeline, long transcripts in parts, cancelling, chapters, the YouTube cache and the report history.

---

## What we have, don't have, and plan to build

This is a single-purpose tool: **summarize YouTube videos via a local or remote LLM**.
Everything else is deferred; the tables below list what is planned and what is not.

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
- A local YouTube cache (SQLite in the system cache folder): video info for 7 days, transcripts for good, so a
  video already seen does not go back to YouTube; `--refresh`, `--no-cache`, `SKIM_CACHE_DIR`
- A report history (SQLite in the system data folder): the same request shows the stored report without the LLM;
  `SKIM_DATA_DIR`; `--cache-info`, `--cache-clear`
- An importable library, `skim_this.api`, with progress events and cancelling
- Four sources per run: YouTube, webpage, local text file, pasted text (worked out from what you give it, overridable with flags)
- Chat: a REPL in the terminal (`-c`, `--from-history`, `skim history`) and a chat tab in the web page, with the conversations saved to the history
- One-line error messages and exit codes 0 / 1 / 2
- A local web page (`skim-this-serve`): URL, sections, language, size, custom questions, "Ask again"; result streams as written; settings (provider, API base, model, max tokens, think) stored in `web-settings.json`; security (loopback-only Host, token check, CSP header); shared history with the CLI (same SQLite, same keys).

### ❌ Not implemented — Deferred

| Feature | Status | Reason |
|---|---|---|
| **Media and office files** (audio/video/PDF/docx/xlsx) | Deferred indefinitely | Requires `whisper` + multiple parsers (~2–5 GB models). Plain text files are done (`--input-file`, the File tab). |
| **Web page processing** (RSS feeds, whole sites) | Deferred | Single pages are done (`--webpage`, or any non-YouTube URL); feeds would need `feedparser`. |
| **YouTube Audio Descriptions** (AD transcript) | **Blocked** (investigated) | ADs are audio-only tracks. `yt-dlp` has no AD support. Would require a full ASR pipeline (~2–5 GB). |
| **Desktop GUI (native window)** | Not built | The web page (`skim-this-serve`) is the GUI for now; `skim_this.api` has what a native app would need (progress events, a background model load, `cancel`). |
