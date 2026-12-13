"""Plain dataclasses shared across all modules."""

from __future__ import annotations

from dataclasses import dataclass, field

SOURCE_YOUTUBE = "youtube"
SOURCE_TEXT = "text"
SOURCE_FILE = "file"
SOURCE_WEBPAGE = "webpage"
SOURCE_CHAT = "chat"


@dataclass(frozen=True)
class TranscriptLine:
    """A single subtitle/caption line with its start time."""

    start: float
    text: str


@dataclass(frozen=True)
class Chapter:
    """One YouTube chapter (start, end, title), times in seconds."""

    start: float
    end: float
    title: str


@dataclass(frozen=True)
class ChapterSummary:
    """One LLM- or YouTube-derived chapter with its summary.

    ``source`` is ``"youtube"`` for YouTube-defined chapters or
    ``"detected"`` when chapters were produced by a transcript
    analysis step.  ``translated_title`` (plan item 6a) is the title in
    the report's output language when it differs from ``title``; it is
    ``None`` when there is no translation (same language, detected
    sections, or a single-chapter fallback).
    """

    start: float
    end: float
    title: str
    summary: str
    source: str
    translated_title: str | None = None

    @property
    def duration(self) -> float:
        """Length of the chapter in seconds."""
        return self.end - self.start


@dataclass(frozen=True)
class Transcript:
    """A transcript with a language tag and a list of lines."""

    language: str
    lines: list[TranscriptLine]

    @property
    def word_count(self) -> int:
        """Total word count across all lines."""
        return sum(len(line.text.split()) for line in self.lines)

    @property
    def text(self) -> str:
        """All lines joined as plain text (no timestamps)."""
        return " ".join(line.text for line in self.lines)


@dataclass(frozen=True)
class Content:
    """Metadata extracted from a YouTube URL."""

    url: str
    video_id: str
    title: str
    description: str
    channel: str
    duration: int  # seconds
    source_kind: str = SOURCE_YOUTUBE

    def url_at(self, seconds: float) -> str:
        """Return a YouTube link to the video at ``seconds`` (whole seconds, >= 0)."""
        n = max(0, int(seconds))
        return f"https://www.youtube.com/watch?v={self.video_id}&t={n}s"

    upload_date: str | None = None  # YYYYMMDD from YouTube, or None
    caption_tracks: dict[str, object] | None = field(
        default=None, repr=False, compare=False,
    )
    chapters: tuple[Chapter, ...] = ()
    thumbnail_url: str | None = None  # highest-res thumbnail URL (YouTube)
    resolution: str | None = None  # e.g. "4K (2160p)", "1080p (HD)", from yt-dlp max format height
    view_count: int | None = None  # YouTube views (from yt-dlp)
    like_count: int | None = None  # YouTube likes (from yt-dlp)
    comment_count: int | None = None  # YouTube comments (from yt-dlp)
    translated_title: str | None = None  # title translated via combined mode


@dataclass
class Report:
    """The final output container passed to the CLI renderer."""

    content: Content
    transcript: Transcript | None = None
    summary: str | None = None
    keypoints: list[str] | None = None
    questions: list[dict[str, str]] | None = None
    analysis: dict[str, object] | None = None
    chapters: list[ChapterSummary] | None = None
    conversation_history: list[dict[str, str]] | None = None
    # Rolling digest of the conversation the chat drops (Área 33, Fase D):
    # {"text": str, "covered": int} — internal, never rendered.
    chat_digest: dict[str, object] | None = None
    # The transcript translation (Área 29): fetched on demand (a YouTube
    # track or the model), stored so a reopened report has it.
    translation: "Transcript | None" = None
    # The description translation (Área 29): the model translates the video
    # description into the report's language (one call — a description has no
    # tracks), stored so a reopened report has it.  The popup shows the
    # original / the translation / both side by side, like the transcript.
    description_translation: str | None = None

    def to_dict(self) -> dict:
        """Stable dict shape for JSON output."""
        result: dict = {
            "content": {
                "url": self.content.url,
                "video_id": self.content.video_id,
                "title": self.content.title,
                "description": self.content.description,
                "channel": self.content.channel,
                "duration": self.content.duration,
                "upload_date": self.content.upload_date,
                "thumbnail_url": self.content.thumbnail_url,
                "source_kind": self.content.source_kind,
                "translated_title": self.content.translated_title,
            },
        }
        if self.transcript is not None:
            result["transcript"] = {
                "language": self.transcript.language,
                "word_count": self.transcript.word_count,
                "text": self.transcript.text,
                "lines": [[line.start, line.text] for line in self.transcript.lines],
            }
        else:
            result["transcript"] = None
        if self.translation is not None:
            result["translation"] = {
                "language": self.translation.language,
                "word_count": self.translation.word_count,
                "text": self.translation.text,
                "lines": [[line.start, line.text] for line in self.translation.lines],
            }
        else:
            result["translation"] = None
        result["description_translation"] = self.description_translation
        result["summary"] = self.summary
        result["keypoints"] = self.keypoints
        result["questions"] = self.questions
        result["analysis"] = self.analysis
        if self.chapters is not None:
            result["chapters"] = [
                {
                    "start": c.start,
                    "end": c.end,
                    "duration": c.duration,
                    "title": c.title,
                    "summary": c.summary,
                    "source": c.source,
                    "translated_title": c.translated_title,
                    "url": self.content.url_at(c.start),
                }
                for c in self.chapters
            ]
        result["conversation_history"] = self.conversation_history
        return result
