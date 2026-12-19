"""CLI entry point: parses arguments, calls pipeline, renders output.

Typer app — no business logic. Maps errors to exit codes 0/1/2.
"""

from __future__ import annotations

import dataclasses
import json
import re
import sys
import threading
from typing import Any, Callable, Sequence

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.padding import Padding
from rich.status import Status
from rich.text import Text
from typer.core import TyperGroup
from typer._click.core import Context

from skim_this import render
from skim_this.cli_sources import resolve_source, build_source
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
    resolve_language_name,
    resolve_settings,
    run,
    score_model,
    select_text_model,
    SIZES,
    start_llm,
    follow_up,
    resolved_model,
    summarize_text,
    summarize_file,
    summarize_webpage,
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

    def _restore_unprovided(self, ctx: Context, tokens: list[str],
                            before: dict) -> None:
        """Keep the first parse's values for parameters the tokens omit.

        A re-parse runs ``parse_args`` over **every** parameter, so the
        ones the leftover tokens do not mention fall back to their
        defaults — user report 2026-12-18: ``skim -c URL --size xl`` lost
        ``chat`` (no REPL after the run) and ``-l pt`` / ``-tm`` given
        before the URL died the same way.  Only parameters whose option
        strings appear in *tokens* keep the re-parsed values; every other
        parameter is restored to what the first parse saw.

        *Tokens* must be a **snapshot** taken before the re-parse: click's
        parser consumes the list in place, and an empty token set looks
        like "nothing was mentioned" — the re-parse's own values would be
        restored away (user report 2026-12-19: ``skim URL --size xs -c``
        lost the REPL, and a ``--size`` after the URL was silently
        dropped even when the REPL appeared).
        """
        token_set = set(tokens)
        for param in self.get_params(ctx):
            names = set(getattr(param, "opts", None) or ())
            names |= set(getattr(param, "secondary_opts", None) or ())
            if names and names & token_set:
                continue  # the tokens carry this option — keep the new value
            if param.name in before:
                ctx.params[param.name] = before[param.name]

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
            tokens = list(rest)
            snapshot = list(tokens)  # click consumes `tokens` in place
            before = dict(ctx.params)
            try:
                ctx.allow_interspersed_args = True
                rest = super().parse_args(ctx, tokens)
                # The re-parse resets every parameter the tokens do not
                # mention — restore those (see _restore_unprovided).
                self._restore_unprovided(ctx, snapshot, before)
                return rest
            finally:
                ctx.allow_interspersed_args = saved

        return rest

    def invoke(self, ctx: Context):
        # If _protected_args is option-like, re-parse (don't dispatch subcommand).
        if ctx._protected_args and ctx._protected_args[0].startswith("-"):
            saved_inter = ctx.allow_interspersed_args
            tokens = list(ctx._protected_args) + list(ctx.args)
            snapshot = list(tokens)  # click consumes `tokens` in place
            before = dict(ctx.params)
            ctx.allow_interspersed_args = True
            super().parse_args(ctx, tokens)
            # The re-parse resets every parameter the tokens do not
            # mention (the old code rescued only ``url``) — restore the
            # rest to what the first parse saw (2026-12-18).  The snapshot
            # matters: click emptied ``tokens`` during the parse, and an
            # empty set would reset the re-parse's own values too
            # (2026-12-19: ``URL --size xs -c`` lost the REPL; a size
            # after the URL was silently dropped).
            self._restore_unprovided(ctx, snapshot, before)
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


def _await_model(llm: object) -> object:
    """Wait for a background LLM build to finish (no-op for real LLMs).

    Prints a short status line when the wait is actually needed, so the
    user sees something while the model loads (the header is already on
    screen).  Raises the stored error if the build failed.

    The line goes to stderr — stdout carries the report (or pure data in
    json/markdown).  On a terminal it is an animated ``Status`` spinner
    that disappears when the model is ready and the streaming starts
    (Área 27, 2026-12-18); anywhere else a static dim line.
    """
    if not isinstance(llm, LazyLlm):
        return llm
    if not llm.ready:
        target = Console(file=sys.stderr)
        if target.is_terminal:
            with Status("[dim]  Loading model …[/dim]", console=target,
                        spinner="dots"):
                return llm.resolve()
        target.print("[dim]  Loading model …[/dim]")
    return llm.resolve()


