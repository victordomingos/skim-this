"""CLI entry point: parses arguments, calls pipeline, renders output.

Typer app — no business logic. Maps errors to exit codes 0/1/2.
"""

from __future__ import annotations

import dataclasses
import json
import re
import sys
import threading
import time
from typing import Any, Callable, Sequence

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.text import Text
from typer.core import TyperGroup
from typer._click.core import Context

from skim_this import render
from skim_this.cli_sources import resolve_source, history_command, build_source
from skim_this.api import (
    DISCOVERY_PROVIDERS,
    InvalidUrlError,
    Llm,
    LlmError,
    LlmSettings,
    LlmUsage,
    NoServerFound,
    NoTranscriptError,
    Report,
    SectionsError,
    SECTION_CHOICES,
    TranscriptBlockedError,
    VideoNotFoundError,
    VideoUnavailableError,
    LANGUAGES,
    available_providers,
    candidate_models,
    discover,
    environment_info,
    format_environment,
    get_provider,
    server_max_chars,
    LazyLlm,
    make_llm,
    parse_sections,
    parse_video_id,
    provider_chosen,
    resolve_cache_dir,
    resolve_data_dir,
    resolve_language_name,
    resolve_settings,
    run,
    score_model,
    select_text_model,
    SIZES,
    STORE_FILE,
    ensure_migrated,
    ReportHistory,
    YoutubeCache,
    SummaryRequest,
    open_history,
    stored_report,
    remember,
    youtube_fetchers,
    start_llm,
    follow_up,
    resolved_model,
)

DEFAULT_PORT: int = 8765  # default web server port (must match web.__init__)

# ── Security helpers (keep in cli.py: uses Rich) ──────────────────────


def _safe(text: object) -> str:
    """Sanitize *text* and escape it for Rich markup.

    Use for every untrusted value (metadata, LLM output, user input,
    server data, exception messages) interpolated into a markup string.
    """
    return escape(render.sanitize(str(text)))


# ── Typer group class (panels ``--help`` + subcommand dispatch) ────────


class _SkimGroup(TyperGroup):
    """Override how Typer creates the Click ``--help`` option and dispatches
    subcommands, plus handles options-after-source."""

    def get_help_option(self, ctx: Context):
        opt = super().get_help_option(ctx)
        if opt is not None:
            opt.rich_help_panel = "Tools (no URL needed)"
        return opt

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        # ── Subcommand detection BEFORE calling parent ──────────────
        if args:
            first = args[0]
            cmd_name = first
            if ctx.token_normalize_func:
                cmd_name = ctx.token_normalize_func(cmd_name)
            cmd = self.get_command(ctx, cmd_name)
            if cmd is not None:
                ctx.params["url"] = ""
                ctx._protected_args = args
                return []

        rest = super().parse_args(ctx, args)

        if not rest:
            # No leftover args — but url might be a subcommand name.
            # Check ctx.params['url'] against registered subcommands.
            url_val = ctx.params.get("url")
            if isinstance(url_val, str) and url_val:
                cmd_name = url_val
                if ctx.token_normalize_func:
                    cmd_name = ctx.token_normalize_func(cmd_name)
                cmd = self.get_command(ctx, cmd_name)
                if cmd is not None:
                    # Undo url assignment, mark for subcommand dispatch.
                    ctx.params["url"] = ""
                    ctx._protected_args = [url_val]
                    return []
            return rest

        # First token is a registered subcommand → mark for dispatch (not main).
        first = rest[0]
        cmd_name = first
        if ctx.token_normalize_func:
            cmd_name = ctx.token_normalize_func(cmd_name)
        cmd = self.get_command(ctx, cmd_name)
        if cmd is not None:
            ctx.params["url"] = ""
            ctx._protected_args = rest  # ['history', '--limit', '1']
            return []

        # Option-like in rest → re-parse with interspersed (handles URL --size m).
        if rest[0].startswith("-"):
            saved = ctx.allow_interspersed_args
            original_url = ctx.params.get("url", "")
            try:
                ctx.allow_interspersed_args = True
                rest = super().parse_args(ctx, rest)
                # Re-parse clears url; restore it.
                if original_url and not ctx.params.get("url"):
                    ctx.params["url"] = original_url
                return rest
            finally:
                ctx.allow_interspersed_args = saved

        return rest

    def invoke(self, ctx: Context):
        # If _protected_args is option-like, re-parse (don't dispatch subcommand).
        if ctx._protected_args and ctx._protected_args[0].startswith("-"):
            saved_inter = ctx.allow_interspersed_args
            original_url = ctx.params.get("url", "")
            ctx.allow_interspersed_args = True
            super().parse_args(ctx, list(ctx._protected_args) + ctx.args)
            if original_url and not ctx.params.get("url"):
                ctx.params["url"] = original_url
            ctx._protected_args = []
            ctx.args = []
            ctx.allow_interspersed_args = saved_inter
            return super().invoke(ctx)

        # If _protected_args contains a subcommand name, dispatch it WITHOUT
        # running the callback (the callback handles the default/main command).
        if ctx._protected_args:
            args = [*ctx._protected_args, *ctx.args]
            ctx.args = []
            ctx._protected_args = []
            cmd_name, cmd = self.resolve_command(ctx, args)[:2]
            if cmd is not None:
                ctx.invoked_subcommand = cmd_name
                super().invoke(ctx)
                sub_ctx = cmd.make_context(cmd_name, args[1:], parent=ctx)
                with sub_ctx:
                    return sub_ctx.command.invoke(sub_ctx)

        return super().invoke(ctx)


# ── Legacy TyperCommand alias (for external references) ───────────────


TyperCommand = _SkimGroup


app = typer.Typer(
    name="skim",
    cls=_SkimGroup,
    invoke_without_command=True,
    help="YouTube video summarizer via a local (or remote) LLM.",
    add_completion=False,
)

console = Console()


# ── Background LLM build ─────────────────────────────────────────────


def _discover() -> "Found":
    """Discovery wrapper (seam for tests).

    Calls ``cli.discover`` and returns its result.  The
    tests replace ``cli.discover`` (in ``conftest.py`` and in
    individual tests) so that ``_discover`` returns what they
    need without network.
    """
    return discover()


def _start_llm(
    provider: str,
    model: str | None,
    api_base: str | None,
    api_key: str,
    timeout: int = 120,
    *,
    think: bool = False,
    max_tokens: int | None = None,
) -> LazyLlm:
    """Build the LLM in a background thread, looking up ``make_llm`` at call time.

    Builds an ``LlmSettings`` from its arguments and hands the work to
    :func:`skim_this.service.start_llm` (the wiring the CLI and the GUI
    share): it returns a ``LazyLlm`` whose build function calls
    ``make_llm`` by name in this module when the build runs, so the tests
    can patch ``skim_this.cli.make_llm`` without touching ``LazyLlm``.

    ``think`` and ``max_tokens`` are passed only when set, so a stand-in
    ``make_llm`` that takes only the settings keeps working.

    The placeholder config (shown while loading) includes the provider,
    model (or ``(resolving…))``), the base URL (or the provider's default,
    or ``""`` for a provider with no server), the API key and timeout.
    """
    settings = LlmSettings(
        provider=provider,
        model=model,
        api_base=api_base,
        api_key=api_key,
        max_tokens=max_tokens,
    )

    def _build(
        provider_: str,
        model_: str | None,
        api_base_: str | None,
        api_key_: str,
        *,
        timeout: int = 120,
        **extra: object,
    ) -> object:
        return make_llm(
            provider_, model_, api_base_, api_key_,
            timeout=timeout,
            **extra,
        )

    return start_llm(
        settings,
        timeout=timeout,
        think=think,
        make=_build,
    )


def _await_model(llm: object, *, to_stderr: bool = False) -> object:
    """Wait for a background LLM build to finish (no-op for real LLMs).

    Prints a short status line when the wait is actually needed, so the
    user sees something while the model loads (the header is already on
    screen).  Raises the stored error if the build failed.

    With *to_stderr*, the status line goes to stderr — used by the
    json/markdown paths so stdout stays pure data.
    """
    if not isinstance(llm, LazyLlm):
        return llm
    if not llm.ready:
        target = Console(file=sys.stderr) if to_stderr else console
        target.print("[dim]  Loading model …[/dim]")
    return llm.resolve()


def _render_terminal(report: Report, sections: tuple[str, ...]) -> str:
    """Build a rich terminal output string.

    Delegates to ``skim_this.render.layout`` and wraps each line's
    text in Rich markup.  Lines with a ``link`` are wrapped in
    ``[link={url}]…[/link]`` around the styled, escaped text.
    The ``plain`` argument was removed — use
    ``skim_this.render.to_text`` for plain output.
    """
    parts: list[str] = []
    for line in render.layout(report, sections):
        if line.style:
            inner = f"[{line.style}]{_safe(line.text)}[/{line.style}]"
        else:
            inner = _safe(line.text)
        if line.link:
            parts.append(f"[link={line.link}]{inner}[/link]")
        else:
            parts.append(inner)
    return "\n".join(parts)


def _show_finished_report(
    report: Report,
    *,
    fmt: str,
    sections: tuple[str, ...],
    include_transcript: bool,
    save: str | None,
) -> None:
    """Show and save a finished, non-streaming report the way the
    json/markdown path does at the end of a run: ``json`` on stdout,
    ``markdown`` rendered, ``terminal`` as the plain ``_render_terminal``
    layout (as for ``--no-llm``); ``-it`` adds the transcript to the
    rendered sections; ``-o`` saves the file as usual (plain text for
    ``terminal``).  Also used for a report shown from the history, which
    is a finished report that never went through streaming.
    """
    if include_transcript:
        active_sections = sections + ("transcript",)
    else:
        active_sections = sections

    if fmt == "json":
        output = render.to_json(report)
    elif fmt == "markdown":
        output = render.to_markdown(report, active_sections)
    else:
        output = _render_terminal(report, active_sections)

    # Console output
    if fmt == "json":
        sys.stdout.write(output + "\n")
    elif fmt == "markdown":
        console.print(Markdown(output))
    else:
        console.print(output, soft_wrap=True)

    # Save to file if requested
    if save:
        if fmt == "terminal":
            with open(save, "w", encoding="utf-8") as f:
                f.write(render.to_text(report, active_sections))
        else:
            with open(save, "w", encoding="utf-8") as f:
                f.write(output)


# ── Debug output helpers ──────────────────────────────────────────────

def _print_text_sizes(
    title: str, description: str, transcript: "Transcript | None",
) -> None:
    """Print character counts for title, description, and transcript."""
    console.print(">   title:     {} chars".format(len(title)), style="color(240)")
    console.print(">   desc:      {} chars".format(len(description)), style="color(240)")
    if transcript is not None:
        console.print(">   transcript: {} chars".format(len(transcript.text)), style="color(240)")
    else:
        console.print(">   transcript: None (fallback to title + desc)", style="color(240)")


