# Skim This — command-line guide

Everything about the `skim` and `skim-this` commands: requirements, options,
sources, providers, output, cache and history. For what the project is and
does, see the [README](../README.md); for the web page, see the
[web interface guide](web.md).

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Sources](#sources)
- [How a run works](#how-a-run-works)
- [Chat](#chat)
- [Cache and history](#cache-and-history)
- [Flags](#flags)
- [Environment variables](#environment-variables)
- [Providers and default URLs](#providers-and-default-urls)
- [Finding a server](#finding-a-server)
- [Apple's on-device model (macOS 27)](#apples-on-device-model-macos-27)
- [Output](#output)
- [Errors and exit codes](#errors-and-exit-codes)
- [Known issues](#known-issues)

## Requirements

- Python **3.11 – 3.14** (`youtube-transcript-api` 1.2.x does not support 3.15 yet).
- A JavaScript runtime for yt-dlp to solve YouTube's challenges: **deno**, **bun** or **node** (any one; yt-dlp uses the first one installed and recent enough).
- An OpenAI-compatible LLM server (LM Studio, Ollama, MTPLX, OpenAI, …), unless you only use `--no-llm`. With no
  option, skim finds a local one by itself (see [Finding a server](#finding-a-server)).

The Python packages it needs: `yt-dlp>=2026.10.26`, `youtube-transcript-api>=1.2,<2`,
`typer>=0.27,<0.28`, `rich>=14,<16`, `httpx>=0.28,<1`.

## Install

This application is not on PyPI yet. To install the current development
version, clone this repository and install it in a virtual environment:

```
python3 -m venv .venv
.venv/bin/pip install -e .
```

Optional extras: `[mlx]` (Apple Silicon: MLX models in-process, no server),
`[web]` (Starlette + uvicorn, the recommended server for the web page) and
`[dev]` (pytest):

```
.venv/bin/pip install -e ".[mlx,web]"
```

It can be a good idea to keep this kind of Python app isolated in its own
virtual environment. Two convenient third-party tools for that are
[pipx](https://pypa.github.io/pipx) and [uv](https://docs.astral.sh/uv/). From
the repository folder, you could use one of these instead:

```
pipx install .
```

```
uv tool install .
```

After that, to run the application, just type `skim` in the Terminal,
followed by the address of a source. The longer `skim-this` command does
exactly the same.

## Quick start

```
skim 'URL'                                        # finds a running server: summary + key points
skim -p ollama -m llama3 -s keypoints 'URL'       # Ollama, key points only
skim -s sc 'URL'                                  # summary + each chapter (or detected sections) summarized
skim -f markdown -o notes.md 'URL'                # save a Markdown report
skim --no-llm -f json 'URL'                      # metadata + transcript as JSON (pipeable)
skim -b http://192.168.1.50:1234/v1 -m 70b 'URL' # any OpenAI-compatible server
skim -l pt-pt -tm 'URL'                          # European Portuguese, with timing footer
skim 'https://example.com/article'               # any other http(s) URL: the webpage, summarized
skim --input-file notes.md                       # a local text file
skim -t - < pasted-text.txt                      # text from stdin
skim -c 'URL'                                    # after the run, keep asking in a chat REPL
skim history                                     # the reports this computer stored
skim -lm                                         # list models on the server (no URL needed)
```

Quote URLs in zsh: `?` and `&` are glob/shell characters.

## Sources

| Source | How to ask for it | What the run fetches |
|---|---|---|
| YouTube | a YouTube URL or a bare 11-character video ID as the positional, or `--video` / `-vd` | metadata, the YouTube chapters and the transcript (requested language → English → any) |
| Webpage | any other http(s) URL as the positional, or `--webpage` / `-wp` | the page's text and metadata (`og:image` / `twitter:image` as the thumbnail); a page with too little text is an error |
| File | a local path as the positional, or `--input-file` / `-if` | the file's contents; only text-like extensions are accepted (`.txt`, `.md`, `.rst`, `.csv`, `.json`, `.html`, source files, …). The title comes from the first `#` heading (`.md`), the `<title>` tag (`.html`) or the file name |
| Text | `--text` / `-t`; `-` reads stdin | the text you paste or pipe in |

Accepted YouTube URLs: `youtube.com/watch?v=`, `/shorts/`, `/embed/`, `/live/`, `/v/`, `youtu.be/`, `m.`/`music.` subdomains, `youtube-nocookie.com`, with or without `https://`, or a bare 11-character video ID.

The web page has a tab per source (Text, File, Webpage, YouTube), and the
history tells them apart with a badge (YouTube, Webpage, Text, File, Chat).
A source other than YouTube has no YouTube chapters and no duration; with
`-s c`, the sections are the ones the LLM detects from the text (as for a
video without chapters).

## How a run works

A run follows the same steps, whatever the source:

1. **History first.** A report already stored for that video and request is shown again at once — with no server
   running and no network (see [Cache and history](#cache-and-history)). `--refresh` and `--no-cache` skip this.
2. **The server.** When no provider, base URL or model was chosen, skim finds a running server by itself (see
   [Finding a server](#finding-a-server)).
3. **The source.** The video's metadata and chapters (YouTube), the page's text, the file or the pasted text; for
   YouTube, the transcript in the requested language, else English, else any.
4. **The LLM.** The model loads in the background while the source is fetched, and the report is written as the LLM
   streams it. Summary and key points share one call in `json` and `markdown` (two in the terminal, so each section
   streams); chapters, questions and analysis are separate calls.
5. **Long transcripts** are processed in parts (cut at the video's chapters, when it has them) and the notes of all
   parts are condensed into the report, so nothing is left out. While the parts run, stderr shows `part i/n …`, and one
   line says when the transcript was split or cut. The mechanics are in the
   [developer reference](dev.md#how-it-works).

Status messages go to stderr; in the `json` and `markdown` formats, stdout carries only the data.

## Chat

- `skim -c 'URL'`: after a successful run, a chat REPL over the same source — ask about the report, or about
  anything else. Ctrl-C stops the current answer, Ctrl-D leaves.
- `skim -c` with no source: free-form chat with the model (a plain conversation, no report).
- `skim history`: lists the reports this computer stored, newest first. `skim --from-history <key>` opens a chat REPL
  over a stored report, by its key.
- The terminal conversation lives in memory only; the web page's chat tab saves its conversation with the report (see
  the [web interface guide](web.md)).
- With `--no-llm` there is nothing to chat about (`-c` is ignored, with a note on stderr).

## Cache and history

One SQLite database — `skim-this.sqlite`, in the data folder (`SKIM_DATA_DIR`, else the system data folder) —
holds what this computer stored, shared by the command line and the web page:

- **The YouTube cache**: video info for 7 days and transcripts for good, so a video already seen does not go back
  to YouTube; a video without a transcript is remembered as such for 7 days. A broken or unwritable cache never
  stops a run — it just fetches.
- **The report history**: every report this computer made, newest first, and it never expires. The same request
  (same source and same options) is shown from it at once, with no server and no model. The history keys a report
  by the request, so a run that finds a server automatically shares its reports with the same request run by hand
  (`-p lmstudio`).
- **The web page's settings** (the Settings panel), for completeness.

The cache folder (`SKIM_CACHE_DIR`, else the system cache folder) holds the chapter thumbnails and the
low-quality videos fetched to draw them. The legacy files of older versions (`youtube.sqlite`, `history.sqlite`,
`web-settings.json`) are moved into the one database the first time it runs, and each is renamed to
`<name>.pre-merge.bak`.

The related flags: `--refresh` fetches the video info and the transcript from YouTube again and asks the LLM again
(updates the cache); `--no-cache` reads and writes neither the cache nor the history; `--cache-info` (`-ci`) shows
where the database is, how many entries the cache and the history hold and how big they are; `--cache-clear`
(`-cc`) deletes the YouTube cache (the report history stays).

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
| `--think` | — | off | Let the model reason before answering (slower; the reply limit becomes 16384). Without it, reasoning is turned off for the models that allow it (see "Reasoning and the reply limit" in the [developer reference](dev.md#how-it-works)) |
| `--max-tokens` | — | `4096` (`16384` with `--think`) | Reply limit per request, in tokens; also `LLM_MAX_TOKENS`. Below 1 → exit 2 |
| `--max-chars` | — | from the model context | Max transcript characters sent to the LLM; `0` = no limit (see "Long transcripts" in the [developer reference](dev.md#how-it-works)) |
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
| `--cache-info` | `-ci` | — | Show where the database is, how many entries the YouTube cache and the report history hold and how big they are (no URL needed) |
| `--cache-clear` | `-cc` | — | Delete the YouTube cache; the report history stays (no URL needed) |
| `--version` | `-v` | — | Print the version and the environment: Python, platform, packages, optional extras, providers and the `LLM_*` settings (the API key only as set / not set; an invalid `LLM_MAX_TOKENS` is shown and marked invalid). Runs before any other check. |
| `--help` | `-h` | — | Show help |

A run takes exactly one source; the CLI works out which one you mean from what you give it, and the flags above
override it. See [Sources](#sources).

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | (empty): find a running server; `lmstudio` when `-m` or `-b` is given | Provider preset name |
| `LLM_MODEL` | (empty) | Model name |
| `LLM_API_BASE` | preset default | Base URL override |
| `LLM_API_KEY` | `no-key` | API key |
| `LLM_MAX_TOKENS` | `4096` (`16384` with `--think`) | Reply limit per request (`--max-tokens`); a value that is not a whole number of 1 or more → exit 2 |
| `SKIM_CACHE_DIR` | the system cache folder | The cache folder: the chapter thumbnails and the videos fetched for them (library: `resolve_cache_dir()`) |
| `SKIM_DATA_DIR` | the system data folder | The data folder, where the one database lives (`skim-this.sqlite`: the YouTube cache, the report history, the page settings; library: `resolve_data_dir()`) |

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

## Finding a server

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
   request, which can take a while. LM Studio is never asked to load anything. (The `mlx` provider is the other
   exception in spirit: it runs the model in-process, with no server to load.)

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

## Apple's on-device model (macOS 27)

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
  - Longer transcripts are processed in parts of up to 10 000 characters (see "Long transcripts" in the
    [developer reference](dev.md#how-it-works)): one request per part, then the summary over the notes. stderr shows
    `part 3/6 …` while they run.
- **Refusals:** the model applies Apple's default content guardrails. A video on a sensitive topic may be refused.
- **Terms:** the `fm` terms ask you not to access Apple's models programmatically "except as expressly permitted",
  and Apple has not said whether `fm serve` with other programs is covered. Use it at your own discretion. Apple's
  supported route for apps is the Foundation Models framework.

The [Perspective Server](https://github.com/techopolis/perspective-server) app also serves the on-device model, through
Apple's framework, at `127.0.0.1:11435` with the model `apple.local`. It should work the same way (not tested):

```bash
skim -p custom -b http://127.0.0.1:11435/v1 -m apple.local --max-chars 10000 'URL'
```

## Output

Three formats (`--format`): `terminal` (the default, streamed and painted with Rich), `markdown` and `json`. In
`json` and `markdown`, stdout carries only the data; status messages go to stderr. `--save` / `-o` writes the output
to a file (plain text for `terminal`).

The terminal output:

```
  Video Title Here
  Channel Name  ·  Dur. 34m10  ·  12 chapters  ·  2026-10-30

  <streaming summary text in the requested language>

  <streaming key points>
```

Durations display as `Dur. 34m10`, dates as `YYYY-MM-DD`. Without `-tm`, no footer is printed.

Every chapter links to the video at its start: a terminal hyperlink (OSC 8) on the title line where the terminal
supports it, a Markdown link on the timestamp, and a `"url"` in JSON.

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

## Errors and exit codes

Error messages are one line, no tracebacks. Exit codes: `0` ok, `1` runtime error (video not found, LLM failure,
YouTube blocking), `2` invalid input (bad URL, bad `--size`, bad `--sections`, negative `--max-chars`,
`--max-tokens` below 1, a bad `LLM_MAX_TOKENS`).

A video that is gone (private, deleted, removed) shows `Video not found (deleted or private?)`. Any other refusal
from YouTube shows what YouTube said, e.g. `Video unavailable (YouTube: This video is not available)` or
`Video unavailable (YouTube: Sign in to confirm you're not a bot.)`, without yt-dlp's advice about its own options.
If YouTube rate-limits the transcript request from your IP, the CLI says so and exits 1 instead of silently
summarizing only the title and description.

## Known issues

- **The analysis uses the cut transcript**: with `-a`, a long transcript loses its middle for the analysis only (the
  summary, key points and questions use the parts).
- **Long transcripts cost more requests**: one per part, plus the condensing when the notes do not fit. On a slow
  local model this takes minutes; `--timing` shows them.
- **No automatic budget outside LM Studio**: with Ollama, MTPLX, OpenAI or a `custom` on an address other than
  `fm serve`'s, a transcript longer than the model's context is sent whole. Use `--max-chars` there.
- Without `--lang`, the output is in English, not in the transcript's language.