def _render_terminal(report: Report, sections: tuple[str, ...]) -> str:
    """Build a rich terminal output string.

    Delegates to ``skim_this.render.layout`` (at the console width —
    Área 27) and wraps each line's text in Rich markup.  Lines with a
    ``link`` are wrapped in ``[link={url}]…[/link]`` around the styled,
    escaped text.
    The ``plain`` argument was removed — use
    ``skim_this.render.to_text`` for plain output.
    """
    parts: list[str] = []
    for line in render.layout(report, sections, width=console.width):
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
    layout (as for ``--no-llm`` and the non-YouTube sources); ``-it``
    adds the transcript to the rendered sections; ``-o`` saves the file
    as usual (plain text for ``terminal``).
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

def _print_analysis(analysis: dict[str, object], width: int = 80) -> None:
    """Print the analysis result in terminal format."""
    if not analysis:
        return
    console.print(f"[bold]{render.section_header('Analysis', width)}[/bold]")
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
    follow-up question.  Ctrl-C stops the current call and the loop continues;
    Ctrl-C at the prompt, Ctrl-D / EOF exit silently (exit code 0).
    --no-llm → no REPL.
    """
    # --no-llm: nothing to chat about.
    if llm is None:
        Console(file=sys.stderr).print(
            "[yellow]Chat mode requires an LLM (--no-llm is not supported).[/yellow]"
        )
        raise typer.Exit(1)

    from skim_this.tasks.languages import _detect_question_language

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
        "answer; Ctrl-D / EOF exits (Ctrl-C at the prompt exits too).[/dim]"
    )
    Console(file=sys.stderr).print()

    while True:
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            break  # Ctrl-C at the prompt: exit (same as Ctrl-D)
        except EOFError:
            break
        if line == "":  # EOF
            break

        line = line.rstrip("\n\r")
        stripped = line.strip()
        if not stripped:  # skip blank lines
            continue

        try:
            # The answer follows the question's language when the detector
            # recognises it (the web page's policy, 2026-12-07) — else the
            # run's output language.
            detected = _detect_question_language(stripped)
            chat_lang = (
                resolve_language_name(detected) if detected else output_language
            )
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
                output_language=chat_lang,
                on_notice=lambda msg: Console(file=sys.stderr).print(
                    msg, style="dim", markup=False
                ),
            )
            pairs.append((stripped, answer))
            # The answer is indented two spaces (Área 27): it sits apart
            # from the question the user typed.  Padding indents every
            # rendered line, wrapped ones included; Text keeps the model's
            # brackets literal.
            console.print(Padding(Text(answer), (0, 0, 0, 2)))
            print()  # blank line after answer

        except KeyboardInterrupt:
            # Ctrl-C during the call: stop it, keep the REPL going.  (Until
            # 2026-12-18 nothing caught it here: Typer turned it into a
            # silent exit 130 and the session died — while the prompt
            # promised "stops the current call".)
            Console(file=sys.stderr).print("stopped.")
            print()  # blank line so next prompt is clean
            continue
        except Exception as exc:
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
    ``complete`` (fall-back two-string format).  Ctrl-C stops the current
    call and continues; Ctrl-C at the prompt, Ctrl-D / EOF exit.
    """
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

    Console(file=sys.stderr).print()
    Console(file=sys.stderr).print(
        "[dim]Free-form chat mode: type messages line by line. "
        "Ctrl-C stops the current answer; Ctrl-D / EOF exits (Ctrl-C at the "
        "prompt exits too).[/dim]"
    )
    Console(file=sys.stderr).print()

    while True:
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            break  # Ctrl-C at the prompt: exit (same as Ctrl-D)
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
                output_language,
            )
            pairs.append((stripped, answer))
            # The answer is indented two spaces (Área 27): it sits apart
            # from the question the user typed.  Padding indents every
            # rendered line, wrapped ones included; Text keeps the model's
            # brackets literal.
            console.print(Padding(Text(answer), (0, 0, 0, 2)))
            print()  # blank line after answer

        except KeyboardInterrupt:
            # Ctrl-C during the call: stop it, keep the REPL going (as the
            # post-run REPL, 2026-12-18).
            Console(file=sys.stderr).print("stopped.")
            print()
            continue
        except Exception as exc:
            Console(file=sys.stderr).print(
                f"[red]Chat error: {_safe(str(exc))}[/red]"
            )
            print()
            continue


