# Skim This — web interface

The local web page: the same engine as the command line, in the browser. For
what the project is and does, see the [README](../README.md); for the commands
and their options, see the [command-line guide](cli.md).

## Starting the page

Run `skim-this-serve` (or `python -m skim_this.web`): it starts a server on
`127.0.0.1` (this computer only) and opens the page in your browser.

- With the `web` extra installed (`pip install -e ".[web]"`) the server is
  Starlette + uvicorn (recommended). Without the extra, the built-in
  `ThreadingHTTPServer` starts with a one-line warning on stderr;
  `--server starlette` without the extra exits with code 2.
- Options: `--port <n>` (default 8765), `--server {starlette,stdlib}`,
  `--no-browser` (skips opening the browser), `--log`, `--log-file <path>`.

## What the page does

Three columns: the stored reports on the left, the run form and the report.

The run form has a tab per source (Text, File — you can drop one in —,
Webpage, YouTube), plus the sections, the language, the size, the questions
and two checkboxes: ignore the stored report (ask the model again) and fetch
the source again. When no provider, base URL or model is chosen (all three
empty), the page finds a running server like `skim 'URL'` does (see
[Finding a server](cli.md#finding-a-server) in the command-line guide): the
provider list then shows `automatic`; the server used is shown as a notice;
no server gives the same message as an error.

Only one summary runs at a time: Summarize while one is running shows the
running one, and reloading the page during a run shows it again from the
start.

## The report

The result appears as it is written, in tabs: **Summary**, **Chapters**,
**Analysis**, **Chat**. The title bar offers Rerun, Discard (deletes the open
report from the history, after a confirmation) and Copy as Markdown; Stop
cancels the run.

### Chapters

The tab fills progressively, group by group, while the run continues: each
chapter with its start time, its title and a short summary. When the video
has no chapters of its own, the sections are detected from the transcript and
the tab carries a notice saying so. Each chapter also gets a thumbnail,
generated on demand from the cached video with `ffmpeg` — without `ffmpeg`,
or without the video in the cache, the chapter simply shows without one.

### Analysis

The five dimension cards (sentiment, tone, structure, clarity, pacing) and
the speaking-pace chart along the video (words per minute from the transcript,
no model), with dashed lines at the chapters; a bar opens the video at that
moment. Clicking an analysis card, or one of its feature chips, pre-fills a
follow-up question in the report's language.

### Chat

Answers questions about the report — about its content or the model's own
knowledge. The conversation is saved with the report (the command line's chat
REPL keeps its conversation in memory only). Clear chat deletes the
conversation while keeping the report on screen.

## Translation

In the report header, **View transcript** (with the transcript's language and
word count) and **View original description** open a popup. When the report's
language differs from the transcript's, the popup offers **Get translation**:

- the transcript is translated by YouTube's own translated track when one
  exists, and by the model otherwise, in numbered chunks (the popup shows the
  progress);
- the description is translated by the model, in one call.

With a translation in place, the popup gains an **Original | Translation |
Side by side** control. The translation is stored with the report, so it is
there next time you open it from the history.

## Stored reports

The left column lists every report this computer stored, newest first, from
the command line and the page alike (the same SQLite file and keys — a
request from the page and a request from the CLI with the same options are
the same entry). A search box filters by title, channel and model; two
dropdowns filter by source and by model; rows of the same source can be
grouped under one header; an edit mode renames or deletes them. Opening one
needs no LLM and no YouTube call.

## Settings

The Settings button opens a panel with the page's settings: provider, API
base URL, model (listed from the server), max tokens, think and theme —
stored in the one database in the data folder, the same file as the report
history. The CLI does not read these settings. The page remembers each provider's address and model, so switching
providers does not mean typing them again. The panel lists the LM Studio,
MTPLX and Ollama servers running on this computer with the models they have
loaded (on macOS 27 or later, `fm serve` is also listed when it has loaded
models), and a click uses one; choosing a server that is not the provider's
default keeps its address.

The panel also has a Storage block: the YouTube cache (the videos and
transcripts this computer fetched) and the report history, each with a count
and a Clear button; clearing asks for a confirmation first and is refused
while a summary runs.

The page never stores the API key (it comes from `LLM_API_KEY` when
`skim-this-serve` starts); the panel says when the chosen provider needs one
that is not set (a message appears next to the provider dropdown).

## Security

- Only requests with a `Host` of `127.0.0.1:<port>` or `localhost:<port>`
  are answered — a request from another site is rejected.
- Every request that changes something (anything but GET) must carry the
  page's token in the `X-Skim-Token` header.
- The response header `Content-Security-Policy: default-src 'self'` blocks
  external resources (the YouTube image hosts are allowed for the chapter
  thumbnails).

## Limitations

The web page shares the command line's limits (the analysis uses the cut
transcript, long transcripts cost more requests, no automatic budget outside
LM Studio — see [Known issues](cli.md#known-issues)), and runs one summary at
a time.