def _print_debug_info(llm: object, content: object) -> None:
    """Print model configuration and source metadata for debugging."""
    config = getattr(llm, "_config", None)
    if config is None:
        return

    print()  # blank line before debug block
    console.print("> [DEBUG INFO]", style="color(240)")
    console.print(f">   model:   {_safe(config.model)}", style="color(240)")
    console.print(f">   provider: {_safe(config.provider)}", style="color(240)")
    console.print(f">   api_base:  {_safe(config.base_url)}", style="color(240)")
    console.print(
        f">   title:     {_safe(content.title)}", style="color(240)"
    )
    console.print(
        f">   channel:   {_safe(content.channel)}", style="color(240)"
    )
    console.print(f">   duration:  {render.format_duration(content.duration)}", style="color(240)")
    if getattr(content, "video_id", None):
        console.print(f">   video_id:  {_safe(content.video_id)}", style="color(240)")
    print()  # blank line after debug block


def _print_prompt(label: str, system: str, prompt: str, *, full: bool = False) -> None:
    """Print a prompt label and its full text for debugging."""
    print()  # blank line before debug prompt

    console.print(f"> [{label} PROMPT] system:", style="color(240)")
    if system:
        for line in system.splitlines():
            console.print(f">   {_safe(line)}", style="color(240)")

    console.print(
        f"> [{label} PROMPT] user ({len(prompt)} chars):", style="color(240)"
    )
    if full:
        preview = prompt
    elif len(prompt) > 600:
        preview = (
            prompt[:300]
            + " ... [truncated] ... "
            + prompt[-300:]
        )
    else:
        preview = prompt
    for line in preview.splitlines():
        console.print(f">   {_safe(line)}", style="color(240)")

    print()  # blank line after prompt block


# ── Streaming token handler ──────────────────────────────────────────

def _make_token_handler(quiet: bool = False) -> Callable[[str], None]:
    """Return an on_token callback that prints live tokens."""
    if quiet:
        return lambda _: None

    def _on_token(token: str) -> None:
        """Print each token as it arrives (live streaming)."""
        if token:
            sys.stdout.write(render.sanitize(token))
            sys.stdout.flush()

    return _on_token


def _print_part_progress(stage: str, detail: tuple[int, str] | None) -> None:
    """Print one stderr progress line per part / condense / chapter request.

    ``"part"``, ``"condense"``, ``"chapters"`` and ``"chapter"`` carry the
    detail ``(index, total)``: they print ``part i/n …``, ``notes i/m …``,
    ``chapters i/n …``, and ``missing chapter k/m …`` respectively.  Any
    other stage prints nothing.
    stderr, dim, no markup — the same way the notices are printed — so
    ``-f json`` keeps stdout pure.
    """
    if detail is None:
        return
    label = {"part": "part", "condense": "notes", "chapters": "chapters",
             "chapter": "missing chapter"}.get(stage)
    if label is None:
        return
    Console(file=sys.stderr).print(
        f"  {label} {detail[0]}/{detail[1]} …", style="dim", markup=False
    )


def _part_usages(usage_dict: dict[str, LlmUsage]) -> tuple[LlmUsage, ...]:
    """The ``part_N`` / ``condense_N`` usages, in the dict's order."""
    return tuple(
        usage
        for key, usage in usage_dict.items()
        if key.startswith("part_") or key.startswith("condense_")
    )


def _chapter_usages(usage_dict: dict[str, LlmUsage]) -> tuple[LlmUsage, ...]:
    """The ``chapters_N`` usages, in the dict's order."""
    return tuple(
        usage
        for key, usage in usage_dict.items()
        if key.startswith("chapters_")
    )


def _format_timing(
    elapsed_fetch: float,
    elapsed_summary: float,
    elapsed_keypoints: float,
    model_name: str | None,
    summary_usage: LlmUsage | None,
    keypoints_usage: LlmUsage | None,
    *,
    text_sizes: dict[str, int] | None = None,
    stages: tuple[str, ...] = ("summary", "keypoints"),
    elapsed_questions: float = 0.0,
    question_usages: tuple[LlmUsage, ...] | None = None,
    elapsed_analysis: float = 0.0,
    analysis_usage: LlmUsage | None = None,
    elapsed_parts: float = 0.0,
    part_usages: tuple[LlmUsage, ...] = (),
    elapsed_chapters: float = 0.0,
    chapter_usages: tuple[LlmUsage, ...] = (),
) -> str:
    """Format elapsed times + model / token / reasoning / TTFT stats.

    *stages* is the tuple of sections that actually ran, so the
    timing line only shows the stages that were executed:

    - ``("summary",)``  → ``fetch …s, summary …s (total …s)``
    - ``("keypoints",)``  → ``fetch …s, keypoints …s (total …s)``
    """
    total = elapsed_fetch + elapsed_parts + elapsed_summary + elapsed_keypoints + elapsed_chapters

    # Combine token counts across parts + summary + keypoints + questions.
    total_prompt = 0
    total_completion = 0
    total_reasoning = 0
    total_tokens = 0
    total_draft_accepted = 0
    total_draft = 0
    draft_model: str | None = None
    server_prefill: float = 0.0
    server_decode: float = 0.0
    server_total: float = 0.0
    client_ttft: float = 0.0

    for usage in (*part_usages, summary_usage, keypoints_usage, *chapter_usages):
        if usage is None:
            continue
        total_prompt += usage.prompt_tokens
        total_completion += usage.completion_tokens
        total_reasoning += usage.reasoning_tokens
        total_tokens += usage.total_tokens
        total_draft_accepted += usage.accepted_draft_tokens
        total_draft += usage.total_draft_tokens
        if draft_model is None and usage.draft_model:
            draft_model = usage.draft_model
        server_prefill += usage.prompt_token_time
        server_decode += usage.total_token_time
        server_total += usage.total_time
        if usage.ttft > client_ttft:
            client_ttft = usage.ttft

    if question_usages:
        for q_usage in question_usages:
            if q_usage is None:
                continue
            total_prompt += q_usage.prompt_tokens
            total_completion += q_usage.completion_tokens
            total_reasoning += q_usage.reasoning_tokens
            total_tokens += q_usage.total_tokens
            total_draft_accepted += q_usage.accepted_draft_tokens
            total_draft += q_usage.total_draft_tokens
            if draft_model is None and q_usage.draft_model:
                draft_model = q_usage.draft_model
            server_prefill += q_usage.prompt_token_time
            server_decode += q_usage.total_token_time
            server_total += q_usage.total_time
            if q_usage.ttft > client_ttft:
                client_ttft = q_usage.ttft

    # ── Analysis usage ─────────────────────────────────────────
    # Initialise request count before adding analysis.
    total_requests = 0
    if analysis_usage is not None:
        total_prompt += analysis_usage.prompt_tokens
        total_completion += analysis_usage.completion_tokens
        total_reasoning += analysis_usage.reasoning_tokens
        total_tokens += analysis_usage.total_tokens
        total_draft_accepted += analysis_usage.accepted_draft_tokens
        total_draft += analysis_usage.total_draft_tokens
        if draft_model is None and analysis_usage.draft_model:
            draft_model = analysis_usage.draft_model
        server_prefill += analysis_usage.prompt_token_time
        server_decode += analysis_usage.total_token_time
        server_total += analysis_usage.total_time
        if analysis_usage.ttft > client_ttft:
            client_ttft = analysis_usage.ttft
        total_requests += analysis_usage.request_count

    # Seconds from nanoseconds (server-reported).
    sp_s = server_prefill / 1e9
    sd_s = server_decode / 1e9

    # Build the stage entries for the timing line from what actually ran.
    # *stages* is the tuple of section names that executed, so we iterate
    # it instead of matching hardcoded combinations.
    stage_parts: list[str] = []
    if elapsed_parts or part_usages:
        stage_parts.append(f"parts {elapsed_parts:.2f}s")
    for stage in stages:
        if stage == "summary":
            stage_parts.append(f"summary {elapsed_summary:.2f}s")
        elif stage == "keypoints":
            stage_parts.append(f"keypoints {elapsed_keypoints:.2f}s")
        elif stage == "questions":
            stage_parts.append(f"questions {elapsed_questions:.2f}s")
        elif stage == "analysis":
            stage_parts.append(f"analysis {elapsed_analysis:.2f}s")
        elif stage == "chapters":
            stage_parts.append(f"chapters {elapsed_chapters:.2f}s")

    total = (
        elapsed_fetch + elapsed_parts + elapsed_summary + elapsed_keypoints
        + elapsed_questions + elapsed_analysis + elapsed_chapters
    )

    lines: list[str] = [
        f"  timings: fetch {elapsed_fetch:.2f}s, "
        f"{', '.join(stage_parts)} (total {total:.2f}s)"
    ]

    # Text sizes (title, description, transcript).
    if text_sizes:
        parts: list[str] = []
        if "title" in text_sizes:
            parts.append(f"title={text_sizes['title']}")
        if "description" in text_sizes:
            parts.append(f"desc={text_sizes['description']}")
        if "transcript" in text_sizes:
            parts.append(f"transcript={text_sizes['transcript']}")
        if parts:
            lines.append(f"  text sizes: {', '.join(parts)}")

    # Sum request counts across parts + summary + keypoints + questions.
    for usage in (*part_usages, summary_usage, keypoints_usage, *chapter_usages):
        if usage is not None:
            total_requests += usage.request_count

    if question_usages:
        for q_usage in question_usages:
            if q_usage is not None:
                total_requests += q_usage.request_count

    if model_name:
        lines.append(f"  model: {model_name}")
    if total_requests:
        lines.append(f"  requests: {total_requests}")
    if total_tokens:
        lines.append(
            f"  tokens: {total_tokens} total "
            f"({total_prompt} prompt + {total_completion} completion)"
        )
    if total_reasoning > 0:
        text_tokens = total_completion - total_reasoning
        lines.append(
            f"  reasoning: {total_reasoning}, text: {text_tokens}"
        )
    if server_prefill or server_decode:
        lines.append(
            f"  server:  prefill {sp_s:.3f}s, decode {sd_s:.3f}s"
        )
    if client_ttft > 0:
        lines.append(f"  TTFT: {client_ttft:.3f}s")
    if draft_model:
        lines.append(
            f"  draft: {draft_model.split('/')[-1]}, accepted: {total_draft_accepted}"
        )

    return "\n".join(lines)


# ── Terminal output (streaming) ──────────────────────────────────────

def _print_analysis(analysis: dict[str, object]) -> None:
    """Print the analysis result in terminal format."""
    if not analysis:
        return
    console.print("[bold]── Analysis ──────────────────────────[/bold]")
    for line in render.analysis_lines(analysis):
        console.print(line, soft_wrap=True, markup=False)





# ── CLI command ──────────────────────────────────────────────────────


def _version_callback(value: bool) -> None:
    """Eager ``--version``/``-v``: print the environment and exit.

    Runs while the options are parsed — before ``main`` and its
    validations — so ``-v`` wins over every other option, valid or not.
    Plain text to stdout, not through Rich: values like ``[bold]`` or
    ``[selected]`` must stay literal.
    """
    if not value:
        return
    sys.stdout.write(format_environment(environment_info()))
    raise typer.Exit(0)


