"""32e — the run's events as JSON-safe dicts, and the SSE wire format.

Pure (no I/O, no threads).  Every builder returns a dict with a ``"type"``:

- ``metadata(video)`` → ``{"type": "metadata", "video_id", "title", "channel",
  "duration", "url", "chapter_count", "chapters": a list of ``{"start", "end",
  "title"}``}``;
- ``transcript(t)`` → ``{"type": "transcript", "available": bool, "language":
  code or None, "text", "word_count", "lines": ``[start, text]`` pairs}``;
- ``cache(kind)`` → ``{"type": "cache", "kind": "metadata" | "transcript"}``;
- ``history(entry)`` → ``{"type": "history", "model", "created_at"}`` + the
  form fields ``"sections"``, ``"url"``, ``"lang"``, ``"size"``, ``"questions"``,
  ``"refresh"``, ``"think"``, ``"output_language"`` (``None``, ``[]`` or the
  defaults for an entry that lacks them);
- ``stage_start(stage, detail)`` / ``stage_end(stage, detail, elapsed)`` →
  ``{"type": "stage_start" | "stage_end", "stage", "index", "total", "question"}``
  (+ ``"elapsed"`` rounded to 2 decimals for the end): a ``(i, n)`` detail gives
  index and total; the question stage's ``(i, text)`` gives index and question;
  no detail gives ``None`` for the three;
- ``token(stage, text)`` → ``{"type": "token", "stage", "text"}``;
- ``chat_token(text)`` → ``{"type": "chat_token", "text"}``; (streaming tokens
  from a chat follow-up answer)
- ``chat_done(question, answer)`` → ``{"type": "chat_done", "question", "answer"}``;
  (terminal event for a chat answer);
- ``notice(text)`` → ``{"type": "notice", "text"}``;
- ``chapters(chapters, video)`` → ``{"type": "chapters", "chapters": [{"start",
  "end", "title", "summary", "source", "url"}]}`` with ``url = video.url_at(start)``;
- ``done(report, *, model, from_history, report_key=None, video_id=None,
   cancelled=False, lang=None)`` → ``{"type": "done", "report":
   report.to_dict(), "model", "from_history", "analysis_lines", "pace": when the report has analysis and a transcript with lines, a dict with "average", "span", and "bars" (one per window); otherwise null, "cancelled": True when the run was stopped early and the report is partial (the sections gathered so far), else False, "lang": the report's language code (None when unknown — 5d keys the analysis UI dictionary on it)}``;
- ``error(message)`` → ``{"type": "error", "message"}``; ``cancelled()`` →
  ``{"type": "cancelled"}``.  ``TERMINAL = ("done", "error", "cancelled", "chat_done")``.
- ``error_message(exc)``: what the CLI would say — ``TranscriptBlockedError`` →
  ``YouTube blocked the transcript request (IP rate-limited). Try again later.``;
  ``InvalidUrlError`` → ``Not a valid YouTube URL``; another ``YoutubeError`` →
  its message; ``NoServerFound`` → its message unchanged; ``LlmError`` →
  ``LLM request failed: <message>``; ``ValueError`` (e.g. a bad ``LLM_MAX_TOKENS``)
  → its message; anything else → ``Unexpected error: <message>``.
- ``sse(event_id, event) -> bytes``: ``id: <n>\\nevent: <type>\\ndata: <json>\\n\\n``
  (UTF-8; the JSON on one line); ``HEARTBEAT = b": ping\\n\\n"``.
"""

from __future__ import annotations

import json

from skim_this.api import (
    InvalidUrlError,
    LlmError,
    NoServerFound,
    NoTranscriptError,
    TranscriptBlockedError,
    VideoNotFoundError,
    VideoUnavailableError,
    YoutubeError,
)


def metadata(content: object) -> dict:
    return {
        "type": "metadata",
        "video_id": content.video_id,
        "title": content.title,
        "channel": content.channel,
        "duration": content.duration,
        "url": content.url,
        "chapter_count": len(content.chapters),
        # The transcript popup's chapter source as soon as the metadata
        # event fires: the YouTube chapters (the chapters event's chapters
        # replace them when it arrives; for a run whose sections don't
        # include chapters, these stay the only source).
        "chapters": [
            {"start": c.start, "end": c.end, "title": c.title}
            for c in content.chapters
        ],
        "thumbnail_url": getattr(content, "thumbnail_url", None),
        "translated_title": getattr(content, "translated_title", None),
        "description": content.description or None,
    }


def transcript(t: object | None) -> dict:
    if t is None:
        return {"type": "transcript", "available": False, "language": None}
    return {
        "type": "transcript",
        "available": True,
        "language": t.language,
        "text": t.text,
        "word_count": t.word_count,
        "lines": [[line.start, line.text] for line in t.lines],
    }


def cache(kind: str) -> dict:
    return {"type": "cache", "kind": kind}


def history(entry: object) -> dict:
    result: dict = {
        "type": "history",
        "model": entry.model,
        "created_at": entry.created_at,
    }
    # Form fields for re-populating the UI when a history item is selected.
    # Handle entries that may lack these attributes (old DB rows or test mocks).
    result["sections"] = list(getattr(entry, "sections", ()))
    result["url"] = getattr(entry, "url", None)
    result["lang"] = getattr(entry, "lang", None)
    result["size"] = getattr(entry, "size", None)
    questions = getattr(entry, "questions", ())
    result["questions"] = list(questions) if questions else []
    result["refresh"] = getattr(entry, "refresh", False)
    result["think"] = getattr(entry, "think", False)
    result["output_language"] = getattr(entry, "output_language", "English")
    result["source"] = getattr(entry, "source", "report")
    return result


