# Skim This

A command-line interface (CLI) utility, and a local web page, to help you skim
things with a large language model (LLM): summarize YouTube videos, webpages,
local text files or pasted text, with a model running on your own machine or on
a remote server.

It fetches the source's text (a video's metadata and transcript, a page's main
text, a file's contents), then asks the LLM for a summary and a list of key
points. It can also summarize each of a video's chapters, answer your own
questions, analyze sentiment, tone and pacing, translate the transcript and the
description, and chat about what it read. The output is in English by default,
but you can ask for any of the 92 supported languages.

![The web page with a finished report open: the summary tab, the stored reports on the left, and the report's tabs and title bar](docs/screenshots/web-ui-summary.png)

Some of what it does:

- **It runs on your machine.** The model can be local — LM Studio, Ollama,
  MTPLX, or MLX in-process on an Apple Silicon Mac, with no server at all —
  and the web page listens on `127.0.0.1` only and never stores the API key.
  What you skim stays with you.
- **No API costs** with a local model — and any server with an OpenAI-compatible
  API works when you want a remote one. On macOS 27 it can use Apple's own
  on-device model through `fm serve`.
- **Long videos are not truncated**: the transcript is processed in parts (at
  the video's chapters, when it has them) and condensed, so nothing is left out.
- **Instant replays (web page)**: the page keeps every report in a
  searchable history and caches the videos it fetched — a request you
  already made is shown at once, with no LLM and no YouTube. The command
  line is deliberately ephemeral: it stores nothing, every run is fresh.
- **Chapters you can jump to**: each chapter links to the video at its start;
  the web page draws a thumbnail for each one.
- **Translation**: the transcript and the description can be translated to the
  report's language — a YouTube track first, the model otherwise.
- **Scriptable**: pure JSON and Markdown output, and an importable Python API
  with progress events and cancelling.

![The chapters tab: each chapter with its start time and a short summary](docs/screenshots/web-ui-chapters.png)

## Installation

You need Python 3.11 to 3.14, and a JavaScript runtime (deno, bun or node) for
yt-dlp to deal with YouTube's challenges. This application is not on PyPI yet:
clone this repository and install it in a virtual environment, or with
[pipx](https://pypa.github.io/pipx) / [uv](https://docs.astral.sh/uv/)
(`pipx install .` or `uv tool install .`):

```
python3 -m venv .venv
.venv/bin/pip install -e .
```

The optional `[mlx]` extra runs MLX models in-process on Apple Silicon Macs
(no server); the `[web]` extra installs the recommended server for the web
page. The full dependency list and every option are in the
[command-line guide](docs/cli.md).

To run the application, type `skim` followed by the address of a source. The
longer `skim-this` command does exactly the same.

## First run on a Mac

If you have never used Python or a local LLM, this is the simplest way to
start.

1. Install [Homebrew](https://brew.sh) if you don't have it yet, then, in the
   Terminal:

   ```
   brew install uv deno
   ```

   `uv` installs Python apps (and brings a suitable Python by itself); `deno`
   is the JavaScript runtime yt-dlp needs.

2. Get this repository's folder (it is not on PyPI yet) and, inside it, run:

   ```
   uv tool install .
   ```

3. Install the [LM Studio](https://lmstudio.ai) app. Use its search to
   download a model of about 4 to 8 billion parameters (a Qwen or a Gemma, for
   example; LM Studio shows whether a model fits in your Mac's memory), load
   it, and start the local server (in the Developer tab, or with
   `lms server start` in the Terminal).

4. Summarize a video, with no other option:

   ```
   skim 'https://youtu.be/dQw4w9WgXcQ'
   ```

LM Studio is suggested first because everything is done with buttons, and it
tells you whether a model fits. [Ollama](https://ollama.com) and, on macOS 27,
Apple's own model through `fm serve` also work with no option (see
[Finding a server](docs/cli.md#finding-a-server) in the command-line guide).

## Basic usage

Summarize a video, with the default settings:

```
skim 'https://youtu.be/dQw4w9WgXcQ'
```

Get the summary followed by the video's chapters, each with its start, length
and a short summary:

```
skim -s sc 'https://youtu.be/dQw4w9WgXcQ'
```

Get the summary in European Portuguese, followed by the time each step took:

```
skim -l pt-pt -tm 'https://youtu.be/dQw4w9WgXcQ'
```

Save a Markdown report to a file:

```
skim -f markdown -o notes.md 'https://youtu.be/dQw4w9WgXcQ'
```

Please note that, if you use zsh (the default shell on macOS), you should put
the address between single quotes, since characters like `?` and `&` have a
special meaning there.

## The web page

`skim-this-serve` starts a server on `127.0.0.1` (this computer only) and
opens the page in your browser: a tab per source, the report in tabs (summary,
chapters, analysis, chat) as it is written, the transcript and the description
translatable to the report's language, and the stored reports in a searchable
history of its own. See the
[web interface guide](docs/web.md).

## Documentation

- [Command-line guide](docs/cli.md) — requirements, install, options, sources,
  providers, chat and output.
- [Web interface guide](docs/web.md) — the page, its tabs, translation,
  settings and security.
- [Developers and reference](docs/dev.md) — the Python API, the architecture,
  the tests and the project status.

## Getting help

To check the list of available options and their usage, you just need to use
one of the following commands:

```
skim -h
```

```
skim --help
```

## Did you find a bug or do you have a suggestion?

Please let me know, by opening a new issue or a pull request.