# ── Chat REPL (task 13) ──────────────────────────────────────────


def _load_report_by_key(key: str, store: ReportHistory) -> Report | None:
    """Load a stored report directly by key (bypasses SummaryRequest lookup)."""
    try:
        return store.get(key)
    except Exception:
        return None


def _run_repl(
    report: object,
    llm: object | None,
    *,
    provider: str | None,
    model: str | None,
    api_base: str | None,
    api_key: str | None,
    think: bool,
    max_tokens: int | None,
    timeout: float,
    output_language: str,
) -> None:
    """Interactive REPL loop: one question per line via follow_up().

    Reads stdin line by line (blank lines skipped).  Each line is sent as a
    follow-up question.  Ctrl-C stops the current LLM call (``Cancelled``
    path); Ctrl-D / EOF exits silently (exit code 0).  --no-llm → no REPL.
    """
    # --no-llm: nothing to chat about.
    if llm is None:
        Console(file=sys.stderr).print(
            "[yellow]Chat mode requires an LLM (--no-llm is not supported).[/yellow]"
        )
        raise typer.Exit(1)

    # Build the LLM (or use the one passed).
    llm_for_repl = llm

    # If the passed llm is a LazyLlm that is not yet ready, trigger
    # the background build now (the REPL will wait for it).
    if hasattr(llm_for_repl, "ready") and not llm_for_repl.ready:  # type: ignore[attr-defined]
        Console(file=sys.stderr).print("[dim]  Loading model …[/dim]")
        try:
            llm_for_repl = llm_for_repl.await_ready()  # type: ignore[attr-defined]
        except Exception:
            # If background build failed, make_llm will try again.
            llm_for_repl = start_llm(  # type: ignore[name-defined]
                provider or DISCOVERY_PROVIDERS[0],
                model,
                api_base,
                api_key or "",
                timeout=timeout,
                **(
                    {"think": True} if think else {}
                ),
            )

    # Accumulate (question, answer) pairs for follow-up context.
    pairs: list[tuple[str, str]] = []

    Console(file=sys.stderr).print()
    Console(file=sys.stderr).print(
        "[dim]Chat mode: type questions line by line. Ctrl-C stops the current "
        "call; Ctrl-D / EOF exits.[/dim]"
    )
    Console(file=sys.stderr).print()

    while True:
        try:
            line = sys.stdin.readline()
        except EOFError:
            break
        if line == "":  # EOF
            break

        line = line.rstrip("\n\r")
        stripped = line.strip()
        if not stripped:  # skip blank lines
            continue

        try:
            answer, usage = follow_up(
                report,  # type: ignore[arg-type]
                stripped,
                previous=pairs,
                llm=llm_for_repl,
                provider=provider,
                model=model,
                api_base=api_base,
                api_key=api_key,
                think=think,
                max_tokens=max_tokens,
                timeout=timeout,
                output_language=output_language,
            )
            pairs.append((stripped, answer))
            console.print(answer, soft_wrap=True)
            print()  # blank line after answer

        except Exception as exc:
            # Ctrl-C → Cancelled; other errors → print and continue.
            if "Cancelled" in str(type(exc).__name__) or \
               "cancel" in str(exc).lower():
                Console(file=sys.stderr).print("stopped.")
                print()  # blank line so next prompt is clean
            else:
                Console(file=sys.stderr).print(
                    f"[red]Chat error: {_safe(str(exc))}[/red]"
                )
                print()  # blank line so next prompt is clean
            continue  # stay in the loop


def _run_free_repl(
    *,
    provider: str | None,
    model: str | None,
    api_base: str | None,
    api_key: str | None,
    think: bool,
    max_tokens: int | None,
    timeout: float,
    output_language: str,
) -> None:
    """Free-form REPL (no report): plain chat with an LLM.

    Reads stdin line by line, sends each line as a prompt.  The
    conversation history is kept in a system/user message list and
    passed to ``complete_chat_with_usage`` (when available) or
    ``complete`` (fall-back two-string format).  Ctrl-D / EOF
    exits; Ctrl-C stops the current call and continues.
    """
    import threading

    try:
        from skim_this.config import DEFAULT_API_KEY, DEFAULT_PROVIDER
        llm = make_llm(
            provider if provider is not None else DEFAULT_PROVIDER,
            model,
            api_base,
            api_key if api_key is not None else DEFAULT_API_KEY,
            timeout=timeout,
            **({"think": True} if think else {}),
            **({"max_tokens": max_tokens} if max_tokens is not None else {}),
        )
    except Exception as exc:
        Console(file=sys.stderr).print(
            f"[red]Could not connect to the model: {_safe(str(exc))}[/red]"
        )
        raise typer.Exit(1)

    # Accumulate (question, answer) pairs for multi-turn context.
    pairs: list[tuple[str, str]] = []

    # Simple system prompt for open conversation.
    system_prompt = (
        "You are a helpful assistant. "
        "Answer questions and carry on a conversation naturally."
    )

    Console(file=sys.stderr).print()
    Console(file=sys.stderr).print(
        "[dim]Free-form chat mode: type messages line by line. "
        "Ctrl-C stops the current call; Ctrl-D / EOF exits.[/dim]"
    )
    Console(file=sys.stderr).print()

    while True:
        try:
            line = sys.stdin.readline()
        except EOFError:
            break
        if line == "":  # EOF
            break

        line = line.rstrip("\n\r")
        stripped = line.strip()
        if not stripped:  # skip blank lines
            continue

        try:
            answer = _free_chat_turn(
                llm,
                stripped,
                pairs,
                system_prompt,
                output_language,
            )
            pairs.append((stripped, answer))
            console.print(answer, soft_wrap=True)
            print()  # blank line after answer

        except Exception as exc:
            if "cancel" in str(exc).lower():
                Console(file=sys.stderr).print("stopped.")
                print()
            else:
                Console(file=sys.stderr).print(
                    f"[red]Chat error: {_safe(str(exc))}[/red]"
                )
                print()
            continue


def _free_chat_turn(
    llm: Llm,
    question: str,
    previous: Sequence[tuple[str, str]],
    system_prompt: str,
    output_language: str,
) -> str:
    """One free-form chat turn.

    Builds a message list from system + previous Q/A + new question,
    and calls ``complete_chat_with_usage`` (when available) or
    ``complete`` (two-string fallback).
    """
    # Try the chat (message-list) API.
    complete_fn = getattr(llm, "complete_chat_with_usage", None)
    if callable(complete_fn):
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for q, a in previous:
            messages.append({"role": "user", "content": q})
            messages.append({"role": "assistant", "content": a})
        messages.append({"role": "user", "content": question})
        # Fit conversation to context (drop oldest pairs if needed).
        from skim_this.llm.budget import fit_conversation
        max_tok = getattr(llm, "config", None)
        if max_tok is not None and hasattr(max_tok, "max_tokens"):
            messages = fit_conversation(messages, max_tok.max_tokens)  # type: ignore[arg-type]
        text, _ = complete_fn(messages)  # type: ignore[arg-type]
        return text

    # Fallback: two-string format.
    # Build a flat user prompt with conversation history.
    parts: list[str] = []
    for q, a in previous:
        parts.append(f"User: {q}\nAssistant: {a}")
    parts.append(f"User: {question}")
    user_prompt = "\n\n".join(parts)
    complete_fn = getattr(llm, "complete_with_usage", None)
    call = (
        complete_fn
        if callable(complete_fn)
        else lambda s, p, **kw: (llm.complete(s, p, **kw), LlmUsage())  # type: ignore[assignment]
    )
    text, _ = call(system_prompt, user_prompt)
    return text


# ── Non-YouTube dispatch (task 12) ────────────────────────────────


def _dispatch_non_youtube(
    source_kind: str,
    source_value: str | Path,
    *,
    sections: tuple[str, ...],
    size: str,
    question: list[str] | None,
    analysis: bool,
    lang: str | None,
    lang_full: str | None,
    fmt: str,
    save: str | None,
    no_llm: bool,
    no_cache: bool,
    provider: str | None,
    model: str | None,
    api_base: str | None,
    api_key: str | None,
    think: bool,
    max_tokens: int | None,
    max_chars: int | None,
    timeout: int,
    include_transcript: bool,
    timing: bool,
    output_language: str,
    console: "Console",
    _safe: "Callable[[object], str]",
    _render_terminal: "Callable[[Report, tuple[str, ...]], str]",
    _format_timing: "Callable[..., str]",
    _print_analysis: "Callable[[dict[str, object]]]",
    _print_text_sizes: "Callable[[dict[str, int]], None]",
    _part_usages: "Callable[[dict[str, LlmUsage]], tuple[LlmUsage, ...]]",
    _chapter_usages: "Callable[[dict[str, LlmUsage]], tuple[LlmUsage, ...]]",
) -> None:
    """Dispatch a non-YouTube source to the appropriate facade."""
    # Build options for the facade
    options: dict[str, object] = {}
    if lang:
        options["lang"] = lang
    options["output_language"] = output_language
    if raw_questions := tuple(question) if question else ():
        options["questions"] = raw_questions
    if analysis:
        options["analysis_dimensions"] = ()
    if size:
        options["size"] = size

    # ── Route to the appropriate facade ────────────────────────
    if source_kind == "webpage":
        report = summarize_webpage(str(source_value), **options)
    elif source_kind == "file":
        report = summarize_file(str(source_value), **options)
    elif source_kind == "text":
        # Determine title/description from the text content.
        text_val = str(source_value)
        report = summarize_text(text_val, **options)
    else:
        console.print(
            f"[red]Unknown source kind: {source_kind!r}[/red]"
        )
        raise typer.Exit(1)

    # ── Show the report ────────────────────────────────────────
    _show_finished_report(
        report,
        fmt=fmt,
        sections=sections,
        include_transcript=include_transcript,
        save=save,
    )