def stage_start(stage: str, detail: object | None) -> dict:
    index: int | None = None
    total: int | None = None
    question: str | None = None
    if detail is not None:
        if isinstance(detail, tuple) and len(detail) == 2:
            if isinstance(detail[1], str):
                index, question = detail[0], detail[1]
            else:
                index, total = detail[0], detail[1]
    return {"type": "stage_start", "stage": stage, "index": index, "total": total, "question": question}


def stage_end(stage: str, detail: object | None, elapsed: float,
              result: object | None = None) -> dict:
    index: int | None = None
    total: int | None = None
    question: str | None = None
    if detail is not None:
        if isinstance(detail, tuple) and len(detail) == 2:
            if isinstance(detail[1], str):
                index, question = detail[0], detail[1]
            else:
                index, total = detail[0], detail[1]
    event = {
        "type": "stage_end",
        "stage": stage,
        "index": index,
        "total": total,
        "question": question,
        "elapsed": round(elapsed, 2),
    }
    # 2026-12-13 (Área 32 follow-up): the analysis result rides its
    # stage_end so the page draws the cards the moment the stage lands —
    # before the questions stream (only the analysis stage carries one).
    if result is not None:
        event["result"] = result
    return event


def token(stage: str, text: str) -> dict:
    return {"type": "token", "stage": stage, "text": text}


def chat_token(text: str) -> dict:
    """A streaming token from a chat (follow-up) answer."""
    return {"type": "chat_token", "text": text}


def chat_done(question: str, answer: str, chat_key: str | None = None) -> dict:
    """Terminal event for a chat answer: the user's question and the reply.

    When *chat_key* is provided (free-form chat that was saved to history),
    it is included so the page can link back to the history entry.
    """
    result: dict = {"type": "chat_done", "question": question, "answer": answer}
    if chat_key is not None:
        result["chat_key"] = chat_key
    return result


def notice(text: str) -> dict:
    return {"type": "notice", "text": text}


def translate_progress(index: int, total: int) -> dict:
    """Área 29: one translation chunk landed — the popup counts 1..total."""
    return {"type": "translate_progress", "index": index, "total": total}


def translate_done(translation: dict | None, *, source: str, what: str = "transcript") -> dict:
    """Área 29: the translation terminal event.

    *translation* is the transcript dict shape (``{"language", "word_count",
    "text", "lines"}``) or ``None`` (nothing stored — a same-language
    report asked anyway).  *source*: ``"youtube"`` (a translated track),
    ``"model"`` (the LLM), ``"stored"`` (already in the history row).  For
    ``what="description"`` (the description popup) *translation* is the
    ``{"language", "text"}`` shape; the popup filters the event on *what*.
    """
    return {"type": "translate_done", "translation": translation, "source": source, "what": what}


def chapters(chapters_list: list[object], content: object) -> dict:
    return {
        "type": "chapters",
        "chapters": [
            {
                "start": c.start,
                "end": c.end,
                "title": c.title,
                "summary": c.summary,
                "source": c.source,
                "translated_title": getattr(c, "translated_title", None),
                "url": content.url_at(c.start),
            }
            for c in chapters_list
        ],
    }


def done(report: object, *, model: str | None, from_history: bool,
         report_key: str | None = None, video_id: str | None = None,
         cancelled: bool = False, lang: str | None = None) -> dict:
    _alines: list[str] = []
    if hasattr(report, "analysis") and report.analysis:
        from skim_this.render import analysis_lines as _al
        _alines = _al(report.analysis)

    # Compute pace data when the report has analysis and a transcript with lines
    _pace = None
    if (hasattr(report, "analysis") and report.analysis and
            hasattr(report, "transcript") and report.transcript and
            report.transcript.lines):
        from skim_this.render import average_pace, speaking_pace
        _windows = speaking_pace(report.transcript.lines, report.content.duration)
        _pace = {
            "average": average_pace(report.transcript.lines, report.content.duration),
            "span": _windows[-1].end if _windows else 0,
            "bars": [
                {
                    "start": w.start,
                    "end": w.end,
                    "wpm": w.wpm,
                    "href": report.content.url_at(w.start),
                }
                for w in _windows
            ],
        }

    result: dict = {
        "type": "done",
        "report": report.to_dict(),
        "model": model,
        "from_history": from_history,
        "analysis_lines": _alines,
        "pace": _pace,
        "cancelled": cancelled,
        # 5d: the report's language code (what the form picked / what the
        # stored entry says) — the page's analysis UI dictionary keys on it.
        "lang": lang,
    }
    if report_key is not None:
        result["report_key"] = report_key
    if video_id is not None:
        result["video_id"] = video_id
    return result


def error(message: str) -> dict:
    return {"type": "error", "message": message}


def cancelled() -> dict:
    return {"type": "cancelled"}


TERMINAL: tuple[str, ...] = ("done", "error", "cancelled", "chat_done",
                             "translate_done")


def error_message(exc: BaseException) -> str:
    if isinstance(exc, TranscriptBlockedError):
        return "YouTube blocked the transcript request (IP rate-limited). Try again later."
    if isinstance(exc, InvalidUrlError):
        return "Not a valid YouTube URL"
    if isinstance(exc, YoutubeError):
        return str(exc)
    if isinstance(exc, NoServerFound):
        return str(exc)
    if isinstance(exc, LlmError):
        return f"LLM request failed: {exc}"
    if isinstance(exc, ValueError):
        return str(exc)
    return f"Unexpected error: {exc}"


def sse(event_id: int, event: dict) -> bytes:
    return (f"id: {event_id}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n").encode("utf-8")


HEARTBEAT: bytes = b": ping\n\n"
