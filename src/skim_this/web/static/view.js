// 32g — the summary page's state and blocks, as plain data (no DOM).
//
// Turns a run's events into a list of plain blocks ({kind, text, href?}) that
// app.js (32h) draws with createElement and textContent.  No DOM, no network,
// no timers: the whole logic lives here so it can be tested from Python with
// node, fed with the real events.  Exactly one global: SkimView.
(() => {
  "use strict";

  // ── Formatters (the same strings as render.format_timestamp / format_length) ──

  function pad(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function formatTime(seconds) {
    const total = Math.trunc(Number(seconds) || 0);
    const m = Math.floor(total / 60);
    const s = total % 60;
    if (m >= 60) return `${Math.floor(m / 60)}:${pad(m % 60)}:${pad(s)}`;
    return `${pad(m)}:${pad(s)}`;
  }

  function formatLength(seconds) {
    const total = Math.trunc(Number(seconds) || 0);
    return `${Math.floor(total / 60)}m${pad(total % 60)}`;
  }

  // Format a number: 1 000 000 000 → "1.8B", 1 500 000 → "1.5M", etc.
  function formatCount(n) {
    const num = Number(n) || 0;
    if (num >= 1e9) return (num / 1e9).toFixed(1).replace(/\.0$/, "") + "B";
    if (num >= 1e6) return (num / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
    if (num >= 1e3) return (num / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
    return String(num);
  }

  // YYYY-MM-DD HH:MM from Unix seconds, local time
  function historyDate(createdAt) {
    if (typeof createdAt !== "number") return null;
    const d = new Date(createdAt * 1000);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
      `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  // 3 lines: title on line 1, tags (author, model, source, sections) on line 2,
  // date/time (local time) on line 3 — empty lines are skipped.
  // Section initials: s=summary, k=keypoints, c=chapters, q=questions, a=analysis.
  const SECTION_LETTERS = {
    summary: "s", keypoints: "k", chapters: "c",
    questions: "q", analysis: "a",
  };

  function entryText(entry) {
    const parts = [];
    parts.push(entry.title || "");
    if (entry.channel) parts.push(entry.channel);
    // Chat source tag.
    if (entry.source === "chat") {
      parts.push("Chat");
    }
    if (entry.model) parts.push(entry.model);
    const key = entry.key || "";
    const colonIdx = key.indexOf(":");
    if (colonIdx > 0) {
      const kind = key.slice(0, colonIdx).toUpperCase();
      if (kind && kind !== "YOUTUBE" && kind !== "CHAT") parts.push("source: " + kind);
    }
    const date = historyDate(entry.created_at);
    if (date) parts.push(date);
    return parts.join(" · ");
  }

  // ── 51-03: a small markdown reader for LLM answers (plain data, no DOM) ──
  //
  // The Q&A answers and the follow-up chat come from the LLM with markdown,
  // but the page can only build elements (the HTML-string APIs are off the
  // table).  markdownLines turns the text into lines of segments
  // ({text, bold, italic, href}); app.js builds <b>, <i> and <a> from them,
  // so the LLM's text is data to elements, never markup: no tag it writes can
  // do anything.
  //
  // What it knows: **bold**, *italic*, ***bold italic***, [text](url) — and a
  // leading list marker (•, -, *), which becomes one visible "• " bullet.
  // Anything else, including unmatched stars, stays literal.

  function isMdSpace(c) {
    return c === " " || c === "\t";
  }

  // Safe link: the LLM is local, but a javascript: url would be an easy win
  // for a prompt-injected transcript — only plain web/mail links become links.
  function isSafeHref(url) {
    return /^https?:\/\//i.test(url) || /^mailto:/i.test(url);
  }

  // One line of text → its inline segments (appends to out).
  function parseInline(s, out) {
    let i = 0;
    let plain = "";
    const flush = () => {
      if (plain) {
        out.push({ text: plain, bold: false, italic: false, href: null });
        plain = "";
      }
    };
    while (i < s.length) {
      const c = s.charAt(i);
      if (c === "*") {
        let n = 1;
        while (n < 3 && i + n < s.length && s.charAt(i + n) === "*") n++;
        if (n >= 2) {
          // **bold** / ***bold italic*** — the closing run must end the word.
          const marker = "*".repeat(n);
          let close = s.indexOf(marker, i + n);
          while (close !== -1 && s.charAt(close + n) !== "" && !isMdSpace(s.charAt(close + n))
                 && s.charAt(close + n) !== ")" && s.charAt(close + n) !== "."
                 && s.charAt(close + n) !== "," && s.charAt(close + n) !== "!"
                 && s.charAt(close + n) !== ";") {
            close = s.indexOf(marker, close + 1);
          }
          if (close !== -1 && s.slice(i + n, close).trim()) {
            flush();
            const inner = [];
            parseInline(s.slice(i + n, close), inner);
            for (const seg of inner) {
              out.push({ text: seg.text, bold: true || seg.bold, italic: n === 3 || seg.italic, href: seg.href });
            }
            i = close + n;
            continue;
          }
        } else {
          // *italic* — the opener needs text right after it; the closer is a
          // lone star that ends the word (not part of a pair, no space before).
          const before = i === 0 ? " " : s.charAt(i - 1);
          const after = i + 1 < s.length ? s.charAt(i + 1) : "";
          let close = -1;
          if (isMdSpace(before) && after !== "" && !isMdSpace(after)) {
            for (let j = i + 1; j < s.length; j++) {
              const jBefore = s.charAt(j - 1);
              const jAfter = s.charAt(j + 1);
              if (s.charAt(j) !== "*" || jBefore === "*" || isMdSpace(jBefore)) continue;
              if (jAfter !== "" && !isMdSpace(jAfter) && !".:;!?)".includes(jAfter)) continue;
              close = j;
              break;
            }
          }
          if (close !== -1) {
            flush();
            const inner = [];
            parseInline(s.slice(i + 1, close), inner);
            for (const seg of inner) {
              out.push({ text: seg.text, bold: seg.bold, italic: true || seg.italic, href: seg.href });
            }
            i = close + 1;
            continue;
          }
          if (isMdSpace(before) && after === "") {
            // A lone star left at the end of the line, where a bullet was: drop it.
            // ("a * b" keeps its star: it has text after it.)
            i += 1;
            continue;
          }
        }
        plain += c;  // an asterisk that is no marker stays
        i++;
        continue;
      }
      if (c === "[" && i + 1 < s.length && s.charAt(i + 1) !== "]") {
        const close = s.indexOf("]", i + 1);
        if (close !== -1 && s.charAt(close + 1) === "(") {
          const urlStart = close + 2;
          const urlEnd = s.indexOf(")", urlStart);
          if (urlEnd !== -1 && urlEnd > urlStart) {
            const label = s.slice(i + 1, close);
            const url = s.slice(urlStart, urlEnd).trim();
            if (label && isSafeHref(url)) {
              flush();
              out.push({ text: label, bold: false, italic: false, href: url });
              i = urlEnd + 1;
              continue;
            }
          }
        }
        plain += c;  // a bracket that is no link stays
        i++;
        continue;
      }
      plain += c;
      i++;
    }
    flush();
  }

  // The whole answer → lines of segments (a leading list marker becomes "• ").
  function markdownLines(text) {
    const lines = [];
    const raw = String(text).split("\n");
    for (let li = 0; li < raw.length; li++) {
      let line = raw[li].replace(/\s+$/, "");
      const marker = line.match(/^(?:•|[-*])\s+/);
      if (marker) line = line.slice(marker[0].length);
      const segs = [];
      if (marker) segs.push({ text: "• ", bold: false, italic: false, href: null });
      parseInline(line, segs);
      lines.push(segs);
    }
    return lines;
  }

  // ── State (plain object; reduce never changes its input) ──

  function initial() {
    return {
      content: null,        // the metadata event (else the done report's content)
      history: null,      // {model, createdAt}
      cache: [],          // cache kinds, once each, in order
      summary: "",        // the summary tokens joined
      keypoints: "",      // the keypoints tokens joined
      questions: [],      // {question, text} per question started
      chapters: null,     // the chapters event's chapters
      notices: [],        // notice texts, in order
      stage: null,        // the last stage_start: {stage, index, total, question}
      terminal: null,     // {type: done|error|cancelled, ...}
      report: null,       // the done report
      chatMessages: [],   // [{role: "user"|"assistant", text}] chat bubbles
      chatActive: false,  // true while a chat job is running
    };
  }

  function reduce(state, event) {
    if (!event || typeof event !== "object") return state;
    switch (event.type) {
      case "metadata":
        return { ...state, content: event };
      case "transcript":
        return { ...state, transcript: event };
      case "history":
        return { ...state, history: { model: event.model, createdAt: event.created_at } };
      case "cache":
        return state.cache.includes(event.kind)
          ? state
          : { ...state, cache: state.cache.concat(event.kind) };
      case "stage_start": {
        let questions = state.questions;
        if (event.stage === "question") {
          questions = questions.concat({ question: event.question ?? "", text: "" });
        }
        return {
          ...state,
          stage: { stage: event.stage, index: event.index, total: event.total, question: event.question },
          questions,
        };
      }
      case "token": {
        if (event.stage === "summary") {
          return { ...state, summary: state.summary + event.text };
        }
        if (event.stage === "keypoints") {
          return { ...state, keypoints: state.keypoints + event.text };
        }
        if (event.stage === "question" && state.questions.length) {
          const questions = state.questions.slice();
          questions[questions.length - 1] = { ...questions[questions.length - 1], text: questions[questions.length - 1].text + event.text };
          return { ...state, questions };
        }
        if (event.stage === "chat") {
          const msgs = state.chatMessages.slice();
          if (msgs.length) {
            const last = msgs[msgs.length - 1];
            if (last.role === "assistant") {
              msgs[msgs.length - 1] = { ...last, text: last.text + event.text };
            }
          }
          return { ...state, chatMessages: msgs, chatActive: true };
        }
        return state; // tokens of any other stage are not shown
      }
      case "chapters":
        return { ...state, chapters: event.chapters, questions: [] };
      case "notice":
        return { ...state, notices: state.notices.concat(event.text) };
      case "done": {
        // Merge the report's translated title into the content so the
        // header can show "Title: …" above the channel line.  Only when
        // the content is already set (a metadata event ran); for a pure
        // history hit state.content stays null and the fallback in
        // blocks() reads report.content directly.
        const mergedContent = state.content !== null && event.report && event.report.content
          ? { ...state.content, translated_title: event.report.content.translated_title || null }
          : state.content;
        return {
          ...state,
          terminal: { type: "done", model: event.model, cancelled: event.cancelled === true },
          report: event.report,
          content: mergedContent,
          pace: event.pace ?? null,
          chatMessages: [],  // clear interim messages; reportSections reads from report
          chatActive: false,
        };
      }
      case "error":
        return { ...state, terminal: { type: "error", message: event.message } };
      case "cancelled":
        return { ...state, terminal: { type: "cancelled" } };
      case "chat_token": {
        // Streaming token from a chat follow-up answer.
        // Accumulate on the partial assistant placeholder (created by sendChat).
        const msgs = state.chatMessages.slice();
        const last = msgs.length ? msgs[msgs.length - 1] : null;
        if (last && last.role === "assistant" && last._partial !== undefined) {
          msgs[msgs.length - 1] = { ...msgs[msgs.length - 1], text: (msgs[msgs.length - 1].text || "") + event.text };
        }
        return { ...state, chatMessages: msgs };
      }
      case "chat_done": {
        // Terminal event for a chat answer.
        const msgs = state.chatMessages.slice();
        // If there's a partial placeholder, update it with the final answer.
        if (msgs.length && msgs[msgs.length - 1]._partial !== undefined) {
          msgs[msgs.length - 1] = { role: "assistant", text: event.answer };
        } else {
          // No partial — add a complete pair (standalone chat_done, e.g. from history replay).
          const userText = (event.question && String(event.question).trim()) || "Question?";
          msgs.push({ role: "user", text: userText });
          msgs.push({ role: "assistant", text: event.answer });
        }
        return { ...state, chatMessages: msgs, chatActive: false };
      }
      default:
        return state; // unknown type: the same state back
    }
  }

  function finished(state) {
    return state.terminal !== null;
  }

  // ── Blocks ──

  // an href only from a url field that starts with https://
  function block(kind, text, url) {
    const b = { kind, text: String(text) };
    if (typeof url === "string" && url.startsWith("https://")) b.href = url;
    return b;
  }

  // Extract the channel ID from a YouTube URL or channel name.
  function extractChannelId(video) {
    const url = video.url || "";
    // Handle /channel/ID format
    const m1 = url.match(/\/channel\/([A-Za-z0-9_-]{10,})/);
    if (m1) return m1[1];
    // Handle /c/ or /@ handle format — not directly convertible, skip
    // Handle user parameter
    const m2 = url.match(/[?&]user=([^&]+)/);
    if (m2) return m2[1];
    return null;
  }

  function videoBlocks(video, cache, transcript) {
    if (!video || video.title === null || video.title === undefined) return [];
    // When there's a thumbnail_url, the header card handles all metadata:
    // image (left) + info panel (right) with channel, stats, resolution, date, transcript link, cache.
    // No separate blocks — avoids bleeding below the image.
    // When there's no thumbnail, emit individual blocks (URL, channel, stats, etc.)
    // as a vertical list.
    const result = [block("title", video.title, video.url)];

    if (video.thumbnail_url) {
      // Header card (spliced at index 1) carries all the data for app.js to
      // render inside the info panel.  No separate blocks — avoids bleeding
      // below image.  The meta line carries only the channel: the duration
      // has its own "Duration: …" line (user, 2026-12-06).  The chapter
      // count is NOT in the meta line: app.js renders it as its own plain
      // line above the transcript link (user, 2026-12-02).
      const oldMetaParts = [];
      if (video.channel) oldMetaParts.push(video.channel);
      result.splice(1, 0, {
        kind: "header",
        video_url: video.url || "",
        image: video.thumbnail_url,
        text: video.channel || "",
        meta_line: oldMetaParts.join(" · "),
        duration: video.duration !== null && video.duration !== undefined ? formatLength(video.duration) : null,
        translated_title: video.translated_title || null,
        resolution: video.resolution,
        view_count: video.view_count,
        like_count: video.like_count,
        comment_count: video.comment_count,
        upload_date: video.upload_date,
        transcript_language: transcript ? transcript.language : undefined,
        transcript_lines: transcript ? transcript.lines : undefined,
        transcript_text: transcript ? transcript.text : undefined,
        transcript_word_count: transcript ? transcript.word_count : undefined,
        chapters: video.chapters ? video.chapters : undefined,
        description: video.description || undefined,
        cache: cache && cache.length ? cache : undefined,
      });
    } else {
      // No thumbnail: emit the channel line (the duration has its own
      // "Duration: …" line — user, 2026-12-06; the chapter count lives in
      // the header card's own line, app.js) + individual blocks below it.
      const oldMetaParts = [];
      if (video.channel) oldMetaParts.push(video.channel);
      result.push({ kind: "meta", text: oldMetaParts.join(" · ") });
      if (video.duration !== null && video.duration !== undefined) {
        result.push(block("meta", "Duration: " + formatLength(video.duration)));
      }
      // Individual blocks for URL, channel, publish date, transcript, stats, resolution.
      if (video.url) {
        result.push(block("meta", video.url, video.url));
      }
      if (video.channel) {
        const channelId = extractChannelId(video);
        result.push(block("meta", video.channel, channelId ? "https://www.youtube.com/channel/" + channelId : "https://www.youtube.com/"));
      }
      if (video.upload_date) {
        const d = video.upload_date;
        result.push(block("meta", "Published: " + d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6, 8)));
      }
      if (transcript && transcript.language) {
        result.push(block("meta", "Transcript: available"));
      }
      if (typeof video.like_count === "number" && video.like_count) {
        result.push(block("meta", formatCount(video.like_count) + " likes"));
      }
      if (typeof video.view_count === "number" && video.view_count) {
        result.push(block("meta", formatCount(video.view_count) + " views"));
      }
      if (video.resolution) {
        result.push(block("meta", video.resolution));
      }
    }
    return result;
  }

  // The provenance line, in one place (user, 2026-12-05: "From the history"
  // must say WHETHER only the YouTube data came from a store or the whole LLM
  // report was retrieved): the history line names the stored report (model,
  // date) and says the LLM did not run; the cache line says "YouTube data
  // from cache", so the two can never be read as the same thing.
  function provenanceText(h) {
    if (!h) return "";
    const parts = ["Report from history"];
    if (h.model) parts.push(h.model);
    const date = historyDate(h.createdAt);
    if (date) parts.push(date);
    return parts.join(" · ") + " — stored LLM report retrieved, no new run";
  }

  function sourceBlocks(state) {
    const out = [];
    const h = state.history;
    const content = state.content !== null ? state.content : state.report ? state.report.content : null;
    const hasThumb = !!(content && content.thumbnail_url);
    // With a thumbnail the header card carries the provenance next to the
    // image (app.js), so the standalone line is only for the no-thumbnail
    // layout — no second copy of the same words under the card.
    if (h && !hasThumb) {
      out.push({ kind: "source", text: provenanceText(h) });
    }
    // When there's no video with thumbnail (no header card), show cache info
    // as a source line.
    if (hasThumb) {
      return out; // cache already in header block
    }
    if (state.cache.length) {
      out.push({ kind: "source", text: "YouTube data from cache: " + state.cache.join(", ") });
    }
    return out;
  }

  function chaptersHeading(chapters) {
    const allDetected = chapters.length > 0 && chapters.every((c) => c.source === "detected");
    return allDetected ? "Sections (detected)" : "Chapters";
  }

  function chapterBlocks(chapters) {
    const out = [];
    for (const c of chapters) {
      out.push(block("chapter", `${formatTime(c.start)} ${c.title}`, c.url));
      if (c.summary) out.push({ kind: "text", text: String(c.summary) });
    }
    return out;
  }

  // Split a key-points stream into items, line by line, same rule as
  // tasks/keypoints.parse:  a line starting with •, - or * starts an item;
  // a non-marker line continues the current item; empty lines are skipped;
  // an empty (after trim) item is not emitted yet.
  function parseKeyPoints(text) {
    const items = [];
    let current = "";
    for (const raw of text.split("\n")) {
      const line = raw.trimStart();
      const m = line.match(/^[•\-*]/);
      if (m) {
        // emit previous unmarked (pre-marker) text as its own item
        const pre = current.trim();
        if (pre.length) items.push(pre);
        current = line.substring(1).trimStart();
      } else {
        const trimmed = line.trim();
        if (trimmed.length) {
          current = current + (current.length ? " " + trimmed : trimmed);
        }
        // empty line: skip
      }
    }
    // finalize: emit remaining content if any
    const final = current.trim();
    if (final.length) items.push(final);
    return items;
  }

  // the sections while running: from the tokens and the chapters event
  function runningSections(state) {
    const out = [];
    if (state.summary) out.push({ kind: "heading", text: "Summary" }, { kind: "text", text: state.summary });
    if (state.keypoints) {
      const items = parseKeyPoints(state.keypoints);
      out.push({ kind: "heading", text: "Key points" });
      for (const item of items) {
        out.push({ kind: "item", text: item });
      }
    }
    // Defer partial questions until chapters arrive (chapters render first,
    // then questions).  When chapters is still null and the active stage
    // has already passed the summary/keypoints boundary, stop there (the
    // header pill shows the running stage) instead of partial question
    // content (avoids visual reordering).
    const stagesBeforeQuestions = ["fetch", "part", "condense", "summary",
      "keypoints", "combined", "chapters", "chapter"];
    const inOrPastQuestions = state.stage && !stagesBeforeQuestions.includes(state.stage.stage);

    if (state.chapters && state.chapters.length) {
      out.push({ kind: "heading", text: chaptersHeading(state.chapters) });
      out.push(...chapterBlocks(state.chapters));
    }
    if (state.questions.length) {
      // When chapters haven't arrived yet and we're past the question
      // boundary, defer: no partial questions (the pill shows the stage).
      if (!state.chapters && inOrPastQuestions) {
        endBlocks(state, out);
        return out;
      }
      out.push({ kind: "heading", text: "Questions" });
      for (const q of state.questions) {
        out.push({ kind: "question", text: String(q.question) });
        if (q.text) out.push({ kind: "text", text: String(q.text) });
      }
    }
    // Chat messages (follow-up questions after a report is complete).
    if (state.chatMessages.length) {
      out.push({ kind: "heading", text: "Follow-ups" });
      for (const m of state.chatMessages) {
        if (m.role === "user") {
          out.push({ kind: "chat-user", text: String(m.text) });
        } else {
          out.push({ kind: "chat-assistant", text: String(m.text) });
        }
      }
    }
    return out;
  }

  // Build the analysis block from report.analysis: one card per dimension
  function analysisBlock(state) {
    const a = (state.report && state.report.analysis) || null;
    if (!a) return null;
    const STEP_NAMES = ["very casual", "casual", "neutral", "formal", "academic"];
    const ENDS = ["\u22121 negative", "0 neutral", "+1 positive"];
    const DIMENSIONS = ["sentiment", "tone", "rhythm"];
    const dimensions = [];

    // Chips helper: collect text items that are not blank
    function chipsOf(arr) {
      const out = [];
      if (!Array.isArray(arr)) return out;
      for (let i = 0; i < arr.length; i++) {
        const t = arr[i];
        if (typeof t === "string") {
          const s = t.trim();
          if (s.length) out.push(s);
        }
      }
      return out;
    }

    for (const key of DIMENSIONS) {
      const dim = a[key];
      const name = key.charAt(0).toUpperCase() + key.slice(1);
      let summary = null;
      let text = "";
      let chips = [];
      let sentimentScale = null;
      let formalityScale = null;

      // undefined: key not in the object, skip entirely
      if (dim === undefined) continue;
      // explicitly null: "Not available."
      if (dim === null || typeof dim !== "object") {
        dimensions.push({ name: name, summary: "Not available.", text: "", chips: [], sentiment: null, formality: null });
        continue;
      }

      // ── Sentiment: reads overall, label, notes (nothing else) ──
      if (key === "sentiment") {
        if (dim.overall !== undefined) {
          const o = dim.overall;
          if (typeof o === "number" && !isNaN(o) && isFinite(o) && typeof o !== "boolean") {
            if (o >= -1 && o <= 1) {
              const position = Math.round((o + 1) / 2 * 1000) / 10;
              const label_at = Math.max(12, Math.min(88, position));
              const label = dim.label ? dim.label + ", " + o.toFixed(2) : o.toFixed(2);
              sentimentScale = { position: position, label_at: label_at, label: label, ends: ENDS };
              summary = "";  // scale shows the label, summary stays empty
            }
          }
        }
        if (dim.notes) {
          text = String(dim.notes).trim();
        }
      }

      // ── Tone: reads formality, register, confidence, features (nothing else) ──
      if (key === "tone") {
        const registerParts = (d) => {
          const parts = [];
          if (d.register) parts.push(d.register);
          if (typeof d.confidence === "number" && !isNaN(d.confidence) && isFinite(d.confidence)) {
            parts.push("confidence " + d.confidence.toFixed(2));
          }
          return parts;
        };
        if (dim.formality !== undefined) {
          const idx = STEP_NAMES.indexOf(dim.formality);
          if (idx !== -1) {
            formalityScale = { steps: STEP_NAMES, current: idx };
            summary = registerParts(dim).length ? registerParts(dim).join(" · ") : "";
          } else {
            summary = [dim.formality].concat(registerParts(dim)).join(" · ");
          }
        }
        // Tone summary fallback: when formality is undefined (no tone step data),
        // build summary from register and confidence (the tone-without-formality case)
        else {
          summary = registerParts(dim).length ? registerParts(dim).join(" · ") : "";
        }
        // Chips: Tone reads features (nothing else)
        if (dim.features) {
          chips = chipsOf(dim.features);
        }
      }

      // ── Rhythm: reads pacing, words_per_minute, rhetorical_devices (nothing else) ──
      if (key === "rhythm") {
        const rhythmParts = [];
        if (dim.pacing) rhythmParts.push(dim.pacing);
        if (typeof dim.words_per_minute === "number" && !isNaN(dim.words_per_minute) && isFinite(dim.words_per_minute)) {
          rhythmParts.push(Math.round(dim.words_per_minute) + " wpm");
        }
        summary = rhythmParts.length ? rhythmParts.join(" · ") : "";
        // Chips: Rhythm reads rhetorical_devices (nothing else)
        if (dim.rhetorical_devices) {
          chips = chipsOf(dim.rhetorical_devices);
        }
      }

      // Label fallback: summary is "" or null after processing; use label text
      if ((summary === "" || summary === null) && dim.label && !sentimentScale) {
        summary = dim.label;
      }

      // A dimension with nothing to show has no card (summary must be truthy, or have content)
      if (!summary && !text && !chips.length && !sentimentScale && !formalityScale) continue;

      dimensions.push({ name: name, summary: summary, text: text, chips: chips, sentiment: sentimentScale, formality: formalityScale });
    }

    if (!dimensions.length) return null;
    return {
      kind: "analysis",
      text: dimensions.map(function(d) { return d.name; }).join(" · "),
      dimensions: dimensions,
    };
  }

  // after done: the sections come only from the report (it replaces the tokens)
  function reportSections(state) {
    const out = [];
    const r = state.report;
    if (r.summary) out.push({ kind: "heading", text: "Summary" }, { kind: "text", text: String(r.summary) });
    if (r.keypoints && r.keypoints.length) {
      out.push({ kind: "heading", text: "Key points" });
      for (const k of r.keypoints) out.push({ kind: "item", text: String(k) });
    }
    if (r.chapters && r.chapters.length) {
      out.push({ kind: "heading", text: chaptersHeading(r.chapters) });
      out.push(...chapterBlocks(r.chapters));
    }
    if (r.questions && r.questions.length) {
      out.push({ kind: "heading", text: "Questions" });
      for (const q of r.questions) {
        out.push({ kind: "question", text: String(q.question) });
        if (q.answer) out.push({ kind: "text", text: String(q.answer) });
      }
    }
    const analysis = analysisBlock(state);
    const hasAnalysis = !!analysis;
    if (analysis) {
      out.push({ kind: "heading", text: "Analysis" });
      out.push(analysis);
    }
    // Add the pace block after Analysis when pace data exists
    // (if no analysis block but pace data, push the heading first, as before 47)
    const p = state.pace;
    if (p && p.bars && p.bars.length) {
      const marks = [];
      if (r.chapters) {
        for (const c of r.chapters) {
          if (c.start > 0) marks.push(c.start);
        }
      }
      const bars = p.bars.map((b) => ({
        ...b,
        label: formatTime(b.start) + '\u2013' + formatTime(b.end) + ' \u00b7 ' + b.wpm + ' wpm',
      }));
      const highest = Math.max(...p.bars.map((b) => b.wpm));
      const span = p.span;
      const axis = [0, span / 4, span / 2, (3 * span) / 4, span].map((s) => formatTime(s));
      const barWidth = Math.round(span / p.bars.length);
      const note = "Timeline of the video: one bar every " + barWidth + " s, as tall as the words per minute " +
        "spoken in it (highest " + highest + "). Dotted line: the average. Dashed lines: chapters. Solid line: " +
        "the moving average (each bar with the two on each side).";
      const scale = [highest + " wpm", Math.round(highest / 2) + "", "0"];
      const avgLabel = "avg " + p.average + " wpm";
      const trend = p.bars.map((bar, i) => {
        const weights = [1, 2, 3, 2, 1];
        const wSum = [1, 2, 3, 2, 1].reduce((a, w, j) => {
          const idx = i - 2 + j;
          return a + (idx >= 0 && idx < p.bars.length ? w : 0);
        }, 0);
        const total = [1, 2, 3, 2, 1].reduce((a, w, j) => {
          const idx = i - 2 + j;
          return a + (idx >= 0 && idx < p.bars.length ? w * p.bars[idx].wpm : 0);
        }, 0);
        return Math.round(total / wSum);
      });
      if (!hasAnalysis) {
        out.push({ kind: "heading", text: "Analysis" });
      }
      out.push({
        kind: "pace",
        text: "Speaking pace \u00b7 average " + p.average + " words per minute",
        span: span,
        bars: bars,
        marks: marks,
        highest: highest,
        axis: axis,
        note: note,
        average: p.average,
        scale: scale,
        avg_label: avgLabel,
        trend: trend,
      });
    }
    return out;
  }

  function stageLabel(stage) {
    const withCount = (base) =>
      stage.index !== null && stage.total !== null ? `${base} ${stage.index}/${stage.total}` : base;
    // "Requesting …" for stages that are a plain noun; the ones that already
    // read as an action keep their wording (user, 2026-12-02).
    const requesting = (base) => "Requesting " + base;
    switch (stage.stage) {
      case "fetch": return "Fetching the video";
      case "part": return requesting(withCount("Part"));
      case "condense": return withCount("Condensing");
      case "summary": return requesting("Summary");
      case "keypoints": return requesting("Key points");
      case "combined": return requesting("Summary and key points");
      case "chapters":
        // No i/n here: the event's index/total count the LLM request GROUPS,
        // not chapters (10 chapters in 1 group read as "1/1" — user, 2026-12-
        // 02).  The chapter count is in the header card, not the pill.
        return requesting("Chapters");
      case "chapter": return stage.index !== null && stage.total !== null
        ? requesting(`Chapter ${stage.index}/${stage.total}, again`)
        : requesting("Chapter");
      case "question": return stage.index !== null
        ? requesting(`Question ${stage.index}`) : requesting("Question");
      case "analysis": return requesting("Analysis");
      default: return requesting(String(stage.stage));
    }
  }

  function endBlocks(state, out) {
    const t = state.terminal;
    if (t) {
      if (t.type === "done") {
        if (t.cancelled) {
          // Stopped early: the report is partial (the sections gathered so far).
          out.push({ kind: "cancelled", text: t.model ? `Stopped · ${t.model}` : "Stopped" });
        } else {
          out.push({ kind: "done", text: t.model ? `Done · ${t.model}` : "Done" });
        }
      } else if (t.type === "error") {
        out.push({ kind: "error", text: String(t.message) });
      } else {
        out.push({ kind: "cancelled", text: "Stopped." });
      }
    }
    return out;
  }

  function blocks(state) {
    const content = state.content !== null ? state.content : state.report ? state.report.content : null;
    // Transcript from the early "transcript" event (structured data with lines),
    // or from the "done" event's report (plain text only).
    const transcript = (state.transcript && state.transcript.available ? state.transcript : null) ||
      (state.report ? state.report.transcript : null);
    const out = [
      ...videoBlocks(content, state.cache, transcript),
      ...sourceBlocks(state),
      ...(state.terminal && state.terminal.type === "done" ? reportSections(state) : runningSections(state)),
      ...state.notices.map((text) => ({ kind: "notice", text: String(text) })),
    ];
    // The running stage is not drawn in the content: the header pill shows
    // it (app.js, updateHeaderPending) instead of a chip in the report.
    return [...out, ...endBlocks(state, [])];
  }

  globalThis.SkimView = Object.freeze({
    initial,
    reduce,
    blocks,
    finished,
    stageLabel,  // the running-stage wording, shared with the header pill
    entryText,
    historyDate,
    provenanceText,
    formatTime,
    formatLength,
    formatCount,
    markdownLines,
  });
})();