@app.callback()
def main(
    # ── Context (subcommand dispatch) ────────────────────────────
    ctx: Context,

    # ── Positional (auto-detected source) ──────────────────────
    url: str = typer.Argument(
        "",
        help="YouTube video URL (auto-detected: YouTube → summary, other "
             "http → webpage, local file → file).",
    ),

    # ── Source flags (override positional) ───────────────────────
    video: str = typer.Option(
        None, "--video", "-vd",
        rich_help_panel="Source (override)",
        help="Explicit YouTube video URL (overrides positional).",
    ),
    webpage: str = typer.Option(
        None, "--webpage", "-wp",
        rich_help_panel="Source (override)",
        help="Explicit webpage/article URL (overrides positional).",
    ),
    input_file: str = typer.Option(
        None, "--input-file", "-if",
        rich_help_panel="Source (override)",
        help="Local text file (overrides positional).",
    ),
    text: str = typer.Option(
        None, "--text", "-t",
        rich_help_panel="Source (override)",
        help="Pasted text content (overrides positional); "
             "pass '-' to read from stdin.",
    ),

    # ── What to generate ───────────────────────────────────────────
    sections: str = typer.Option(
        "summary,keypoints", "--sections", "-s",
        rich_help_panel="What to generate",
        help="Comma-separated sections to generate (summary|keypoints|chapters|questions|analysis, or their letters s, k, c, q, a — e.g. -s sc).",
    ),
    size: str = typer.Option(
        "l", "--size",
        rich_help_panel="What to generate",
        help="Summary verbosity: xs, s, m, l, xl (default: l).",
    ),
    question: list[str] = typer.Option(
        None, "--question", "-q",
        rich_help_panel="What to generate",
        help="Ask a question about the video (repeatable); "
             "answered in the output language.",
    ),
    analyze: bool = typer.Option(
        False, "--analyze", "-a",
        rich_help_panel="What to generate",
        help="Analyze the sentiment, tone and rhythm (one extra LLM request).",
    ),
    lang: str = typer.Option(
        None, "--lang", "-l",
        rich_help_panel="What to generate",
        help="Preferred transcript language (fallback: en → any).",
    ),
    no_llm: bool = typer.Option(
        False, "--no-llm", "-nl",
        rich_help_panel="What to generate",
        help="Metadata + transcript only, no LLM calls.",
    ),

    # ── Output ─────────────────────────────────────────────────────
    fmt: str = typer.Option(
        "terminal", "--format", "-f",
        rich_help_panel="Output",
        help="Output format (terminal|markdown|json).",
    ),
    save: str = typer.Option(
        None, "--save", "-o",
        rich_help_panel="Output",
        help="Also write output to a file.",
    ),
    include_transcript: bool = typer.Option(
        False, "--include-transcript", "-it",
        rich_help_panel="Output",
        help="Include transcript text in output.",
    ),
    timing: bool = typer.Option(
        False, "--timing", "-tm",
        rich_help_panel="Output",
        help="Show elapsed times + model / token / reasoning stats.",
    ),

    # ── Model and server ───────────────────────────────────────────
    provider: str = typer.Option(
        None, "--provider", "-p",
        rich_help_panel="Model and server",
        help=f"LLM backend preset ({'|'.join(available_providers())}).",
    ),
    model: str = typer.Option(
        None, "--model", "-m",
        rich_help_panel="Model and server",
        help="Model name (partial matching supported: 'qwen', '27B', 'splash').",
    ),
    api_base: str = typer.Option(
        None, "--api-base", "-b",
        rich_help_panel="Model and server",
        help="Base URL override (e.g. http://host:port/v1).",
    ),
    api_key: str = typer.Option(
        None, "--api-key", "-k",
        rich_help_panel="Model and server",
        help="API key (default: no-key).",
    ),
    think: bool = typer.Option(
        False, "--think",
        rich_help_panel="Model and server",
        help="Let the model reason before answering (slower; the reply "
             "limit becomes 16384).",
    ),
    max_tokens: int | None = typer.Option(
        None, "--max-tokens", "-mt",
        rich_help_panel="Model and server",
        help="Max reply tokens (4096 by default, or 16384 with --think; "
             "else the LLM_MAX_TOKENS variable).",
    ),
    max_chars: int | None = typer.Option(
        None, "--max-chars", "-mc",
        rich_help_panel="Model and server",
        help="Max transcript characters sent to the LLM (0 = no limit; "
             "default: from the model context when the server reports it).",
    ),
    timeout: int = typer.Option(
        120, "--timeout",
        rich_help_panel="Model and server",
        help="HTTP request timeout in seconds (streaming + non-streaming).",
    ),

    # ── Cache and history ──────────────────────────────────────────
    no_cache: bool = typer.Option(
        False, "--no-cache", "-nc",
        rich_help_panel="Cache and history",
        help="Do not read or write the YouTube cache.",
    ),
    refresh: bool = typer.Option(
        False, "--refresh", "-r",
        rich_help_panel="Cache and history",
        help="Fetch from YouTube again and update the cache.",
    ),
    cache_info: bool = typer.Option(
        False, "--cache-info", "-ci",
        rich_help_panel="Cache and history",
        help="Show where the YouTube cache and the report history are, "
             "and how big (no URL needed).",
    ),
    cache_clear: bool = typer.Option(
        False, "--cache-clear", "-cc",
        rich_help_panel="Cache and history",
        help="Delete the YouTube cache (the report history stays; "
             "no URL needed).",
    ),

    # ── Tools (no URL needed) ──────────────────────────────────────
    list_models: bool = typer.Option(
        False, "--list-models", "-lm",
        rich_help_panel="Tools (no URL needed)",
        help="List models on the server, sorted by family and size.",
    ),
    match_model: str = typer.Option(
        None, "--match-model", "-mm",
        rich_help_panel="Tools (no URL needed)",
        help="Test partial model matching. Shows all matching models and "
             "the winner (uses --provider/--api-base to query the server).",
    ),
    list_languages: bool = typer.Option(
        False, "--list-languages", "-ll",
        rich_help_panel="Tools (no URL needed)",
        help="List supported languages (ISO 639 codes → names).",
    ),
    cancel_job: bool = typer.Option(
        False, "--cancel",
        rich_help_panel="Tools (no URL needed)",
        help="Cancel a currently running job on the web server "
             "(connects to http://127.0.0.1:8765 by default).",
    ),
    version: bool = typer.Option(
        False, "--version", "-v",
        callback=_version_callback,
        is_eager=True,
        rich_help_panel="Tools (no URL needed)",
        help="Print the version and the running environment, then exit.",
    ),

    # ── Chat REPL (task 13) ───────────────────────────────────
    from_history: str = typer.Option(
        None, "--from-history",
        rich_help_panel="Chat REPL",
        help="Load a stored report by key and enter the REPL immediately. "
             "Key is as printed by 'skim history'.",
    ),
    chat: bool = typer.Option(
        False, "--chat", "-c",
        rich_help_panel="Chat REPL",
        help="Enter interactive multi-turn chat mode (REPL). "
             "After a successful run, or immediately with --from-history. "
             "Type questions line by line; Ctrl-C stops the current call, "
             "Ctrl-D / EOF exits.",
    ),

    # ── Debugging ──────────────────────────────────────────────────
    debug: bool = typer.Option(
        False, "--debug",
        rich_help_panel="Debugging",
        help="Show full prompts, model info, and operation details.",
    ),
    debug_full: bool = typer.Option(
        False, "--debug-full",
        rich_help_panel="Debugging",
        help="Like --debug but print complete prompts (not truncated).",
    ),
) -> None:
    """Summarize a YouTube video using a local or remote LLM."""
    # The one database (storage.STORE_FILE) is ready before anything else:
    # the legacy youtube.sqlite / history.sqlite / web-settings.json are
    # moved into it once (idempotent, silent — a storage problem never
    # breaks a run).
    ensure_migrated(resolve_data_dir(), resolve_cache_dir())
    # When a subcommand is dispatched, skip the callback body.
    if ctx.invoked_subcommand is not None:
        return
    # --no-cache and --refresh cannot be used together.
    if no_cache and refresh:
        console.print(
            "[red]--no-cache and --refresh cannot be used together.[/red]"
        )
        raise typer.Exit(2)

    # ── --cache-info / --cache-clear (no URL needed) ───────────────
    if cache_info or cache_clear:
        # One database holds both stores; "empty" means no rows.
        _store_path = resolve_data_dir() / STORE_FILE

        def _size(path: Path) -> str:
            try:
                n = path.stat().st_size
            except OSError:
                return "0 B"
            if n < 1024:
                return f"{n} B"
            if n < 1024 * 1024:
                return f"{n / 1024:.1f} KB"
            return f"{n / 1024 / 1024:.1f} MB"

        if cache_clear:
            videos, transcripts = YoutubeCache(_store_path).counts()
            if videos or transcripts:
                YoutubeCache(_store_path).clear()
                sys.stdout.write(f"Cleared the YouTube cache: {_store_path}\n")
            else:
                sys.stdout.write(f"The YouTube cache is already empty: {_store_path}\n")

        if cache_info:
            videos, transcripts = YoutubeCache(_store_path).counts()
            if videos or transcripts:
                v_label = "video" if videos == 1 else "videos"
                t_label = "transcript" if transcripts == 1 else "transcripts"
                sys.stdout.write(
                    f"YouTube cache: {_store_path} — {videos} {v_label}, "
                    f"{transcripts} {t_label}, {_size(_store_path)}\n"
                )
            else:
                sys.stdout.write(f"YouTube cache: {_store_path} — empty\n")
            report_count = ReportHistory(_store_path).count()
            if report_count:
                r_label = "report" if report_count == 1 else "reports"
                sys.stdout.write(
                    f"History: {_store_path} — {report_count} {r_label}, "
                    f"{_size(_store_path)}\n"
                )
            else:
                sys.stdout.write(f"History: {_store_path} — empty\n")

        raise typer.Exit(0)

    # ── Cancel a running job on the web server ───────────────
    if cancel_job:
        import httpx
        try:
            base = f"http://127.0.0.1:{DEFAULT_PORT}"
            with httpx.Client(timeout=5) as client:
                info = client.get(f"{base}/api/info").json()
                job = info.get("job")
                if job is None:
                    console.print(
                        "No job currently running on the web server.",
                        markup=False,
                    )
                    raise typer.Exit(0)
                job_id = job["id"]
                console.print(
                    f"Canceling job {job_id} (finished={job['finished']})",
                    markup=False,
                )
                r = client.post(f"{base}/api/cancel/{job_id}").json()
                console.print(f"  → status: {r.get('error', 'ok')}", markup=False)
        except httpx.ConnectError:
            # Server not running at all → nothing to cancel
            console.print(
                f"[red]Web server not running on port {DEFAULT_PORT}. "
                "Start it with 'skim-this <url>' to enable the GUI.[/red]",
            )
            raise typer.Exit(1)
        except (httpx.ReadTimeout, httpx.ConnectTimeout):
            # Server is alive (listening) but stuck/hung — kill it directly.
            import subprocess
            try:
                result = subprocess.run(
                    ("lsof", "-t", "-i", f":{DEFAULT_PORT}"),
                    capture_output=True, text=True,
                )
                if result.returncode == 0:
                    pids = result.stdout.strip().splitlines()
                    for pid in pids:
                        console.print(f"  Killing stuck server (PID {pid})", markup=False)
                        subprocess.run(("kill", "-9", pid.strip()))
                    console.print(
                        "[green]Stuck server process killed. "
                        "Start fresh with 'skim-this <url>'.[/green]",
                        markup=False,
                    )
                else:
                    console.print(
                        f"[red]Port {DEFAULT_PORT} not in use — no server to cancel.[/red]",
                        markup=False,
                    )
            except (subprocess.SubprocessError, FileNotFoundError) as exc:
                console.print(
                    f"[red]Could not kill the server: {exc}. "
                    "Try 'lsof -i :8765' to find the PID and 'kill -9 <PID>'.[/red]",
                )
                raise typer.Exit(1)

    # Validate --max-chars before any LLM or YouTube work.
    if max_chars is not None and max_chars < 0:
        console.print(
            "[red]--max-chars must be 0 or a positive number[/red]"
        )
        raise typer.Exit(2)
    # Validate --max-tokens before any LLM or YouTube work.
    if max_tokens is not None and max_tokens < 1:
        console.print(
            "[red]--max-tokens must be a positive number[/red]"
        )
        raise typer.Exit(2)

    # ── Resolve provider and validate by capabilities ──────────────
    try:
        _settings = resolve_settings(
            provider=provider, model=model,
            api_base=api_base, api_key=api_key,
            max_tokens=max_tokens,
        )
    except ValueError as _exc:
        console.print(f"[red]{_safe(_exc)}[/red]")
        raise typer.Exit(2)
    _prov = _settings.provider
    try:
        _caps_provider = get_provider(_prov)
    except LlmError as _exc:
        console.print(f"[red]{_safe(_exc)}[/red]")
        raise typer.Exit(2)

    _caps = _caps_provider.capabilities
    _name = _caps_provider.name
    _why = (
        "in-process, no server"
        if not _caps.has_server
        else "the server cannot list models"
    )

    if list_models and not _caps.can_list_models:
        console.print(
            f"[red]--provider={_name} does not support --list-models ({_why})[/red]"
        )
        raise typer.Exit(2)
    if match_model is not None and not _caps.can_list_models:
        console.print(
            f"[red]--provider={_name} does not support --match-model ({_why})[/red]"
        )
        raise typer.Exit(2)
    if api_base is not None and not _caps.has_server:
        console.print(
            f"[red]--provider={_name} does not support --api-base ({_why})[/red]"
        )
        raise typer.Exit(2)
    if api_key is not None and not _caps.has_server:
        console.print(
            f"[red]--provider={_name} does not support --api-key ({_why})[/red]"
        )
        raise typer.Exit(2)
    if (model is None
            and _settings.model is None
            and not list_models
            and not match_model
            and not list_languages
            and not _caps.can_list_models):
        console.print(
            f"[red]--provider={_name} requires --model (or LLM_MODEL env var)[/red]"
        )
        raise typer.Exit(2)

    # ── Validate --question ──────────────────────────────────────
    # Strip, reject empty/whitespace-only, cap at 10.
    raw_questions: list[str] | None = None
    if question is not None:
        validated: list[str] = []
        for q in question:
            stripped = q.strip()
            if not stripped:
                console.print(
                    "[red]Empty or whitespace-only questions are not allowed[/red]"
                )
                raise typer.Exit(2)
            validated.append(stripped)
        if len(validated) > 10:
            console.print(
                f"[red]Too many questions: {len(validated)} (maximum 10)[/red]"
            )
            raise typer.Exit(2)
        raw_questions = validated
    # ── Standalone --list-models / --match-model (no URL needed) ────
    if match_model:
        _listing_provider = get_provider(
            _name,
            base_url=_settings.api_base
            or _caps_provider.base_url,
            api_key=_settings.api_key,
        )

        names = _listing_provider.list_models()

        if not names:
            console.print(
                f"[red]Could not list models from {_safe(_listing_provider.base_url)}[/red]\n"
                f"  Is {(_name.title() if _name else 'lmstudio')} running?\n"
                f"  Check --provider and --api-base.",
            )
            raise typer.Exit(1)

        # Use candidate_models for filtering, matching, and ordering.
        candidates = candidate_models(match_model.strip(), names)

        if not candidates:
            console.print(
                f"[yellow]No models match '{_safe(match_model)}'[/yellow]\n"
                f"  Available models:\n"
            )
            for m in names:
                console.print(f"    {render.sanitize(m)}", markup=False)
            raise typer.Exit(0)

        # Build score tuples for display using score_model.
        def _owner(name: str) -> str:
            """Extract the namespace/owner from a model ID (before '/')."""
            return name.split("/")[0] if "/" in name else ""

        scored_matches = [(n, score_model(n)) for n in candidates]

        console.print(
            f"  Partial match for '[bold]{_safe(match_model)}[/bold]': "
            f"{len(candidates)} model(s) match."
        )
        console.print()

        for name, (moe, spec, mtp_val, quant, size) in scored_matches:
            labels: list[str] = []
            if moe >= 100:
                labels.append("moe")
            if spec >= 90:
                labels.append("splash")
            elif spec >= 85:
                labels.append("dflash")
            if mtp_val >= 80:
                labels.append("mtp")
            if quant >= 70:
                labels.append("8-bit")
            elif quant >= 60:
                labels.append("6-bit")
            elif quant >= 50:
                labels.append("5-bit")
            elif quant == 40:
                labels.append("default→4-bit")

            label_str = (
                f"  [{';'.join(labels)}]" if labels else ""
            )
            idx = candidates.index(name)
            is_winner = f"  ← winner" if idx == 0 else ""
            owner = _owner(name)
            owner_str = f"[{owner}]" if owner else "[—]"
            console.print(
                render.sanitize(f"    {name:50s}  {owner_str:<13s} {label_str}{is_winner}"),
                markup=False,  # labels like "[moe;8-bit]" are literal text
            )

        console.print()
        console.print(
            f"  [bold]Selected:[/bold]  {_safe(candidates[0])}"
        )
        # For providers that support probing, add the probe note.
        if _caps.can_probe:
            console.print(
                f"  (the run probes in this order and uses the first model"
                " the server accepts)",
                style="dim",
                markup=False,
            )
        raise typer.Exit(0)

    if list_models or list_languages:
        # ── ONLY --list-languages: no server needed, static data ───────
        if list_languages and not list_models:
            console.print(
                f"  Built-in language support: "
                f"{len(LANGUAGES)} ISO codes mapped.  "
                f"Use --lang <code> to pick one.  "
                f"Any unmapped language falls through to the raw code "
                f"(the LLM may still understand it).",
                markup=False,
            )
            console.print("  Supported codes (ISO 639 → language)")

            # Compact multi-column layout, adapted to terminal width.
            print()  # blank before header
            _print_languages_list(console, LANGUAGES)
            print()  # blank after language list

            raise typer.Exit(0)

        # ── Combined --list-languages + --list-models: still needs server ──
        _listing_provider = get_provider(
            _name,
            base_url=_settings.api_base
            or _caps_provider.base_url,
            api_key=_settings.api_key,
        )

        names = _listing_provider.list_models()

        # Ask the server for extra metadata (loaded model, MTP, auth).
        _server_info: dict | None = None
        try:
            _server_info = _listing_provider.server_info()
        except Exception:
            pass
        if _server_info:
            _loaded = _server_info.get("loaded")
            # server_info reports the single loaded model even if /v1/models
            # returned nothing (e.g. server not fully warmed up yet).
            if not names and _loaded:
                names = [_loaded]

        if not names:
            console.print(
                f"[red]Could not list models from {_safe(_listing_provider.base_url)}[/red]\n"
                f"  Is {(_name.title() if _name else 'lmstudio')} running?\n"
                f"  Check --provider and --api-base.",
            )
            raise typer.Exit(1)

        # ── Sort models: group by family, then by size (largest first) ─
        import re

        # Extract family name: first word/segment before the first digit or '-'.
        # E.g. "qwen3.6-35b-a3b-splash" → "qwen", "eurollm-22b-..." → "eurollm",
        # "unsloth/gemma-4-26b-a4b-it-qat" → "gemma" (strip namespace).
        def _family(name: str) -> str:
            # Strip any "org/" prefix
            n = name.lower()
            if "/" in n:
                n = n.split("/", 1)[1]
            # Find the part before the first digit (size hint) or first '-' after a name
            m = re.match(r"([a-z0-9]+(?:-[a-z]+)*)\d", n)
            if m:
                return m.group(1)
            # Fall back to first segment
            return n.split("-")[0].split("/")[0].split("_")[0]

        # Extract size in B (float).  E.g. "35b" → 35.0, "22b" → 22.0.
        def _model_size_b(name: str) -> float:
            m = re.search(r"(\d+(?:\.\d+)?)b", name.lower())
            if m:
                return float(m.group(1))
            return 0.0

        # Classify model type (for showing what auto-detect would pick).
        _REASONING_SUFFIXES = (
            "splash", "dflash", "draft", "reason", "think", "rlhf", "dpo"
        )
        def _is_reasoning(name: str) -> bool:
            return any(s in name.lower() for s in _REASONING_SUFFIXES)

        def _is_embedding(name: str) -> bool:
            nl = name.lower()
            return "embed" in nl or "text-embedding" in nl

        # Group by family, then sort within each group by size descending.
        from collections import defaultdict
        families: dict[str, list[str]] = defaultdict(list)
        for name in names:
            # Skip embedding-only models from the display
            if _is_embedding(name):
                continue
            families[_family(name)].append(name)

        sorted_models: list[str] = []
        for fam_name in sorted(families.keys()):
            models_in_fam = sorted(
                families[fam_name], key=_model_size_b, reverse=True
            )
            sorted_models.extend(models_in_fam)

        # Re-run the auto-detect logic to determine what select_text_model
        # would pick if --model is omitted.
        all_text_names = [n for n in names if not _is_embedding(n)]
        auto_selected = select_text_model(all_text_names, prefer_loaded=False)

        # Show server info (loaded model, MTP, auth) when available.
        if _server_info:
            parts: list[str] = []
            if _server_info.get("loaded"):
                parts.append(f"model={_server_info['loaded']}")
            if _server_info.get("generation_mode"):
                parts.append(f"mode={_server_info['generation_mode']}")
            if _server_info.get("mtp_enabled"):
                parts.append(f"MTP(depth={_server_info.get('depth', '?')})")
            elif _server_info.get("load_mtp") is False:
                parts.append("MTP=off")
            if _server_info.get("api_key_required") is False:
                parts.append("no-auth")
            if parts:
                console.print(render.sanitize("  " + "  ".join(parts)), style="dim", markup=False)

        # ── Print sorted models grouped by family ────────────────────
        console.print(f"\n  Models on {_safe(_listing_provider.base_url)}  ({len(sorted_models)}):\n")
        current_family: str | None = None
        for name in sorted_models:
            fam = _family(name)
            if fam != current_family:
                # Print family header (Rich interprets bold, not literal brackets).
                console.print(render.sanitize(f"  \u2500 {fam.upper()} \u2500"), style="dim", markup=False)
                current_family = fam

            is_default = "(auto-selected)" if name == auto_selected else ""
            if _is_reasoning(name):
                tag = " [reasoning]"
            elif _is_embedding(name):
                tag = " [embedding]"
            else:
                tag = ""

            marker = " ▶ " if name == auto_selected else "  "
            console.print(
                render.sanitize(f"  {marker}{name}{tag}  {is_default}"),
                markup=False,  # tags like "[reasoning]" are literal text
            )

        # Show which model would be auto-selected
        if auto_selected:
            console.print(
                f"\n  Auto-selected model (when --model is omitted): "
                f"[bold]{_safe(auto_selected)}[/bold]"
            )
        else:
            console.print("\n  No text-capable model auto-selected.")

        console.print()

        # ── If only listing models (not languages), stop here ────────
        if not list_languages:
            raise typer.Exit(0)

        # ── Print languages (multi-column, adapted to terminal width) ──
        print()  # blank before language list
        _print_languages_list(console, LANGUAGES)
        print()  # blank after language list

        raise typer.Exit(0)

    # --debug-full implies --debug
    if debug_full:
        debug = True
    if size not in SIZES:
        console.print(
            f"[red]Invalid --size value: {_safe(size)}. "
            f"Must be one of: {', '.join(SIZES)}[/red]"
        )
        raise typer.Exit(2)

    # (``--version`` is eager: handled by ``_version_callback`` while the
    # options are parsed, before any validation below.)

    # Validate --sections: use parse_sections, keep exit code 2 and messages.
    try:
        sections_tuple = parse_sections(sections)
    except SectionsError as exc:
        if not exc.unknown:
            console.print(
                f"[red]Invalid --sections value: no sections specified. "
                f"Sections: {SECTION_CHOICES} (names or letters, e.g. -s sc)[/red]"
            )
        else:
            # Build the message: each item with its reason (if any),
            # with Rich markup wrapping the literal text.
            parts: list[str] = []
            for item, reason in zip(exc.unknown, exc.reasons):
                part = f"[bold]{_safe(item)}[/bold]"
                if reason:
                    part += f" ({reason})"
                parts.append(part)
            console.print(
                f"[red]Invalid --sections value: unknown section(s): "
                f"{', '.join(parts)}. Sections: "
                f"{SECTION_CHOICES} (names or letters, e.g. -s sc)[/red]"
            )
        raise typer.Exit(2)

    # Special case: -s questions requires -q.
    if "questions" in sections_tuple and not raw_questions:
        console.print(
            "[red]'questions' section requires at least one -q/--question option[/red]"
        )
        raise typer.Exit(2)

    # ── Validate --analyze: now a boolean flag ─
    analysis_dimensions: list[str] | None = None
    if analyze:
        analysis_dimensions = ["sentiment", "tone", "rhythm"]
        # If 'analysis' is not already in sections, add it automatically
        if "analysis" not in sections_tuple:
            sections_tuple = sections_tuple + ("analysis",)
    elif "analysis" in sections_tuple:
        # analysis came from -s a / -s analysis: also set dimensions
        analysis_dimensions = ["sentiment", "tone", "rhythm"]

    # --no-llm: questions and analysis need an LLM; the run goes on
    # without them, but says what it ignores (stderr, dim, no markup).
    if no_llm:
        ignored = []
        if raw_questions:
            ignored.append("-q")
        if analysis_dimensions is not None:
            ignored.append("-a")
        if ignored:
            Console(file=sys.stderr).print(
                f"--no-llm: ignoring {', '.join(ignored)} (they need an LLM).",
                style="dim",
                markup=False,
            )

    # Resolve language to full name (models understand "Portuguese"
    # but not "pt").  Pass None when the user did not specify --lang.
    lang_full: str | None = None
    if lang:
        lang_full = resolve_language_name(lang)

    # ── Source resolution (task 12) ────────────────────────────
    source_kind, source_value = resolve_source(
        url,
        video=video,
        webpage=webpage,
        input_file=input_file,
        text=text,
    )

    # ── Chat REPL: --chat standalone, no source (task 13) ──────
    if chat and not (
            url or video or webpage or input_file or text):
        # User only passed --chat (or -c) without any content.
        # Show info message and enter free-form chat REPL with model only.
        if not sys.stdin.isatty():
            console.print(
                "[yellow]No content specified for summarising. "
                "Chat mode requires a terminal (TTY).[/yellow]"
            )
            raise typer.Exit(1)
        # --no-llm: nothing to chat about.
        if no_llm:
            console.print(
                "[yellow]Chat mode requires an LLM "
                "(--no-llm is not supported).[/yellow]"
            )
            raise typer.Exit(1)
        console.print(
            "[dim]No content specified for summarising. "
            "Entering free-form chat mode.[/dim]"
        )
        print()  # blank line before REPL prompt
        _run_free_repl(
            provider=provider,
            model=model,
            api_base=api_base,
            api_key=api_key,
            think=think,
            max_tokens=max_tokens,
            timeout=timeout,
            output_language=lang_full or "English",
        )
        raise typer.Exit(0)

    # ── Chat REPL: --from-history KEY (task 13) ──────────────────
    if from_history:
        # Conflicts with any explicit source: cannot both load a report
        # and specify a new source.  (YouTube positional is also a source.)
        if (url
                or video or webpage or input_file or text):
            console.print(
                "[red]--from-history cannot be combined with a source "
                "(--video, --webpage, --input-file, --text, or a positional "
                "URL).[/red]"
            )
            raise typer.Exit(2)
        # Load the stored report and enter REPL directly.
        _hf_store = open_history(resolve_data_dir())
        report = _load_report_by_key(from_history, _hf_store)
        if report is None:
            console.print(
                f"[red]Report key '{from_history}' not found in history. "
                "Use 'skim history' to list keys.[/red]"
            )
            raise typer.Exit(1)
        _hf_store.close()
        # Enter REPL with the loaded report (source-agnostic).
        _run_repl(
            report,
            llm,  # type: ignore[arg-type]
            provider=provider,
            model=model,
            api_base=api_base,
            api_key=api_key,
            think=think,
            max_tokens=max_tokens,
            timeout=timeout,
            output_language=lang_full or "English",
        )
        raise typer.Exit(0)

    # ── Handle "unknown" source kind (task 12) ────────────────
    if source_kind == "unknown":
        # User passed something that's not YouTube, not a valid
        # URL, not a file, and not text — likely a typo or invalid input.
        # Try parse_video_id to get the original error message.
        try:
            parse_video_id(str(source_value))
        except InvalidUrlError:
            pass  # fall through to error below
        console.print(
            f"[red]Not a valid source input: {_safe(str(source_value))}[/red]"
        )
        raise typer.Exit(2)

    # ── Non-YouTube dispatch (task 12) ────────────────────────
    if source_kind != "youtube":
        _dispatch_non_youtube(
            source_kind, source_value,
            sections=sections_tuple, size=size, question=question,
            analysis=analyze, lang=lang, lang_full=lang_full,
            fmt=fmt, save=save, no_llm=no_llm, no_cache=no_cache,
            provider=provider, model=model, api_base=api_base,
            api_key=api_key, think=think, max_tokens=max_tokens,
            max_chars=max_chars, timeout=timeout,
            include_transcript=include_transcript, timing=timing,
            output_language=lang_full or "English",
            console=console, _safe=_safe, _render_terminal=_render_terminal,
            _format_timing=_format_timing, _print_analysis=_print_analysis,
            _print_text_sizes=_print_text_sizes, _part_usages=_part_usages,
            _chapter_usages=_chapter_usages,
        )

        # ── Chat REPL after non-YouTube run (task 13) ──────────
        if chat and sys.stdin.isatty():
            # Load the report that was just generated for REPL use.
            _load_report_by_key_for_repl = None  # type: ignore[assignment]
            # The facade writes to history; we can load it back.
            if history_store is not None and request is not None:
                _load_report_by_key_for_repl = stored_report(
                    history_store, request
                )
                if _load_report_by_key_for_repl is not None:
                    entry, rpt = _load_report_by_key_for_repl
                    _run_repl(
                        rpt,
                        llm,
                        provider=provider,
                        model=model,
                        api_base=api_base,
                        api_key=api_key,
                        think=think,
                        max_tokens=max_tokens,
                        timeout=timeout,
                        output_language=lang_full or "English",
                    )
        raise typer.Exit(0)  # Facade handled everything for non-YouTube.

    # ── Report history (before any LLM work) ───────────────────────
    # The key is the *request* (the model as asked for, None when
    # automatic), so a hit needs no model load: a stored report is shown
    # instead of asking the LLM again, and YouTube is never asked.
    # --refresh redoes everything (and stores the new report);
    # --no-llm and --no-cache runs neither read nor write the history.
    history_store: ReportHistory | None = None
    request: SummaryRequest | None = None

    def _build_request(
        provider: str,
        max_chars: int | None = None,
    ) -> SummaryRequest:
        return SummaryRequest(
            url=source_value,
            settings=LlmSettings(
                provider=provider,
                model=_settings.model,
                api_base=_settings.api_base,
                api_key=_settings.api_key,
                max_tokens=_settings.max_tokens,
            ),
            source_kind=source_kind,
            lang=lang,
            output_language=lang_full or "English",
            sections=sections_tuple,
            size=size,
            max_chars=max_chars,
            questions=(
                tuple(raw_questions) if raw_questions is not None else ()
            ),
            analysis_dimensions=(
                tuple(analysis_dimensions)
                if analysis_dimensions is not None
                else None
            ),
            think=think,
        )

    def _find_and_show(store, items):
        for item in items:
            req = _build_request(item, max_chars=max_chars)
            found = stored_report(store, req)
            if found is not None:
                entry, stored = found
                when = time.strftime(
                    "%Y-%m-%d %H:%M", time.localtime(entry.created_at),
                )
                Console(file=sys.stderr).print(
                    f"From the history: {entry.model}, {when} "
                    "(--refresh to run again).",
                    style="dim",
                    markup=False,
                )
                _show_finished_report(
                    stored,
                    fmt=fmt,
                    sections=sections_tuple,
                    include_transcript=include_transcript,
                    save=save,
                )
                raise typer.Exit(0)
        return None

    if not no_llm and not no_cache:
        history_store = open_history(resolve_data_dir())

    is_automatic = (
        not provider_chosen(option=provider, env=None)
        and _settings.api_base is None
        and _settings.model is None
    )

    # Check history before any discovery.  The automatic run looks up
    # DISCOVERY_PROVIDERS, any other run the one provider of _settings.
    if history_store is not None and not refresh:
        if is_automatic:
            _find_and_show(
                history_store, DISCOVERY_PROVIDERS,
            )
        else:
            _find_and_show(
                history_store, [_settings.provider],
            )

    # (a stored report needs no server; the model found is passed so
    # nothing is loaded; the key keeps the limit as asked for)

    if not no_llm and is_automatic:
        try:
            _found = _discover()
        except NoServerFound as exc:
            sys.stderr.write(exc.args[0] + "\n")
            raise typer.Exit(1) from exc
        if _found.note:
            Console(file=sys.stderr).print(
                _found.note, style="dim", markup=False,
            )
        _settings = dataclasses.replace(
            _settings,
            provider=_found.provider,
            api_base=_found.base_url,
        )
        _llm_model = _found.model  # For the LLM start (own variable).
        # 49: explicitly load a downloaded model when discovered.
        if _found.loads:
            _llm = make_llm(_settings.provider, _settings.api_base,
                            _settings.model, api_key=_settings.api_key or "",
                            timeout=_settings.max_tokens)
            try:
                _llm.load_model(_found.model)  # type: ignore[attr-defined]
            except AttributeError:
                pass  # provider doesn't support explicit load (e.g. Ollama)
            else:
                Console(file=sys.stderr).print(
                    f"Model {escape(_found.model)} loaded.", style="dim",
                    markup=False,
                )
            finally:
                _llm.close()
        request = _build_request(
            _settings.provider, max_chars=max_chars,
        )
        _run_max_chars = (
            _found.max_chars if max_chars is None else max_chars
        )
    else:
        _llm_model = _settings.model  # For the LLM start (own variable).
        request = _build_request(
            _settings.provider, max_chars=max_chars,
        )
        _run_max_chars = (
            max_chars if max_chars is not None else server_max_chars(
                _settings.api_base,
            )
        )

    # Build LLM (or skip)
    llm: object | None = None
    model_name: str | None = None

    # Build the LLM in the background while the video is fetched;
    # build errors will be visible at first use, not upfront.
    if not no_llm:
        # think/max_tokens are passed only when set, so a stand-in
        # _start_llm that takes only the settings keeps working.
        _extra: dict[str, object] = {}
        if think:
            _extra["think"] = True
        if _settings.max_tokens is not None:
            _extra["max_tokens"] = _settings.max_tokens
        llm = _start_llm(
            _settings.provider,
            _llm_model,
            _settings.api_base,
            _settings.api_key,
            timeout=timeout,
            **_extra,
        )
        model_name = _llm_model

    # ── Build cache + fetchers (when cache is enabled) ───────────
    _fetch_metadata = _fetch_transcript = None
    _cache_hits: list[str] = []
    _fetch_kwargs: dict[str, object] = {}
    if not no_cache:
        def _on_hit(kind: str) -> None:
            _cache_hits.append(kind)

        _fetch_metadata, _fetch_transcript = youtube_fetchers(
            resolve_data_dir(), refresh=refresh, on_hit=_on_hit,
        )
        _fetch_kwargs = {
            "fetch_metadata": _fetch_metadata,
            "fetch_transcript": _fetch_transcript,
        }

    def _print_cache_notice() -> None:
        parts: list[str] = []
        if "metadata" in _cache_hits:
            parts.append("video info")
        if "transcript" in _cache_hits:
            parts.append("transcript")
        if parts:
            Console(file=sys.stderr).print(
                f"From the cache: {' and '.join(parts)} (--refresh to fetch again).",
                style="dim",
                markup=False,
            )

    def _on_notice_with_cache(
        stage: str, detail: object, result: object, usage: object, elapsed: float,
    ) -> None:
        if stage == "fetch" and _cache_hits:
            _print_cache_notice()

    # ── Terminal (streaming) path ────────────────────────────────
    if fmt == "terminal":
        # Compute active sections for terminal rendering (includes
        # ``"transcript"`` when ``--include-transcript`` is set,
        # exactly like the json/markdown path).
        if include_transcript:
            active_sections = sections_tuple + ("transcript",)
        else:
            active_sections = sections_tuple

        if no_llm:
            # No LLM: use the standard pipeline, no streaming needed.
            try:
                report, _ = run(source_value,
                lang=lang,
                    output_language=lang_full or "English",
                    sections=sections_tuple,
                    size=size,
                    max_chars=_run_max_chars,
                    **_fetch_kwargs,
                    on_stage_end=_on_notice_with_cache,
                )
            except Exception as exc:
                if isinstance(exc, InvalidUrlError):
                    console.print(
                        f"[red]Not a valid YouTube URL: {_safe(url)}[/red]"
                    )
                    raise typer.Exit(2)
                if isinstance(exc, VideoNotFoundError):
                    console.print("[red]Video not found (deleted or private?)[/red]")
                    raise typer.Exit(1)
                if isinstance(exc, VideoUnavailableError):
                    console.print(f"[red]{_safe(exc)}[/red]")
                    raise typer.Exit(1)
                if isinstance(exc, TranscriptBlockedError):
                    console.print(
                        "[red]YouTube blocked the transcript request (IP rate-limited). Try again later.[/red]"
                    )
                    raise typer.Exit(1)
                raise
            output = _render_terminal(report, active_sections)
            console.print(output, soft_wrap=True)
            if save:
                with open(save, "w", encoding="utf-8") as f:
                    f.write(render.to_text(report, active_sections))
            raise typer.Exit(0)

        # Streaming: fetch metadata → print title → stream summary → stream key points.
        on_token = _make_token_handler(quiet=False)

        # ── Terminal printer: turns pipeline.run events into terminal output ──
        class _Tprinter:
            """Produces the same terminal output that the old terminal runner did."""

            def __init__(self) -> None:
                self._questions_asked = 0
                self._questions_total = len(raw_questions) if raw_questions else 0
                self._analysis_done = False
                self._content: object | None = None
                # Timing values collected by on_stage_end.
                self.elapsed_fetch = 0.0
                self.elapsed_summary = 0.0
                self.elapsed_keypoints = 0.0
                self.elapsed_questions = 0.0
                self.analysis_elapsed = 0.0
                self.elapsed_chapters = 0.0
                # "part" + "condense" stages share one timing slot.
                self.elapsed_parts = 0.0

            def on_metadata(self, content: object) -> None:
                self._content = content
                # Debug: print model config and source info.
                if debug and llm:
                    print()  # blank line before debug header
                    _print_debug_info(llm, content)

                # Print metadata + title IMMEDIATELY (before any LLM calls).
                print()  # blank line before content
                print(f"  {render.sanitize(content.title)}")

                ud = getattr(content, "upload_date", None)
                if ud and len(ud) == 8 and ud.isdigit():
                    ud = f"{ud[:4]}-{ud[4:6]}-{ud[6:8]}"
                # Build the header line: add chapter count when present.
                ch_str = ""
                chapters = getattr(content, "chapters", None)
                if chapters:
                    n = len(chapters)
                    if n:
                        ch_str = f"  ·  {render.chapter_count(n)}"
                print(
                    f"  {render.sanitize(content.channel)}  ·  {render.format_duration(content.duration)}"
                    + ch_str
                    + (f"  ·  {render.sanitize(ud)}" if ud else "")
                )

            def on_transcript(self, transcript: object | None) -> None:
                # Display transcript text when requested (before LLM calls).
                if include_transcript and transcript:
                    console.print("[bold]── Transcript ────────────────────────────[/bold]")
                    print(f"  {render.sanitize(transcript.text)}")

                # Debug: print text sizes (title, description, transcript).
                if debug and self._content:
                    _print_text_sizes(
                        self._content.title if hasattr(self._content, "title") else "",
                        self._content.description if hasattr(self._content, "description") else "",
                        transcript,
                    )

            def on_chapters(self, chapters: list[ChapterSummary]) -> None:
                # Print the chapter section (after summary + key points,
                # before questions).  Use render.chapter_section for the
                # content; escape chapter titles so Rich markup in a title
                # is shown literally.  chapter_section already includes
                # the heading line, so just iterate over it.  Pass
                # the video so each chapter title line gets a link.
                for line in render.chapter_section(chapters, content=self._content):
                    # Line is a Line dataclass: (style, text, link).
                    # Escape Rich markup in the text so it shows literally.
                    if line.style:
                        inner = f"[{line.style}]{_safe(line.text)}[/{line.style}]"
                    else:
                        inner = _safe(line.text)
                    if line.link:
                        console.print(f"[link={line.link}]{inner}[/link]", soft_wrap=True)
                    elif line.style:
                        console.print(f"[{line.style}]{_safe(line.text)}[/{line.style}]")
                    else:
                        print(line.text)

            def on_stage_start(self, stage: str, detail: tuple[int, str] | None) -> None:
                _print_part_progress(stage, detail)
                if stage == "summary":
                    print()  # blank line before summary
                elif stage == "keypoints":
                    print()  # blank line before keypoints
                elif stage == "question":
                    if not self._questions_asked:
                        print()  # blank line before questions
                        console.print(
                            "[bold]── Questions ─────────────────────────[/bold]"
                        )
                    self._questions_asked += 1
                    # Print the Q line BEFORE the LLM call so it appears before the
                    # streaming answer (on_token prints tokens live).
                    if detail:
                        print()
                        print(f"  ── Q: {render.sanitize(str(detail[1]))}")
                        print()
                elif stage == "chapters":
                    print()  # blank line before chapter request

            def on_stage_end(
                self,
                stage: str,
                detail: tuple[int, str] | None,
                result: object,
                usage: LlmUsage | None,
                elapsed: float,
            ) -> None:
                # ── Timing collection (for the CLI footer). ───────────
                if stage == "fetch":
                    self.elapsed_fetch = elapsed
                elif stage == "summary":
                    self.elapsed_summary = elapsed
                elif stage == "keypoints":
                    self.elapsed_keypoints = elapsed
                elif stage == "question":
                    self.elapsed_questions += elapsed
                elif stage == "analysis":
                    self.analysis_elapsed = elapsed
                elif stage == "chapters":
                    self.elapsed_chapters += elapsed
                elif stage == "part" or stage == "condense":
                    self.elapsed_parts += elapsed

                # Separate calls: blank line after each section.
                if stage == "summary":
                    print()  # blank line after summary
                elif stage == "keypoints":
                    print()  # blank line after key points

                # Questions: the answer was streamed by on_token.
                if stage == "question":
                    print()  # blank line between answer and next Q (or end)
                    # Extra blank line after the last question (to match the
                    # old terminal runner's final ``print()``).
                    if self._questions_asked >= self._questions_total:
                        print()  # blank line after all questions (final)

                # Analysis (non-streaming, printed as parsed JSON).
                if stage == "analysis" and result:
                    if not self._analysis_done:
                        print()  # blank line before analysis header
                        _print_analysis(result if isinstance(result, dict) else {})
                        self._analysis_done = True
                    print()  # blank line after analysis

        printer = _Tprinter()
        # Keep reference to video for transcript callback.
        _video_ref: object | None = None

        # ── Terminal wrapper: printer.on_stage_end + cache notice ────
        def _on_terminal_stage_end(
            stage: str, detail: object, result: object, usage: object, elapsed: float,
        ) -> None:
            printer.on_stage_end(stage, detail, result, usage, elapsed)
            if stage == "fetch" and _cache_hits:
                _print_cache_notice()

        try:
            report, usage_dict = run(source_value,
                llm=llm,
                lang=lang,
                output_language=lang_full or "English",
                sections=sections_tuple,
                size=size,  # type: ignore[arg-type]
                streaming=True,
                max_chars=_run_max_chars,
                on_prompt=(
                    lambda l, s, p: _print_prompt(l, s, p, full=debug_full)
                    if debug
                    else lambda l, s, p: None
                ),
                on_debug=(
                    lambda msg: console.print(msg, style="dim yellow", markup=False)
                    if debug
                    else lambda msg: None
                ),
                on_model_wait=lambda: _await_model(llm, to_stderr=False),
                questions=raw_questions,
                analysis_dimensions=analysis_dimensions,
                on_llm_token=on_token,
                on_metadata=printer.on_metadata,
                on_transcript=printer.on_transcript,
                on_stage_start=printer.on_stage_start,
                **_fetch_kwargs,
                on_stage_end=_on_terminal_stage_end,
                on_chapters=printer.on_chapters,
                on_llm_start=lambda label: None,  # no-op for terminal (streaming already prints)
                on_notice=lambda msg: Console(file=sys.stderr).print(
                    msg, style="dim", markup=False
                ),
            )
        except Exception as exc:
            if isinstance(exc, InvalidUrlError):
                console.print(
                    f"[red]Not a valid YouTube URL: {_safe(url)}[/red]"
                )
            elif isinstance(exc, VideoNotFoundError):
                console.print("[red]Video not found (deleted or private?)[/red]")
            elif isinstance(exc, VideoUnavailableError):
                console.print(f"[red]{_safe(exc)}[/red]")
            elif isinstance(exc, NoTranscriptError):
                console.print(
                    "[yellow]No transcript available — summarizing title + description only[/yellow]"
                )
            elif isinstance(exc, TranscriptBlockedError):
                console.print(
                    "[red]YouTube blocked the transcript request (IP rate-limited). Try again later.[/red]"
                )
            elif isinstance(exc, LlmError):
                console.print(
                    f"[red]LLM request failed: {_safe(exc)}\n"
                    "Check --api-base/--api-key and that the server is running[/red]"
                )
            else:
                console.print(
                    f"[red]Unexpected error: {_safe(exc)}[/red]"
                )
            raise typer.Exit(1) from exc

        # The build has finished: refresh the (full, resolved) model
        # name from the real config for the timing footer / save.
        model_name = resolved_model(llm, model_name)

        # A successful run with an LLM keeps the report in the history
        # (a miss, or the replacement a --refresh asks for).  A failed
        # run never gets here, and --no-llm / --no-cache runs have no
        # store.
        if history_store is not None and request is not None:
            remember(history_store, request, report, model=model_name)

        # Copy collected timings from the printer.
        elapsed_fetch = printer.elapsed_fetch
        elapsed_summary = printer.elapsed_summary
        elapsed_keypoints = printer.elapsed_keypoints
        elapsed_questions = printer.elapsed_questions
        analysis_elapsed = printer.analysis_elapsed
        elapsed_chapters = printer.elapsed_chapters

        # Timing footer (optional).
        text_sizes: dict[str, int] = {}
        text_sizes["title"] = len(report.content.title)
        text_sizes["description"] = len(report.content.description)
        if report.transcript is not None:
            text_sizes["transcript"] = len(report.transcript.text)

        # Determine which sections actually ran (used for stage label
        # in the timing footer).  Compute once so both the console
        # print and the --save block reuse the same value.
        summary_usage = usage_dict.get("summary")
        keypoints_usage = usage_dict.get("keypoints")
        running: list[str] = []
        if summary_usage is not None:
            running.append("summary")
        if keypoints_usage is not None:
            running.append("keypoints")
        if raw_questions:
            running.append("questions")
        analysis_usage = usage_dict.get("analysis")
        if analysis_usage is not None:
            running.append("analysis")
        # chapters_N keys indicate chapter requests were made.
        if any(k.startswith("chapters_") for k in usage_dict):
            running.append("chapters")
        stages = tuple(running) if running else ("summary", "keypoints")

        if timing and llm:
            print()  # blank line before timing
            console.print(
                _format_timing(
                    elapsed_fetch, elapsed_summary, elapsed_keypoints,
                    model_name, summary_usage, keypoints_usage,
                    text_sizes=text_sizes,
                    stages=stages,
                    elapsed_questions=elapsed_questions,
                    question_usages=tuple(
                        usage_dict.get(f"question_{i+1}")
                        for i in range(len(raw_questions or []))
                    ) if raw_questions else (),
                    elapsed_analysis=analysis_elapsed,
                    analysis_usage=analysis_usage,
                    elapsed_parts=printer.elapsed_parts,
                    part_usages=_part_usages(usage_dict),
                    elapsed_chapters=elapsed_chapters,
                    chapter_usages=_chapter_usages(usage_dict),
                ),
                style="dim",
            )
            print()  # blank line after timing

        # Save to file if requested (render without streaming).
        if save:
            output = render.to_text(report, active_sections)
            # Append timing if requested (elapsed + model/token info).
            if timing and model_name:
                output += "\n" + _format_timing(
                    elapsed_fetch, elapsed_summary, elapsed_keypoints,
                    model_name, summary_usage, keypoints_usage,
                    text_sizes=text_sizes,
                    stages=stages,
                    elapsed_questions=elapsed_questions,
                    question_usages=tuple(
                        usage_dict.get(f"question_{i+1}")
                        for i in range(len(raw_questions or []))
                    ) if raw_questions else (),
                    elapsed_analysis=analysis_elapsed,
                    analysis_usage=analysis_usage,
                    elapsed_parts=printer.elapsed_parts,
                    part_usages=_part_usages(usage_dict),
                    elapsed_chapters=elapsed_chapters,
                    chapter_usages=_chapter_usages(usage_dict),
                )
            with open(save, "w", encoding="utf-8") as f:
                f.write(output)

        raise typer.Exit(0)

    # ── JSON / Markdown path (no streaming) ──────────────────────
    def _on_llm_start(_label: str) -> None:
        # If the background model build is still loading by the time
        # the LLM work starts, say so — on stderr, so stdout stays
        # pure data in json mode.
        if isinstance(llm, LazyLlm) and not llm.ready:
            Console(file=sys.stderr).print("[dim]  Loading model …[/dim]")

    try:
        report, _ = run(source_value,
                llm=llm,
            lang=lang,
            output_language=lang_full or "English",
            sections=sections_tuple,
            size=size,
            streaming=False,
            on_model_wait=lambda: _await_model(llm, to_stderr=True),
            on_llm_start=_on_llm_start,
            on_stage_start=_print_part_progress,
            max_chars=_run_max_chars,
            on_notice=lambda msg: Console(file=sys.stderr).print(
                msg, style="dim", markup=False
            ),
            questions=raw_questions,
            analysis_dimensions=analysis_dimensions,
            **_fetch_kwargs,
            on_stage_end=_on_notice_with_cache,
        )
    except Exception as exc:
        if isinstance(exc, InvalidUrlError):
            console.print(
                f"[red]Not a valid YouTube URL: {_safe(url)}[/red]"
            )
            raise typer.Exit(2)
        if isinstance(exc, VideoNotFoundError):
            console.print("[red]Video not found (deleted or private?)[/red]")
            raise typer.Exit(1)
        if isinstance(exc, VideoUnavailableError):
            console.print(f"[red]{_safe(exc)}[/red]")
            raise typer.Exit(1)
        if isinstance(exc, NoTranscriptError):
            console.print(
                "[yellow]No transcript available — summarizing title + description only[/yellow]"
            )
        if isinstance(exc, TranscriptBlockedError):
            console.print(
                "[red]YouTube blocked the transcript request (IP rate-limited). Try again later.[/red]"
            )
            raise typer.Exit(1)
        if isinstance(exc, LlmError):
            console.print(
                f"[red]LLM request failed: {_safe(exc)}\n"
                "Check --api-base/--api-key and that the server is running[/red]"
            )
            raise typer.Exit(1)
        raise

    # The build has finished: refresh the (full, resolved) model name
    # from the real config (for the history entry).
    model_name = resolved_model(llm, model_name)

    # A successful run with an LLM keeps the report in the history
    # (a miss, or the replacement a --refresh asks for).  A failed
    # run never gets here, and --no-llm / --no-cache runs have no
    # store.
    if history_store is not None and request is not None:
        remember(history_store, request, report, model=model_name)

    # Render, show and save the finished report.
    _show_finished_report(
        report,
        fmt=fmt,
        sections=sections_tuple,
        include_transcript=include_transcript,
        save=save,
    )

    raise typer.Exit(0)


