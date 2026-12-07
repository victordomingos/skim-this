# Skim This

A command-line interface (CLI) utility written in Python to help you summarize
YouTube videos using a large language model (LLM), running on your own machine
or on a remote server.

It fetches the video's metadata and transcript, then asks the LLM for a summary
and a list of key points. It can also summarize each of the video's chapters,
answer your own questions about the video and analyze its sentiment, tone and
rhythm. The output is in English by default,
but you can ask for any of the 92 supported languages.

This application is meant to work well with local models. It talks to any
server that offers an OpenAI-compatible API (LM Studio, Ollama, MTPLX, or
OpenAI itself), and on Apple Silicon Macs it can also run MLX models
in-process, with no server at all. On macOS 27 it can use Apple's own
on-device model through `fm serve` (see the
[full documentation](docs/docs_EN.md#apples-on-device-model-macos-27)).

```
  Video Title Here
  Channel Name  ·  Dur. 34m10  ·  12 chapters  ·  2026-10-30

  <streaming summary text in the requested language>

  <streaming key points>
```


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

To run local MLX models in-process on Apple Silicon (no server needed), add the
`[mlx]` extra:

```
.venv/bin/pip install -e ".[mlx]"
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
followed by the address of a video. The longer `skim-this` command does exactly
the same.


## First run on a Mac

If you have never used Python or a local LLM, this is the simplest way to start.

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
tells you whether a model fits. Two alternatives also work with no option:

- [Ollama](https://ollama.com): an app too, but models are downloaded in the
  Terminal (`ollama pull qwen3:8b`).
- On macOS 27, Apple's own model through `fm serve`: nothing to download, but
  Apple Intelligence must be on. Its context is small, so long videos are
  processed in parts and the result is weaker (see
  [Apple's on-device model](docs/docs_EN.md#apples-on-device-model-macos-27)).


## How to use

The most simple form of usage is to type a simple command in the shell, passing
the address of a YouTube video as an argument. Most address formats are
accepted (`youtube.com/watch?v=`, `youtu.be/`, `/shorts/`, `/live/`, and others),
and so is a bare 11-character video ID.

By default, this utility looks for an LLM server running on your own machine
(LM Studio, MTPLX, Ollama and, on macOS 27, `fm serve`, in this order), uses the
model it has loaded, and shows a summary and a list of key points, in English,
as they are being written. It never loads a model by itself (Ollama is the one
exception: see
[Finding a server](docs/docs_EN.md#finding-a-server)). If you already have a
report for that video, it is shown again at once, with no server needed. You
can pick a provider with `-p`, a model with `-m` (a partial name is enough,
like `-m qwen3.8`), and the output language with `-l` (an ISO code like
`pt-pt`, `es` or `zh-cn`).

If the transcript is too long for the model, it is processed in parts (at the
video's chapters, when it has them), and the summary is written from the notes
of every part, so nothing is left out. A notice tells you so, and the progress
shows on the screen. With LM Studio, the limit comes from the model's context;
with other providers, you can set it with `--max-chars`.

Please note that, if you use zsh (the default shell on macOS), you should put
the video address between single quotes, as in the examples below, since
characters like `?` and `&` have a special meaning there.

Models that can reason answer without reasoning by default, when the model allows
it (faster, and the reasoning cannot use up the reply). `--think` turns it on,
and `--max-tokens` changes the reply limit. When a reply is cut by that limit,
or starts repeating itself, a notice on stderr says so.

There are many other features and command-line options, like custom questions,
text analysis, Markdown and JSON output, saving to a file, timing statistics and
debugging information. Please check the docs for further information.


## Basic usage

Summarize a video, with the default settings:

```
skim 'https://youtu.be/dQw4w9WgXcQ'
```


Get the summary in European Portuguese, followed by the time each step took:

```
skim -l pt-pt -t 'https://youtu.be/dQw4w9WgXcQ'
```

```
skim --lang pt-pt --timing 'https://youtu.be/dQw4w9WgXcQ'
```


Use Ollama, with a specific model, and get just the key points:

```
skim -p ollama -m llama3 -s keypoints 'https://youtu.be/dQw4w9WgXcQ'
```


Get the summary followed by the video's chapters, each with its start, length
and a short summary. When the video has no chapters, the LLM finds its main
sections in the transcript and shows them as "Sections (detected)". Each
chapter links to the video at the point where it starts (in Markdown, in JSON,
and in terminals that support links). `-s` takes
the section names or their first letters: `s` summary, `k` key points, `c`
chapters, `q` questions, `a` analysis. A wrong value is explained (for example, a letter written twice:
`-s sksaq`):

```
skim -s sc 'https://youtu.be/dQw4w9WgXcQ'
```

```
skim --sections summary,chapters 'https://youtu.be/dQw4w9WgXcQ'
```


Let the model reason before answering (slower; the reply limit becomes 16384):

```
skim --think -s sc 'https://youtu.be/dQw4w9WgXcQ'
```


Ask your own questions about the video (up to 10):

```
skim -q 'What are the main arguments?' -q 'Who is the target audience?' 'https://youtu.be/dQw4w9WgXcQ'
```


Analyze the sentiment, tone and rhythm of the video (one extra LLM request; `-s a` does the same):

```
skim -a 'https://youtu.be/dQw4w9WgXcQ'
```

```
skim --analyze 'https://youtu.be/dQw4w9WgXcQ'
```


Save a Markdown report to a file:

```
skim -f markdown -o notes.md 'https://youtu.be/dQw4w9WgXcQ'
```


Get the metadata and the transcript as JSON, without using an LLM:

```
skim --no-llm -f json 'https://youtu.be/dQw4w9WgXcQ'
```


skim keeps the video info and the transcript in a local cache, so the same
video does not go back to YouTube: the info is kept for 7 days and the
transcript for good, in the system cache folder (`~/Library/Caches/skim-this`
on macOS, `~/.cache/skim-this` on Linux). A line on stderr says when something
came from it. To fetch everything again and update the cache:

```
skim --refresh 'https://youtu.be/dQw4w9WgXcQ'
```

skim also keeps every report it makes, in the system data folder
(`~/Library/Application Support/skim-this` on macOS, `~/.local/share/skim-this`
on Linux). Asking for the same video with the same options again shows the
stored report at once, without the LLM, and a line on stderr says which model
made it and when. `--refresh` makes a new report (and fetches the video again);
`--no-cache` leaves both the cache and the stored reports alone.

To see where they are and how big they are, or to empty the YouTube cache
(the stored reports stay):

```
skim --cache-info
```

```
skim --cache-clear
```


Run a local MLX model in-process, on Apple Silicon (a Hugging Face repository
or a local folder, like the MLX models downloaded by LM Studio):

```
skim -p mlx -m mlx-community/Qwen2.5-0.5B-Instruct-4bit 'https://youtu.be/dQw4w9WgXcQ'
```


List the models available on the server, and see which one would be chosen:

```
skim -lm
```

```
skim --list-models
```


## Web interface

Skim This also has a local web page. Run `skim-this-serve`: it starts a
server on `127.0.0.1` (this computer only) and opens the page in your browser.
It works as installed; for the recommended server (Starlette + uvicorn), add
the `web` extra:

```bash
.venv/bin/pip install -e ".[web]"
```

Options: `--port` (default 8765), `--server {starlette,stdlib}`,
`--no-browser`. For details, see the
[Web interface](docs/docs_EN.md#web-interface) section in the full
documentation. When no provider, base URL or model is chosen, the page finds a
running server the same way the command line does (see [Finding a server](#finding-a-server)).
The page's Settings button opens a side panel with the saved settings and a Storage
block that clears the YouTube cache or the report history (after a confirmation).


## For developers

The code lives in `src/skim_this`. It is a library with the CLI on top: the
public API is `skim_this.api` (`summarize(url)`, or `run()` with progress
events and cancelling), the command-line interface is in `cli.py`, the steps
for each video are in `pipeline.py`, and each LLM provider is in the `llm`
package. The full documentation shows
[how to use it as a library](docs/docs_EN.md#using-it-as-a-library) and
describes each file in the [Architecture](docs/docs_EN.md#architecture) section.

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