def _free_chat_turn(
    llm: Llm,
    question: str,
    previous: Sequence[tuple[str, str]],
    output_language: str,
) -> str:
    """One free-form chat turn.

    The system message carries the language instruction: the question's
    language when the detector recognises it (the web page's policy,
    2026-12-07), else the conversation's language (``--lang``, English
    by default).  Builds the conversation from previous Q/A pairs + the
    new question, bounded to the model context — the web page's policy:
    the most recent messages fill the budget, oldest dropped first, and
    with the context unknown a bounded recent tail (no notice).  The
    system message rides on top, outside the budget.  Calls
    ``complete_chat_with_usage`` (when available) or ``complete``
    (two-string fallback).
    """
    from skim_this.config import context_tokens
    from skim_this.llm.budget import (
        chat_context_chars, fit_chat_history, fit_chat_messages,
    )
    from skim_this.tasks import system_prompt as _task_system_prompt
    from skim_this.tasks.languages import _detect_question_language

    detected = _detect_question_language(question)
    lang = resolve_language_name(detected) if detected else output_language
    system_prompt = _task_system_prompt(lang)

    reserve = getattr(getattr(llm, "_config", None), "max_tokens", 4096)
    if not isinstance(reserve, int) or reserve <= 0:
        reserve = 4096
    ctx_chars = chat_context_chars(llm, reserve, context_tokens())

    # Try the chat (message-list) API.
    complete_fn = getattr(llm, "complete_chat_with_usage", None)
    if callable(complete_fn):
        msgs: list[tuple[str, str]] = []
        for q, a in previous:
            msgs.append(("user", q))
            msgs.append(("assistant", a))
        msgs.append(("user", question))
        kept, notice = fit_chat_messages(ctx_chars, msgs)
        if notice:
            Console(file=sys.stderr).print(notice, style="dim", markup=False)
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt}]
        messages += [{"role": role, "content": text} for role, text in kept]
        text, _ = complete_fn(messages)
        return text

    # Fallback: two-string format — the pairs that fit the budget.
    pairs, notice = fit_chat_history(ctx_chars, 0, list(previous))
    if notice:
        Console(file=sys.stderr).print(notice, style="dim", markup=False)
    parts: list[str] = []
    for q, a in pairs:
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
    options: dict[str, object] = {"store": False}  # the CLI runs ephemeral (plano-cli-efemero)
    if no_llm:
        options["no_llm"] = True  # the facades skip the session; the pipeline runs LLM-less
    if lang:
        options["lang"] = lang
    options["output_language"] = output_language
    if raw_questions := tuple(question) if question else ():
        options["questions"] = raw_questions
    if analysis:
        options["analysis_dimensions"] = ()
    if size:
        options["size"] = size

    # One session for the run (and the REPL after it): the same
    # make_llm call the free-form REPL makes — the flags win, then the
    # defaults.  The CLI runs ephemeral: every facade call carries
    # store=False, so the database stays out of it.
    llm: object | None = None
    if not no_llm:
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

    # ── Route to the appropriate facade ────────────────────────
    if source_kind == "webpage":
        report = summarize_webpage(str(source_value), llm=llm, **options)
    elif source_kind == "file":
        report = summarize_file(str(source_value), llm=llm, **options)
    elif source_kind == "text":
        # Determine title/description from the text content.
        text_val = str(source_value)
        report = summarize_text(text_val, llm=llm, **options)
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
    return report, llm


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
    chat: bool = typer.Option(
        False, "--chat", "-c",
        rich_help_panel="Chat REPL",
        help="Enter interactive multi-turn chat mode (REPL). "
             "After a successful run. "
             "Type questions line by line; Ctrl-C stops the current answer; "
             "Ctrl-D / EOF (or Ctrl-C at the prompt) exits.",
    ),
    just_chat: bool = typer.Option(
        False, "--just-chat", "-jc",
        rich_help_panel="Chat REPL",
        help="Chat with the model only — no source, no report. "
             "Conflicts with a URL/text source.",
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
    # When a subcommand is dispatched, skip the callback body.
    if ctx.invoked_subcommand is not None:
        return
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
    # ``-s ""`` with a chat mode: fetch the source, generate nothing, and
    # chat with the fetched content — the transcript is the chat's core
    # context (user, 2026-12-19).  Without a chat mode there is nothing to
    # fetch for, and the classic error stands.
    if not sections.strip() and (chat or just_chat):
        sections_tuple: tuple[str, ...] = ()
    else:
        try:
            sections_tuple = parse_sections(sections)
        except SectionsError as exc:
            if not exc.unknown:
                console.print(
                    f"[red]Invalid --sections value: no sections specified. "
                    f"Sections: {SECTION_CHOICES} (names or letters, e.g. "
                    f"-s sc)[/red]"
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

    # ── --just-chat: the model-only REPL, named (user, 2026-12-19) ──
    # The same free-form chat ``-c`` with no source has offered since
    # 2026-12-16 — this is its explicit, discoverable form.
    if just_chat:
        if url or video or webpage or input_file or text:
            console.print(
                "[red]--just-chat does not take a source — drop the "
                "URL/text, or use -c to chat with one.[/red]"
            )
            raise typer.Exit(2)
        if not sys.stdin.isatty():
            console.print(
                "[yellow]--just-chat requires a terminal (TTY).[/yellow]"
            )
            raise typer.Exit(1)
        if no_llm:
            console.print(
                "[yellow]Chat mode requires an LLM "
                "(--no-llm is not supported).[/yellow]"
            )
            raise typer.Exit(1)
        console.print(
            "[dim]Entering free-form chat mode (--just-chat).[/dim]"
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

    # ── Chat REPL: --chat standalone, no source (task 13) ──────
    # Before source resolution: with no source, resolve_source exits 2 —
    # the free-form REPL was unreachable until 2026-12-16.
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

    # ── Source resolution (task 12) ────────────────────────────
    source_kind, source_value = resolve_source(
        url,
        video=video,
        webpage=webpage,
        input_file=input_file,
        text=text,
    )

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
        rpt, repl_llm = _dispatch_non_youtube(
            source_kind, source_value,
            sections=sections_tuple, size=size, question=question,
            analysis=analyze, lang=lang, lang_full=lang_full,
            fmt=fmt, save=save, no_llm=no_llm,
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
        # The report the dispatch just produced, and the session it used
        # (both in memory — the CLI no longer reads or writes the DB).
        # --no-llm: no session was built; the run stands, no REPL.
        if chat and not no_llm and sys.stdin.isatty():
            _run_repl(
                rpt,
                repl_llm,
                provider=provider,
                model=model,
                api_base=api_base,
                api_key=api_key,
                think=think,
                max_tokens=max_tokens,
                timeout=timeout,
                output_language=lang_full or "English",
            )
        raise typer.Exit(0)  # The dispatch handled everything for non-YouTube.

    is_automatic = (
        not provider_chosen(option=provider, env=None)
        and _settings.api_base is None
        and _settings.model is None
    )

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
        # The load itself belongs to the background build below (with the
        # ``_await_model`` spinner, Área 27): the old "49" eager block
        # passed the base URL as the model and then called a
        # ``load_model`` the clients never had — a silent no-op until
        # ``make_llm`` started ensuring the load, when it became a crash
        # on every cold server (user report, 2026-12-18).
        _run_max_chars = (
            _found.max_chars if max_chars is None else max_chars
        )
    else:
        _llm_model = _settings.model  # For the LLM start (own variable).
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
            """Paints the terminal from the pipeline events.

            Área 27 (2026-12-18): the screen and the ``-o`` files share
            one format — ``render.layout()`` is the source of truth
            (``section_header``/``metadata_line``), section headers are
            padded to the terminal width, question answers are indented,
            and exactly one blank line separates the sections.
            """

            def __init__(self, writer: Callable[[str], None], width: int) -> None:
                self._writer = writer
                self._width = width
                self._questions_asked = 0
                self._analysis_done = False
                self._content: object | None = None
                # Blank-line bookkeeping (Área 27): ``_ended_nl`` says
                # whether the output so far ends with a newline — a
                # ``print()`` after an open line only closes it, so
                # ``_ensure_blank`` prints one or two.
                self._ended_nl = True
                self._in_answer = False
                self._answer_started = False
                # Timing values collected by on_stage_end.
                self.elapsed_fetch = 0.0
                self.elapsed_summary = 0.0
                self.elapsed_keypoints = 0.0
                self.elapsed_questions = 0.0
                self.analysis_elapsed = 0.0
                self.elapsed_chapters = 0.0
                # "part" + "condense" stages share one timing slot.
                self.elapsed_parts = 0.0

            def _ensure_blank(self) -> None:
                """Make exactly one blank line precede the next heading."""
                if not self._ended_nl:
                    print()  # closes the open line — no visible blank yet
                print()
                self._ended_nl = True

            def _heading(self, title: str) -> None:
                self._ensure_blank()
                console.print(
                    f"[bold]{render.section_header(title, self._width)}[/bold]"
                )
                self._ended_nl = True

            def handle_token(self, token: str) -> None:
                """Print one streamed token; question answers are indented.

                The first token of an answer carries the two-space indent
                and every newline is followed by one (Área 27), so the
                answer sits apart from its ``── Q:`` line.  Any other
                stream (summary, key points) passes through untouched.
                """
                if not token:
                    return
                if self._in_answer:
                    if not self._answer_started:
                        token = "  " + token
                        self._answer_started = True
                    if "\n" in token:
                        token = token.replace("\n", "\n  ")
                self._writer(token)
                self._ended_nl = token.endswith("\n")

            def end(self) -> None:
                """Close the output: terminate the last line if a stream
                left it open (no trailing blank line — Área 27)."""
                if not self._ended_nl:
                    print()

            def on_metadata(self, content: object) -> None:
                self._content = content
                # Debug: print model config and source info.
                if debug and llm:
                    print()  # blank line before debug header
                    _print_debug_info(llm, content)

                # Print metadata + title IMMEDIATELY (before any LLM
                # calls) — the same lines ``layout()`` renders for the
                # files (Área 27: one format for screen and ``-o``).
                print()  # blank line before content
                console.print(Text(render.sanitize(content.title), style="bold"))
                print(render.metadata_line(content))
                self._ended_nl = True

            def on_transcript(self, transcript: object | None) -> None:
                # The transcript stats line — layout()'s header block.
                if transcript is not None:
                    console.print(
                        f"[dim]Transcript: {transcript.word_count} words "
                        f"({render.sanitize(transcript.language)})[/dim]"
                    )
                    self._ended_nl = True
                # Display transcript text when requested (before LLM calls).
                if include_transcript and transcript:
                    self._ensure_blank()
                    console.print(
                        "[bold]"
                        + render.section_header("Transcript", self._width)
                        + "[/bold]"
                    )
                    print(render.sanitize(transcript.text))
                    self._ended_nl = True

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
                # is shown literally.  The section starts with a blank
                # line: when the output does not end with one, skip it and
                # ensure a real blank line (Área 27).  Pass the video so
                # each chapter title line gets a link.
                lines = render.chapter_section(
                    chapters, content=self._content, width=self._width)
                if (lines and not lines[0].text and not lines[0].style
                        and not self._ended_nl):
                    self._ensure_blank()
                    lines = lines[1:]
                for line in lines:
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
                    self._ended_nl = True

            def on_stage_start(self, stage: str, detail: tuple[int, str] | None) -> None:
                # A stderr progress line shares the terminal with stdout:
                # when a stdout line is still open, close it first — the
                # progress line then starts on its own line, and the
                # blank-line bookkeeping stays in sync with the screen
                # (pty finding, Área 27, 2026-12-18: the stderr newline
                # closed the line the flag still counted as open, and the
                # next heading printed a second blank line).
                if (detail is not None and stage in
                        ("part", "condense", "chapters", "chapter")
                        and not self._ended_nl):
                    print()
                    self._ended_nl = True
                _print_part_progress(stage, detail)
                if stage == "summary":
                    self._heading("Summary")
                elif stage == "keypoints":
                    self._heading("Key points")
                elif stage == "question":
                    if not self._questions_asked:
                        self._heading("Questions")
                    self._questions_asked += 1
                    # Print the Q line BEFORE the LLM call so it appears
                    # before the streaming answer (handle_token prints the
                    # tokens live, indented).
                    if detail:
                        self._ensure_blank()
                        print(f"  ── Q: {render.sanitize(str(detail[1]))}")
                        self._ended_nl = True
                        self._ensure_blank()
                        self._in_answer = True
                        self._answer_started = False
                # "chapters": chapter_section brings its own leading blank
                # line (on_chapters skips it when one already exists).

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

                # Área 27: no forced blank lines at stage ends — every
                # heading ensures its own single blank line (``_heading``)
                # and ``end()`` closes the last line after the run.
                if stage == "question":
                    self._in_answer = False

                # Analysis (non-streaming, printed as parsed JSON).
                if stage == "analysis" and result and not self._analysis_done:
                    self._ensure_blank()
                    _print_analysis(
                        result if isinstance(result, dict) else {},
                        self._width,
                    )
                    self._analysis_done = True

        printer = _Tprinter(on_token, console.width)
        # Keep reference to video for transcript callback.
        _video_ref: object | None = None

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
                on_model_wait=lambda: _await_model(llm),
                questions=raw_questions,
                analysis_dimensions=analysis_dimensions,
                on_llm_token=printer.handle_token,
                on_metadata=printer.on_metadata,
                on_transcript=printer.on_transcript,
                on_stage_start=printer.on_stage_start,
                on_stage_end=printer.on_stage_end,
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

        # Close the streamed output (one terminating newline when the last
        # reply left the line open — Área 27).
        printer.end()

        # The build has finished: refresh the (full, resolved) model
        # name from the real config for the timing footer / save.
        model_name = resolved_model(llm, model_name)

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

        # ── Chat REPL after a successful run (--chat, task 13) ────
        # In memory, with the session the run used: the CLI is ephemeral
        # (plano-cli-efemero) — nothing is read or written anywhere.
        if chat and not no_llm and sys.stdin.isatty():
            # A fetch-only run (``-s ""``) made no LLM call, so the model
            # may still be loading — show the spinner instead of letting
            # the first question block in silence.
            llm = _await_model(llm)
            _run_repl(
                report,
                llm,
                provider=_settings.provider,
                model=model_name,
                api_base=_settings.api_base,
                api_key=_settings.api_key,
                think=think,
                max_tokens=max_tokens,
                timeout=timeout,
                output_language=lang_full or "English",
            )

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
            on_model_wait=lambda: _await_model(llm),
            on_llm_start=_on_llm_start,
            on_stage_start=_print_part_progress,
            max_chars=_run_max_chars,
            on_notice=lambda msg: Console(file=sys.stderr).print(
                msg, style="dim", markup=False
            ),
            questions=raw_questions,
            analysis_dimensions=analysis_dimensions,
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
    # from the real config (for the timing footer / save).
    model_name = resolved_model(llm, model_name)

    # Render, show and save the finished report.
    _show_finished_report(
        report,
        fmt=fmt,
        sections=sections_tuple,
        include_transcript=include_transcript,
        save=save,
    )

    # ── Chat REPL after a successful run (--chat, task 13) ────
    # In memory, with the session the run used: the CLI is ephemeral
    # (plano-cli-efemero) — nothing is read or written anywhere.
    # --no-llm: no session was built; the run stands, no REPL.
    if chat and not no_llm and sys.stdin.isatty():
        # A fetch-only run (``-s ""``) made no LLM call — show the
        # spinner instead of letting the first question block silently.
        llm = _await_model(llm)
        _run_repl(
            report,
            llm,
            provider=_settings.provider,
            model=model_name,
            api_base=_settings.api_base,
            api_key=_settings.api_key,
            think=think,
            max_tokens=max_tokens,
            timeout=timeout,
            output_language=lang_full or "English",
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
        raise  # click turns Exit into SystemExit — let it through
    except Exception as exc:
        if "--debug" in argv:
            raise  # --debug asks for the full traceback
        console.print(f"[red]Unexpected error: {_safe(exc)}[/red]")
        # ``SystemExit``, not ``typer.Exit``: raised here — outside any
        # click command — an Exit escapes as a raw traceback (user
        # report, 2026-12-18: the cold-model crash printed two chained
        # tracebacks after the message).
        raise SystemExit(1)


if __name__ == "__main__":
    entrypoint()