def _print_languages_list(
    console: "rich.console.Console", lang_map: dict[str, str],
) -> None:
    """Print the language map in compact multi-column format,
    adapted to the actual terminal width."""
    # Use Rich's own width detection (handles isatty, env overrides, etc.)
    cols = console.width if console.width else 80  # classic default

    # Reserve 2-char indent + 2-char inter-col spacing.
    usable = cols - 2

    # Sort by language name, grouping related variants together.
    # Strip known variant prefixes to derive a "root" sort key so
    # pt / pt-br / pt-pt and zh / zh-cn / zh-tw stay adjacent.
    _VARIANT_PREFIXES = (
        "Brazilian ", "European ", "Simplified ", "Traditional ",
        "Ancient ",
    )

    def _root(name: str) -> str:
        for pfx in _VARIANT_PREFIXES:
            if name.startswith(pfx):
                return name[len(pfx):]
        return name

    # A "variant" code has a hyphenated suffix (pt-br, zh-cn, …).
    # Generic codes (pt, zh, …) always sort before their variants.
    def _is_variant(code: str) -> bool:
        return "-" in code

    entries = sorted(
        lang_map.items(),
        key=lambda kv: (_root(kv[1]), _is_variant(kv[0]), kv[0], kv[1]),
    )
    code_width = max(len(code) for code, _ in entries)

    # Uniform column width = max code + " → " + max name
    max_name_len = max(len(name) for _, name in entries)
    col_width = code_width + 4 + max_name_len  # e.g. 5 + 4 + 16 = 25

    # Try max 7 columns, stepping down until everything fits.
    col_count = 7
    while col_count >= 2:
        if col_count * col_width + 2 * (col_count - 1) <= usable:
            break
        col_count -= 1

    # Split entries into column buckets (fill column 1, then 2, …).
    n = len(entries)
    buckets: list[list[tuple[str, str]]] = [[] for _ in range(col_count)]
    row_count = (n + col_count - 1) // col_count  # ceil
    for c in range(col_count):
        for r in range(row_count):
            idx = c * row_count + r
            if idx < n:
                buckets[c].append(entries[idx])

    # Uniform-format row string (one col_width placeholder per col).
    row_fmt = "  ".join(
        f"{{:<{col_width}s}}" for _ in range(col_count)
    )
    for r in range(row_count):
        row_items = []
        for c in range(col_count):
            if r < len(buckets[c]):
                code, name = buckets[c][r]
                # code padded, " → " literal, name — arrows always align.
                row_items.append(
                    f"{code:<{code_width}} → {name}"
                )
            else:
                row_items.append("")
        console.print(row_fmt.format(*row_items))


# ── History subcommand (task 12) ────────────────────────────────────


@app.command("history", help="List report history (CLI subcommand).")
def _history_cli(
    limit: int = typer.Option(20, "--limit", "-L", help="Max entries to show (default 20)."),
    as_json: bool = typer.Option(False, "--json", help="Print JSON instead of text table."),
) -> None:
    """Print the report history (CLI subcommand)."""
    history_command(limit=limit, as_json=as_json)


def entrypoint(argv: Sequence[str] | None = None) -> None:
    """Entrypoint wrapper that catches unexpected exceptions."""
    if argv is None:
        argv = sys.argv[1:]

    # Rewrite every standalone ``-h`` to ``--help`` so it coexists
    # with other valid short flags (e.g. ``-h -v -t``).
    argv = ["--help" if a == "-h" else a for a in argv]

    try:
        app(argv)
    except SystemExit as exc:
        raise  # typer.Exit raises SystemExit — let it through
    except Exception as exc:
        console.print(f"[red]Unexpected error: {_safe(exc)}[/red]")
        raise typer.Exit(1) from exc


if __name__ == "__main__":
    entrypoint()
