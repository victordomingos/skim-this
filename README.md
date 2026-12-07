# Skim This

A command-line interface (CLI) utility, and a local web page, to help you skim
things with a large language model (LLM): summarize YouTube videos, webpages,
local text files or pasted text, with a model running on your own machine or on
a remote server.

It fetches the source's text (a video's metadata and transcript, a page's main
text, a file's contents), then asks the LLM for a summary and a list of key
points. It can also summarize each of a video's chapters, answer your own
questions and analyze sentiment, tone and rhythm. The output is in English by
default, but you can ask for any of the 92 supported languages.

This application is meant to work well with local models. It talks to any
server that offers an OpenAI-compatible API (LM Studio, Ollama, MTPLX, or
OpenAI itself), and on Apple Silicon Macs it can also run MLX models
in-process, with no server at all. On macOS 27 it can use Apple's own
on-device model through `fm serve` (see the
[full documentation](docs/docs_EN.md#apples-on-device-model-macos-27)).

![The web page with a finished report open: the summary tab, the stored reports on the left, and the report's tabs and title bar](docs/screenshots/web-ui-summary.png)

## Full Documentation:
 * [English](docs/docs_EN.md)

Please refer to the above link if you want to know about all the options
available in this application. For a quick intro, just to get a feeling of what
it can do, please keep reading below.

## Installation and dependencies:

To install and run this application, you need to have a working Python 3.11 to
3.14 installation (Python 3.15 is not supported yet, because one of the
dependencies doesn't support it). At this moment, we require:

  - yt-dlp>=2026.10.26
  - youtube-transcript-api>=1.2,<2
  - typer>=0.27,<0.28
  - rich>=14,<16
  - httpx>=0.28,<1

yt-dlp also needs a JavaScript runtime to deal with YouTube's challenges: any
one of deno, bun or node will do. And, unless you only want the metadata and
the transcript (`--no-llm`), you will need an LLM: either a server with an
OpenAI-compatible API, or the optional MLX support on an Apple Silicon Mac.

This application is not on PyPI yet. To install the current development
version, clone this repository and install it in a virtual environment:

```
python3 -m venv .venv
.venv/bin/pip install -e .
```

To run local MLX models in-process on Apple Silicon (no server needed) add the
`[mlx]` extra, and for the recommended web server (Starlette + uvicorn) the
`[web]` one:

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
[Finding a server](docs/docs_EN.md#finding-a-server) in the docs).

## How to use

The most simple form of usage is to type a simple command in the shell, passing
the address of a source as an argument: a YouTube video (most address formats
are accepted, and so is a bare 11-character video ID), any other http(s)
address (taken as a webpage), a local text file, or pasted text (`--text`).
The CLI works out which source you mean from what you give it; the flags
override it (see [Sources](docs/docs_EN.md#sources)).

By default, this utility looks for an LLM server running on your own machine
(LM Studio, MTPLX, Ollama and, on macOS 27, `fm serve`, in this order), uses
the model it has loaded, and shows the report as it is being written. It never
loads a model by itself (Ollama is the one exception). A request that matches
a stored report is shown again at once, with no server needed.

If the transcript is too long for the model, it is processed in parts (at the
video's chapters, when it has them) and then condensed, so nothing is left
out. Please note that, if you use zsh (the default shell on macOS), you should
put the address between single quotes, since characters like `?` and `&` have
a special meaning there.

There are many other features and command-line options, like the sections to
generate (`-s sc`), custom questions (`-q`), the chat (`-c`), Markdown and
JSON output, saving to a file, timing statistics (`-tm`) and debugging
information. Please check the docs for further information.

## Basic usage

Summarize a video, with the default settings:

```
skim 'https://youtu.be/dQw4w9WgXcQ'
```

Get the summary in European Portuguese, followed by the time each step took:

```
skim -l pt-pt -tm 'https://youtu.be/dQw4w9WgXcQ'
```

Get the summary followed by the video's chapters, each with its start, length
and a short summary:

```
skim -s sc 'https://youtu.be/dQw4w9WgXcQ'
```

Ask your own questions about the video (up to 10):

```
skim -q 'What are the main arguments?' 'https://youtu.be/dQw4w9WgXcQ'
```

Save a Markdown report to a file:

```
skim -f markdown -o notes.md 'https://youtu.be/dQw4w9WgXcQ'
```

Get the metadata and the transcript as JSON, without using an LLM:

```
skim --no-llm -f json 'https://youtu.be/dQw4w9WgXcQ'
```

## Web interface

Skim This also has a local web page. Run `skim-this-serve`: it starts a
server on `127.0.0.1` (this computer only) and opens the page in your browser.
The page has a tab per source, shows the report in tabs (summary, chapters,
analysis, chat) as it is written, and keeps every report in a searchable
history shared with the command line. Options: `--port` (default 8765),
`--server {starlette,stdlib}`, `--no-browser`. For details, see the
[Web interface](docs/docs_EN.md#web-interface) section in the full
documentation.

## For developers

The code lives in `src/skim_this`. It is a library with the CLI on top: the
public API is `skim_this.api` (`summarize(url)`, or `run()` with progress
events and cancelling), the command-line interface is in `cli.py`, the steps
for each video are in `pipeline.py`, and each LLM provider is in the `llm`
package. The full documentation shows
[how to use it as a library](docs/docs_EN.md#using-it-as-a-library) and
describes each file in the [Architecture](docs/docs_EN.md#architecture)
section.

To run the tests, install the development dependencies and run pytest. The
suite runs offline: YouTube and the LLM are mocked, and no test can reach a
local LLM server.

```
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

Planned work, like support for other kinds of input, is described in the
[roadmap](docs/roadmap.md).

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