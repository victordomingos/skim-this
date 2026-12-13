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
        out.push({ text: plain, bold: false, italic: false, strike: false, code: false, href: null });
        plain = "";
      }
    };
    while (i < s.length) {
      const c = s.charAt(i);
      // 31 (prototype): inline code — the content is literal, no nesting.
      if (c === "`") {
        const close = s.indexOf("`", i + 1);
        if (close !== -1 && close > i + 1) {
          flush();
          out.push({ text: s.slice(i + 1, close), bold: false, italic: false,
                     strike: false, code: true, href: null });
          i = close + 1;
          continue;
        }
        plain += c;
        i++;
        continue;
      }
      // 31 (prototype): strikethrough ~~text~~.
      if (c === "~" && s.charAt(i + 1) === "~") {
        const close = s.indexOf("~~", i + 2);
        if (close !== -1 && s.slice(i + 2, close).trim()) {
          flush();
          const inner = [];
          parseInline(s.slice(i + 2, close), inner);
          for (const seg of inner) {
            out.push({ text: seg.text, bold: seg.bold, italic: seg.italic,
                       strike: true, code: seg.code, href: seg.href });
          }
          i = close + 2;
          continue;
        }
        plain += c;
        i++;
        continue;
      }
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
              out.push({ text: seg.text, bold: true || seg.bold, italic: n === 3 || seg.italic,
                         strike: seg.strike, code: seg.code, href: seg.href });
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
              out.push({ text: seg.text, bold: seg.bold, italic: true || seg.italic,
                         strike: seg.strike, code: seg.code, href: seg.href });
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
              out.push({ text: label, bold: false, italic: false,
                         strike: false, code: false, href: url });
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
      if (marker) segs.push({ text: "• ", bold: false, italic: false, strike: false, code: false, href: null });
      parseInline(line, segs);
      lines.push(segs);
    }
    return lines;
  }

  // ── 31 (prototype, user 2026-12-12): block-level markdown ────────────────
  //
  // markdownLines knows lines; the user's test image showed what an LLM
  // answer with real markdown needs: headings, fenced code, blockquote, hr,
  // tables, task lists and nested lists.  markdownBlocks parses the text into
  // blocks (plain data); app.js renders each one to elements — the LLM's
  // text is still only ever node text, never markup.
  //
  // A list marker: indent (2 spaces = one level), bullet (-, *, •) or number
  // (1., 1)), then an optional task box "[ ]"/"[x]".
  function listMarker(line) {
    const m = line.match(/^(\s*)(?:([-*•])|([0-9]+)[.)])\s+(.*)$/);
    if (!m) return null;
    let rest = m[4];
    let task = null;
    const t = rest.match(/^\[([ xX])\]\s+/);
    if (t) {
      task = t[1] === " " ? "unchecked" : "checked";
      rest = rest.slice(t[0].length);
    }
    return { depth: Math.floor(m[1].replace(/\t/g, "  ").length / 2),
             ordered: !!m[3], task: task, rest: rest };
  }

  // The "|---|---|" line under a table header.
  function isTableSep(line) {
    return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
  }

  // One table row → its cells as segment lists.
  function splitRow(line) {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((cell) => {
      const segs = [];
      parseInline(cell.trim(), segs);
      return segs;
    });
  }

  function markdownBlocks(text) {
    const raw = String(text).replace(/\s+$/, "").split("\n");
    const blocks = [];
    const para = [];
    const flushPara = () => {
      if (!para.length) return;
      blocks.push({ kind: "paragraph",
                    lines: para.map((l) => { const s = []; parseInline(l, s); return s; }) });
      para.length = 0;
    };
    let i = 0;
    while (i < raw.length) {
      const line = raw[i].replace(/\s+$/, "");
      if (line.trim() === "") { flushPara(); i++; continue; }
      // Fenced code block (``` or ~~~, optional language after the opener).
      const fence = line.match(/^\s*(```|~~~)(.*)$/);
      if (fence) {
        flushPara();
        const lang = fence[2].trim();
        const body = [];
        i++;
        while (i < raw.length && !/^\s*(```|~~~)\s*$/.test(raw[i])) { body.push(raw[i]); i++; }
        i++;  // the closing fence
        blocks.push({ kind: "code", lang: lang, lines: body });
        continue;
      }
      // Headings: # … ######.
      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        flushPara();
        const s = [];
        parseInline(h[2], s);
        blocks.push({ kind: "heading", level: h[1].length, segments: s });
        i++;
        continue;
      }
      // Horizontal rule: ---, *** or ___ on a line of their own.
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        flushPara();
        blocks.push({ kind: "hr" });
        i++;
        continue;
      }
      // Table: a row whose next line is the separator.
      if (line.trim().startsWith("|") && i + 1 < raw.length && isTableSep(raw[i + 1])) {
        flushPara();
        const header = splitRow(line);
        i += 2;
        const rows = [];
        while (i < raw.length && raw[i].trim().startsWith("|")) { rows.push(splitRow(raw[i])); i++; }
        blocks.push({ kind: "table", header: header, rows: rows });
        continue;
      }
      // Blockquote: consecutive "> …" lines.
      if (/^\s*>/.test(line)) {
        flushPara();
        const qlines = [];
        while (i < raw.length && /^\s*>/.test(raw[i])) {
          const s = [];
          parseInline(raw[i].replace(/^\s*>\s?/, ""), s);
          qlines.push(s);
          i++;
        }
        blocks.push({ kind: "quote", lines: qlines });
        continue;
      }
      // List: consecutive marker lines (nested items keep their depth).
      const mk = listMarker(line);
      if (mk) {
        flushPara();
        const ordered = mk.ordered;
        const items = [];
        while (i < raw.length) {
          const m2 = listMarker(raw[i].replace(/\s+$/, ""));
          if (!m2 || m2.ordered !== ordered) break;
          const s = [];
          parseInline(m2.rest, s);
          items.push({ depth: m2.depth, task: m2.task, ordered: m2.ordered, segments: s });
          i++;
        }
        blocks.push({ kind: "list", ordered: ordered, items: items });
        continue;
      }
      para.push(line);
      i++;
    }
    flushPara();
    return blocks;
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
      reportLang: null,   // the done event's language code (5d: analysis UI strings)
      runAnalysis: null,  // the analysis result via its stage_end event (2026-12-13:
                          // the cards appear when the stage lands, before the
                          // questions stream)
      chatMessages: [],   // [{role: "user"|"assistant", text}] chat bubbles
      chatActive: false,  // true while a chat job is running
      analysisLines: null,  // the done event's analysis lines (Área 28: the copy)
      reportKey: null,    // the stored report's key (Área 29: the translate button)
      translation: null,  // the report's transcript translation (Área 29c: the popup)
      descriptionTranslation: null,  // the report's description translation (Área 29: the description popup)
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
          reportLang: event.lang || null,  // 5d: keys the analysis UI dictionary
          content: mergedContent,
          pace: event.pace ?? null,
          analysisLines: event.analysis_lines || null,  // Área 28: the copy
          reportKey: event.report_key || null,  // Área 29: the translate button
          translation: (event.report && event.report.translation) || null,  // Área 29c: a stored translation
          descriptionTranslation: (event.report && event.report.description_translation) || null,  // Área 29: a stored description translation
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
      case "stage_end":
        // 2026-12-13 (Área 32 follow-up): the analysis result rides its
        // stage_end event — the cards appear as soon as the stage lands,
        // before the questions stream, so what is seen follows the request
        // order (Summary | Chapters | Analysis | Chat).  Other stages
        // carry no result.
        if (event.stage === "analysis") {
          return { ...state, runAnalysis: event.result || null };
        }
        return state;
      case "translate_done":
        // Área 29c: the popup's translation job ended — the translation (or
        // null when the languages match) stays on the state, so a popup
        // reopened for the same report keeps it.  The description popup
        // (what="description") carries {"language", "text"}; the transcript
        // one carries the transcript dict.
        if (event.what === "description") {
          return { ...state, descriptionTranslation: (event.translation && event.translation.text) || null };
        }
        return { ...state, translation: event.translation || null };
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

  function allDetected(chapters) {
    return chapters.length > 0 && chapters.every((c) => c.source === "detected");
  }

  function chaptersHeading(chapters) {
    return allDetected(chapters) ? "Sections (detected)" : "Chapters";
  }

  // 2026-12-12: when the sections are detected rather than the video's own
  // chapters, the chapters tab carries this notice on top (user request):
  // the titles come from the model, not from the publisher.  The heading
  // "Sections (detected)" lives in #result (hidden at the terminal), so the
  // tab needs its own banner — app.js routes this kind into the tab.
  const DETECTED_NOTICE =
    "These sections were detected from the transcript — the video has no " +
    "chapter markers of its own.";

  function detectedNotice(chapters) {
    return allDetected(chapters) ? { kind: "chapter-notice", text: DETECTED_NOTICE } : null;
  }

  function chapterBlocks(chapters, content) {
    const out = [];
    const vid = content && content.video_id ? content.video_id : "";
    for (const c of chapters) {
      // 9a: the title links to the timestamp, like the CLI's Line.link.  The
      // url is built here when the report carries none (stored reports do
      // not), so links and thumbnails work everywhere.
      const url = (typeof c.url === "string" && c.url)
        || (vid ? "https://www.youtube.com/watch?v=" + vid
                 + "&t=" + Math.max(0, Math.floor(c.start)) + "s" : null);
      const b = block("chapter", `${formatTime(c.start)} ${c.translated_title || c.title}`, url);
      // 9g: the duration beside the title, as the CLI; 6c: a translated
      // title carries the original as a subtle line.
      b.dur = formatLength(c.end - c.start);
      if (c.translated_title) b.original = c.title;
      out.push(b);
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
      const notice = detectedNotice(state.chapters);
      if (notice) out.push(notice);
      out.push(...chapterBlocks(state.chapters, state.content));
    }
    // The analysis cards appear when their stage lands (2026-12-13):
    // before the questions stream — the view follows the request order
    // (Summary | Chapters | Analysis | Chat).
    const runningAnalysis = analysisBlock(state);
    if (runningAnalysis) {
      out.push({ kind: "heading", text: "Analysis" }, runningAnalysis);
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

  // 5d — the analysis UI strings, per report language (the plan's dictionary;
  // EN is the fallback).  The enum words themselves come localized from the
  // LLM (the *_label / label_display fields of the analysis JSON); this covers
  // the structure around them — the card names, the scales' fixed labels, the
  // units and the pace chart's texts.  A language without an entry falls back
  // to EN (the LLM labels still localize the values).  The EN strings are the
  // ones that were hardcoded here before 5d — byte-identical.
  const ANALYSIS_UI = {
    en: {
      sentiment: "Sentiment", tone: "Tone", rhythm: "Pacing",
      structure: "Structure", clarity: "Clarity",
      notAvailable: "Not available.",
      elaborate: {
        sentiment: [
          "Why does this video come across with that overall sentiment — what in the content drives it?",
          "What makes the video feel positive, negative or mixed to you? Point to moments or choices that create it.",
          "How would you describe the emotional feel of this video, and what in it creates that feeling?",
        ],
        tone: [
          "Why does the video's tone land the way it does — which choices make it feel formal, casual or in between?",
          "What gives the video its tone: the word choice, the register, or the way the presenter addresses the audience?",
          "How formal or informal does the video feel, and what makes it feel that way?",
        ],
        rhythm: [
          "How would you describe the pacing of the speech in this video — fast, measured or varied — and what creates that feel?",
          "What shapes the pacing of this video: how fast the presenter speaks, the pauses, and the rhetorical devices used?",
          "Is the speaking pace of this video steady or variable? Mention the pauses, repetitions or questions that shape it.",
        ],
        structure: [
          "What is the overall structure of this video — what moves does it follow, and does the ending deliver on the plan?",
          "Outline the plan of this video: where does it start, what does it build up to, and how does it close?",
          "How is this video put together — and does it stick to its own plan until the end?",
        ],
        clarity: [
          "How clear and well formed is the speech in this video — which habits make it clear or hard to follow?",
          "Would a newcomer follow this video easily? What makes the sentences land clearly, or not?",
          "How well does the presenter put things into words — sentence structure, examples, explanations?",
        ],
      },
      confidence: "confidence",
      wpm: "{n} wpm",
      avgWpm: "avg {n} wpm",
      paceTitle: "Speaking pace \u00b7 average {n} words per minute",
      paceFact: "The pace chart shows about {n} words per minute overall.",
      deviceQuestion: "What is \"{chip}\"? Describe it in one sentence, then give one or two examples of it in the video.",
      paceNote: "Timeline of the video: one bar every {w} s, as tall as the words per minute " +
        "spoken in it (highest {h}). Dotted line: the average. Dashed lines: chapters. Solid line: " +
        "the moving average (each bar with the two on each side).",
      formalityName: "Formality",
      steps: ["very casual", "casual", "neutral", "formal", "academic"],
      ends: ["\u22121 negative", "0 neutral", "+1 positive"],
    },
    pt: {
      sentiment: "Sentimento", tone: "Tom", rhythm: "Ritmo",
      structure: "Estrutura", clarity: "Clareza",
      notAvailable: "Não disponível.",
      elaborate: {
        sentiment: [
          "Porque é que este vídeo transmite esse sentimento geral — o que no conteúdo o provoca?",
          "O que faz o vídeo parecer positivo, negativo ou misto? Aponta momentos ou escolhas que o criam.",
          "Como descreverias a sensação emocional deste vídeo, e o que a produz nele?",
        ],
        tone: [
          "Porque é que o tom do vídeo assenta como assenta — que escolhas o fazem parecer formal, informal ou intermédio?",
          "O que dá ao vídeo o seu tom: a escolha de palavras, o registo ou a forma como o apresentador fala com o público?",
          "O vídeo parece formal ou informal? O que o faz parecer assim?",
        ],
        rhythm: [
          "Como descreverias o ritmo da fala neste vídeo — rápido, compassado ou variado — e o que produz essa sensação?",
          "De que é feito o ritmo do vídeo: velocidade da fala, pausas e recursos retóricos usados?",
          "O ritmo da fala é constante ou variável? Refere pausas, repetições ou perguntas que o moldam.",
        ],
        structure: [
          "Qual é a estrutura geral deste vídeo — que movimentos segue, e o fecho cumpre o plano?",
          "Esboça o plano deste vídeo: onde começa, para que constrói e como fecha?",
          "Como este vídeo está montado — e chega ao fim dentro do próprio plano?",
        ],
        clarity: [
          "Quão clara e bem formada é a fala neste vídeo — que hábitos a tornam clara ou difícil de seguir?",
          "Um principiante seguiria este vídeo com facilidade? O que faz as frases assentarem com clareza, ou não?",
          "Quão bem o apresentador coloca as palavras — estrutura das frases, exemplos, explicações?",
        ],
      },
      confidence: "confiança",
      wpm: "{n} ppm",
      avgWpm: "média {n} ppm",
      paceTitle: "Ritmo de fala \u00b7 média {n} palavras por minuto",
      paceFact: "O gráfico de ritmo mostra cerca de {n} palavras por minuto no total.",
      deviceQuestion: "O que é \"{chip}\"? Descreve-o numa frase e dá um ou dois exemplos dele no vídeo.",
      paceNote: "Linha temporal do vídeo: uma barra a cada {w} s, tão alta como as palavras por " +
        "minuto faladas nela (máximo {h}). Linha pontilhada: a média. Linhas tracejadas: capítulos. " +
        "Linha contínua: a média móvel (cada barra com as duas de cada lado).",
      formalityName: "Formalidade",
      steps: ["muito informal", "informal", "neutro", "formal", "académico"],
      ends: ["\u22121 negativo", "0 neutro", "+1 positivo"],
    },
    es: {
      sentiment: "Sentimiento", tone: "Tono", rhythm: "Ritmo",
      structure: "Estructura", clarity: "Claridad",
      notAvailable: "No disponible.",
      elaborate: {
        sentiment: [
          "¿Por qué este vídeo transmite ese sentimiento general — qué hay en el contenido que lo provoca?",
          "¿Qué hace que el vídeo se sienta positivo, negativo o mixto? Señala momentos o decisiones que lo crean.",
          "¿Cómo describirías la sensación emocional de este vídeo y qué la produce?",
        ],
        tone: [
          "¿Por qué el tono del vídeo queda como queda — qué decisiones lo hacen formal, informal o intermedio?",
          "¿Qué le da al vídeo su tono: la elección de palabras, el registro o cómo se dirige el presentador al público?",
          "¿El vídeo suena formal o informal? ¿Qué lo hace sonar así?",
        ],
        rhythm: [
          "¿Cómo describirías el ritmo del habla en este vídeo — rápido, pausado o variado — y qué produce esa sensación?",
          "¿De qué está hecho el ritmo del vídeo: velocidad del habla, pausas y recursos retóricos empleados?",
          "¿El ritmo del habla es constante o variable? Menciona pausas, repeticiones o preguntas que lo moldean.",
        ],
        structure: [
          "¿Cuál es la estructura general de este vídeo — qué movimientos sigue y el cierre cumple el plan?",
          "Esboza el plan de este vídeo: dónde empieza, hacia qué construye y cómo cierra?",
          "¿Cómo está montado este vídeo — y llega al final dentro de su propio plan?",
        ],
        clarity: [
          "¿Qué tan clara y bien formada es la habla en este vídeo — qué hábitos la hacen clara o difícil de seguir?",
          "¿Seguiría un principiante este vídeo con facilidad? ¿Qué hace que las frases aterricen con claridad, o no?",
          "¿Qué tan bien pone el presentador las palabras — estructura de frases, ejemplos, explicaciones?",
        ],
      },
      confidence: "confianza",
      wpm: "{n} ppm",
      avgWpm: "media {n} ppm",
      paceTitle: "Ritmo del habla \u00b7 media {n} palabras por minuto",
      paceFact: "El gráfico de ritmo muestra unas {n} palabras por minuto en total.",
      deviceQuestion: "¿Qué es \"{chip}\"? Descríbelo en una frase y da uno o dos ejemplos de él en el vídeo.",
      paceNote: "Cronología del vídeo: una barra cada {w} s, tan alta como las palabras por minuto " +
        "habladas en ella (máximo {h}). Línea de puntos: la media. Líneas discontínues: capítulos. " +
        "Línea continua: la media móvil (cada barra con las dos de cada lado).",
      formalityName: "Formalidad",
      steps: ["muy informal", "informal", "neutral", "formal", "académico"],
      ends: ["\u22121 negativo", "0 neutral", "+1 positivo"],
    },
    fr: {
      sentiment: "Sentiment", tone: "Ton", rhythm: "Rythme",
      structure: "Structure", clarity: "Clarté",
      notAvailable: "Non disponible.",
      elaborate: {
        sentiment: [
          "Pourquoi cette vidéo dégage-t-elle ce sentiment général — qu'est-ce qui le provoque dans le contenu ?",
          "Qu'est-ce qui fait que la vidéo paraît positive, négative ou mixte ? Cite des moments ou des choix qui le créent.",
          "Comment décrirais-tu la sensation émotionnelle de cette vidéo, et qu'est-ce qui la produit ?",
        ],
        tone: [
          "Pourquoi le ton de la vidéo est-il tel qu'il est — quels choix le rendent formel, familier ou intermédiaire ?",
          "Qu'est-ce qui donne son ton à la vidéo : le choix des mots, le registre ou la façon dont le présentateur s'adresse au public ?",
          "La vidéo semble-t-elle formelle ou familière ? Qu'est-ce qui la fait paraître ainsi ?",
        ],
        rhythm: [
          "Comment décrirais-tu le rythme de la parole dans cette vidéo — rapide, posé ou varié — et qu'est-ce qui produit cette impression ?",
          "De quoi est fait le rythme de la vidéo : vitesse de la parole, pauses et procédés rhétoriques employés ?",
          "Le rythme de la parole est-il constant ou variable ? Cite les pauses, répétitions ou questions qui le façonnent.",
        ],
        structure: [
          "Quelle est la structure générale de cette vidéo — quels mouvements suit-elle, et la fin tient-elle le plan ?",
          "Esquisse le plan de cette vidéo : où commence-t-elle, vers quoi construit-elle, et comment se termine-t-elle ?",
          "Comment cette vidéo est-elle montée — et arrive-t-elle au bout de son propre plan ?",
        ],
        clarity: [
          "Quelle est la clarté et la correction de la parole dans cette vidéo — quelles habitudes la rendent claire ou difficile à suivre ?",
          "Un débutant suivrait-il cette vidéo facilement ? Qu'est-ce qui fait que les phrases tombent clair, ou pas ?",
          "Dans quelle mesure le présentateur met-il bien les mots — structure des phrases, exemples, explications ?",
        ],
      },
      confidence: "confiance",
      wpm: "{n} ppm",
      avgWpm: "moy. {n} ppm",
      paceTitle: "Débit de parole \u00b7 moyenne {n} mots par minute",
      paceFact: "Le graphique de rythme indique environ {n} mots par minute au total.",
      deviceQuestion: "Qu'est-ce que « {chip} » ? Décris-le en une phrase, puis donne un ou deux exemples dans la vidéo.",
      paceNote: "Chronologie de la vidéo : une barre tous les {w} s, aussi haute que les mots par " +
        "minute prononcés (max. {h}). Ligne pointillée : la moyenne. Lignes tiretées : chapitres. " +
        "Ligne pleine : la moyenne mobile (chaque barre avec les deux de chaque côté).",
      formalityName: "Formalité",
      steps: ["très familier", "familier", "neutre", "formel", "académique"],
      ends: ["\u22121 négatif", "0 neutre", "+1 positif"],
    },
    de: {
      sentiment: "Stimmung", tone: "Ton", rhythm: "Rhythmus",
      structure: "Struktur", clarity: "Klarheit",
      notAvailable: "Nicht verfügbar.",
      elaborate: {
        sentiment: [
          "Warum vermittelt dieses Video dieses Gesamtgefühl — was im Inhalt verursacht es?",
          "Was lässt das Video positiv, negativ oder gemischt wirken? Nenne Momente oder Entscheidungen, die es erzeugen.",
          "Wie würdest du die emotionale Ausstrahlung dieses Videos beschreiben, und was erzeugt sie?",
        ],
        tone: [
          "Warum klingt der Ton des Videos, wie er klingt — welche Entscheidungen lassen es formell, locker oder dazwischen wirken?",
          "Was gibt dem Video seinen Ton: die Wortwahl, der Register oder die Art, wie der Moderator das Publikum anspricht?",
          "Wirkt das Video formell oder locker? Was lässt es so wirken?",
        ],
        rhythm: [
          "Wie würdest du das Sprechtempo in diesem Video beschreiben — schnell, gemessen oder wechselhaft — und was erzeugt diesen Eindruck?",
          "Woraus besteht der Rhythmus des Videos: Sprechtempo, Pausen und rhetorische Mittel?",
          "Ist das Sprechtempo gleichmäßig oder wechselhaft? Nenne Pausen, Wiederholungen oder Fragen, die es prägen.",
        ],
        structure: [
          "Wie ist die Gesamtstruktur dieses Videos — welchen Bewegungen folgt es, und hält das Ende den Plan ein?",
          "Skizziere den Plan dieses Videos: Woran setzt es an, wozu baut es auf, und wie schließt es?",
          "Wie ist dieses Video aufgebaut — und kommt es am Ende innerhalb des eigenen Plans an?",
        ],
        clarity: [
          "Wie klar und gut gebaut sind die Sätze in diesem Video — welche Gewohnheiten machen sie klar oder schwer nachvollziehbar?",
          "Würde ein Anfänger diesem Video folgen? Was lässt die Sätze klar landen, oder was nicht?",
          "Wie gut bringt der Moderator die Wörter unter — Satzbau, Beispiele, Erklärungen?",
        ],
      },
      confidence: "Konfidenz",
      wpm: "{n} WPM",
      avgWpm: "Ø {n} WPM",
      paceTitle: "Sprechtempo \u00b7 Durchschnitt {n} Wörter pro Minute",
      paceFact: "Das Rhythmusdiagramm zeigt etwa {n} Wörter pro Minute insgesamt.",
      deviceQuestion: "Was ist „{chip}\"? Beschreibe es in einem Satz und gib ein bis zwei Beispiele dafür im Video.",
      paceNote: "Zeitleiste des Videos: ein Balken alle {w} s, so hoch wie die darin gesprochenen " +
        "Wörter pro Minute (Höchstwert {h}). Gepunktete Linie: der Durchschnitt. Gestrichelte Linien: " +
        "Kapitel. Durchgezogene Linie: der gleitende Durchschnitt (jeder Balken mit den zwei zu " +
        "jeder Seite).",
      formalityName: "Formalität",
      steps: ["sehr locker", "locker", "neutral", "formell", "akademisch"],
      ends: ["\u22121 negativ", "0 neutral", "+1 positiv"],
    },
    it: {
      sentiment: "Sentimento", tone: "Tono", rhythm: "Ritmo",
      structure: "Struttura", clarity: "Chiarezza",
      notAvailable: "Non disponibile.",
      elaborate: {
        sentiment: [
          "Perché questo video trasmette quel sentimento generale — cosa nel contenuto lo provoca?",
          "Che cosa fa sentire il video positivo, negativo o misto? Indica momenti o scelte che lo creano.",
          "Come descriveresti la sensazione emotiva di questo video, e che cosa la produce?",
        ],
        tone: [
          "Perché il tono del video è come è — quali scelte lo rendono formale, informale o intermedio?",
          "Che cosa dà al video il suo tono: la scelta delle parole, il registro o il modo in cui il presentatore si rivolge al pubblico?",
          "Il video sembra formale o informale? Che cosa lo fa sembrare così?",
        ],
        rhythm: [
          "Come descriveresti il ritmo del discorso in questo video — rapido, misurato o variato — e che cosa produce quella sensazione?",
          "Di che cosa è fatto il ritmo del video: velocità del discorso, pause e strumenti retorici usati?",
          "Il ritmo del discorso è costante o variabile? Cita pause, ripetizioni o domande che lo plasmano.",
        ],
        structure: [
          "Qual è la struttura generale di questo video — quali movimenti segue, e il finale mantiene il piano?",
          "Sbozza il piano di questo video: dove parte, verso cosa costruisce e come chiude?",
          "Come è montato questo video — e arriva in fondo dentro il proprio piano?",
        ],
        clarity: [
          "Quanto è chiara e ben formata la parlata in questo video — quali abitudini la rendono chiara o difficile da seguire?",
          "Un principiante seguirebbe questo video con facilità? Che cosa fa landare le frasi con chiarezza, o no?",
          "Quanto bene il presentatore mette in parole le cose — struttura delle frasi, esempi, spiegazioni?",
        ],
      },
      confidence: "confidenza",
      wpm: "{n} ppm",
      avgWpm: "media {n} ppm",
      paceTitle: "Velocità del discorso \u00b7 media {n} parole al minuto",
      paceFact: "Il grafico del ritmo mostra circa {n} parole al minuto nel complesso.",
      deviceQuestion: "Cos'è « {chip} »? Descrivilo in una frase, poi dai uno o due esempi nel video.",
      paceNote: "Cronologia del video: una barra ogni {w} s, alta quanto le parole per minuto " +
        "pronunciate in essa (massimo {h}). Linea punteggiata: la media. Linee tratteggiate: " +
        "capitoli. Linea continua: la media mobile (ogni barra con le due su ogni lato).",
      formalityName: "Formalità",
      steps: ["molto informale", "informale", "neutro", "formale", "accademico"],
      ends: ["\u22121 negativo", "0 neutro", "+1 positivo"],
    },
    nl: {
      sentiment: "Sentiment", tone: "Toon", rhythm: "Ritme",
      structure: "Structuur", clarity: "Duidelijkheid",
      notAvailable: "Niet beschikbaar.",
      elaborate: {
        sentiment: [
          "Waarom straalt deze video dat algemene sentiment uit — wat in de inhoud veroorzaakt het?",
          "Wat maakt dat de video positief, negatief of gemengd aanvoelt? Noem momenten of keuzes die het creëren.",
          "Hoe zou je de emotionele uitstraling van deze video beschrijven, en wat veroorzaakt die?",
        ],
        tone: [
          "Waarom klinkt de toon van de video zoals hij klinkt — welke keuzes maken hem formeel, informeel of ergens tussenin?",
          "Wat geeft de video zijn toon: de woordkeuze, het register of hoe de presentator het publiek aanspreekt?",
          "Komt de video formeel of informeel over? Wat laat hem zo overkomen?",
        ],
        rhythm: [
          "Hoe zou je het spreektempo in deze video beschrijven — snel, matig of wisselend — en wat geeft die indruk?",
          "Waar bestaat het ritme van de video uit: spreektempo, pauzes en retorische middelen?",
          "Is het spreektempo constant of wisselend? Noem pauzes, herhalingen of vragen die het vormgeven.",
        ],
        structure: [
          "Wat is de algemene structuur van deze video — welke bewegingen volgt het, en komt het einde de planning na?",
          "Schets het plan van deze video: waar begint het, waar bouwt het op, en hoe sluit het af?",
          "Hoe is deze video in elkaar gezet — en komt het aan het eind binnen het eigen plan?",
        ],
        clarity: [
          "Hoe duidelijk en goed gevormd is de taal in deze video — welke gewoonten maken het duidelijk of moeilijk te volgen?",
          "Zou een beginner deze video makkelijk volgen? Wat laat de zinnen duidelijk landen, of niet?",
          "Hoe goed brengt de presentator de woorden onder — zinsbouw, voorbeelden, uitleg?",
        ],
      },
      confidence: "betrouwbaarheid",
      wpm: "{n} wpm",
      avgWpm: "gem. {n} wpm",
      paceTitle: "Spreeksnelheid \u00b7 gemiddeld {n} woorden per minuut",
      paceFact: "Het ritmegrafiek toont ongeveer {n} woorden per minuut in totaal.",
      deviceQuestion: "Wat is \"{chip}\"? Beschrijf het in één zin en geef er daarna een of twee voorbeelden van in de video.",
      paceNote: "Tijdlijn van de video: één balk elke {w} s, even hoog als de woorden per minuut " +
        "die erin worden gesproken (hoogste {h}). Stippellijn: het gemiddelde. Streepjes: " +
        "hoofdstukken. Doorgetrokken lijn: het voortschrijdend gemiddelde (elke balk met de twee " +
        "aan weerszijden).",
      formalityName: "Formaliteit",
      steps: ["zeer informeel", "informeel", "neutraal", "formeel", "academisch"],
      ends: ["\u22121 negatief", "0 neutraal", "+1 positief"],
    },
    ca: {
      sentiment: "Sentiment", tone: "To", rhythm: "Ritme",
      structure: "Estructura", clarity: "Claredat",
      notAvailable: "No disponible.",
      elaborate: {
        sentiment: [
          "Per què aquest vídeo transmet aquest sentiment general — què al contingut el provoca?",
          "Què fa que el vídeo sembli positiu, negatiu o mixt? Assenyala moments o decisions que el creen.",
          "Com descriuries la sensació emocional d'aquest vídeo, i què la produeix?",
        ],
        tone: [
          "Per què el to del vídeo queda com queda — quines decisions el fan formal, informal o intermig?",
          "Què dóna al vídeo el seu to: l'elecció de paraules, el registre o com s'adreça el presentador al públic?",
          "El vídeo sembla formal o informal? Què el fa semblar així?",
        ],
        rhythm: [
          "Com descriuries el ritme del discurs en aquest vídeo — ràpid, pausat o variat — i què produeix aquella sensació?",
          "De què està fet el ritme del vídeo: velocitat del discurs, pauses i recursos retòrics emprats?",
          "El ritme del discurs és constant o variable? Esmenta pauses, repeticions o preguntes que el modelen.",
        ],
        structure: [
          "Quina és l'estructura general d'aquest vídeo — quins moviments segueix, i el tancament compleix el pla?",
          "Esbossa el pla d'aquest vídeo: on comença, cap al què construeix i com tanca?",
          "Com està muntat aquest vídeo — i arriba al final dins del propi pla?",
        ],
        clarity: [
          "Quant de clar i ben format és el discurs d'aquest vídeo — quins hàbits el fan clar o difícil de seguir?",
          "Un principiant seguiria aquest vídeo amb facilitat? Què fa que les frases aterrin amb claredat, o no?",
          "Quant de bé el presentador posa les paraules — estructura de les frases, exemples, explicacions?",
        ],
      },
      confidence: "confiança",
      wpm: "{n} ppm",
      avgWpm: "mitjana {n} ppm",
      paceTitle: "Ritme del discurs \u00b7 mitjana {n} paraules per minut",
      paceFact: "El gràfic de ritme mostra unes {n} paraules per minut en total.",
      deviceQuestion: "Què és \"{chip}\"? Descriu-ho en una frase i dona un o dos exemples seu al vídeo.",
      paceNote: "Cronologia del vídeo: una barra cada {w} s, alta com les paraules per minut que " +
        "s'hi parlen (màxim {h}). Línia de punts: la mitjana. Lignes discontínues: capítols. " +
        "Línia contínua: la mitjana mòbil (cada barra amb les dues de cada costat).",
      formalityName: "Formalitat",
      steps: ["molt informal", "informal", "neutral", "formal", "acadèmic"],
      ends: ["\u22121 negatiu", "0 neutral", "+1 positiu"],
    },
    gl: {
      sentiment: "Sentimento", tone: "Tón", rhythm: "Ritmo",
      structure: "Estructura", clarity: "Clareza",
      notAvailable: "Non dispoñible.",
      elaborate: {
        sentiment: [
          "Por que este vídeo transmite ese sentimento xeral — que no contido o provoca?",
          "Que fai que o vídeo pareza positivo, negativo ou misto? Apunta momentos ou eleccións que o crean.",
          "Como describirías a sensación emocional deste vídeo, e que a produce?",
        ],
        tone: [
          "Por que o ton do vídeo queda como queda — que decisións o fan formal, informal ou intermedio?",
          "Que dá ao vídeo o seu ton: a elección de palabras, o rexistro ou como o presentador se dirixe ao público?",
          "O vídeo parece formal ou informal? Que o fai parecer así?",
        ],
        rhythm: [
          "Como describirías o ritmo da fala neste vídeo — rápido, compassado ou variado — e que produce esa sensación?",
          "De que está feito o ritmo do vídeo: velocidade da fala, pausas e recursos retóricos empregados?",
          "O ritmo da fala é constante ou variable? Menciona pausas, repeticións ou preguntas que o moldan.",
        ],
        structure: [
          "Cal é a estrutura xeral deste vídeo — que movementos segue, e o peche cumpre o plan?",
          "Esboza o plan deste vídeo: onde comeza, cara a que constrúe e como pecha?",
          "Como está montado este vídeo — e chega ao final dentro do propio plan?",
        ],
        clarity: [
          "Que tan clara e ben formada é a fala neste vídeo — que hábitos a fan clara ou difícil de seguir?",
          "Seguiría un principiante este vídeo con facilidade? Que fai que as frases aterren con claridade, ou non?",
          "Que tan ben poe o presentador as palabras — estrutura das frases, exemplos, explicacións?",
        ],
      },
      confidence: "confianza",
      wpm: "{n} ppm",
      avgWpm: "media {n} ppm",
      paceTitle: "Ritmo da fala \u00b7 media {n} palabras por minuto",
      paceFact: "O gráfico de ritmo mostra arredor de {n} palabras por minuto no total.",
      deviceQuestion: "Que é \"{chip}\"? Descrbeo nunha frase e dá un ou dous exemplos seus no vídeo.",
      paceNote: "Cronoloxía do vídeo: unha barra cada {w} s, alta como as palabras por minuto " +
        "faladas nela (máximo {h}). Liña de puntos: a media. Liñas discontínuas: capítulos. " +
        "Liña continua: a media móbil (cada barra coas dúas de cada lado).",
      formalityName: "Formalidade",
      steps: ["moito informal", "informal", "neutral", "formal", "académico"],
      ends: ["\u22121 negativo", "0 neutral", "+1 positivo"],
    },
  };

  // The dictionary entry for a language code: "pt-br" → "pt" → EN.
  function analysisUi(code) {
    if (!code) return ANALYSIS_UI.en;
    const c = String(code).toLowerCase().replace("_", "-");
    return ANALYSIS_UI[c] || ANALYSIS_UI[c.split("-")[0]] || ANALYSIS_UI.en;
  }

  // "{n}"-style placeholders: fillTpl(t.wpm, {n: 150}) → "150 wpm".
  function fillTpl(tpl, map) {
    return String(tpl).replace(/\{(\w+)\}/g, (m, k) =>
      Object.prototype.hasOwnProperty.call(map, k) ? String(map[k]) : m);
  }

  // The follow-up question a dimension card pre-fills the chat with (user,
  // 2026-12-11: "Can you elaborate on the Rhythm?" made the model answer that
  // the video never mentions "Rhythm" — the variants name the concept now,
  // e.g. the pacing of the speech — and asking the same sentence every time
  // reads robotic, so each dimension carries three variants per language and
  // one is drawn at random).  "" when the key is unknown: app.js falls back.
  function elaborateQuestion(key, lang) {
    const list = analysisUi(lang).elaborate[key];
    if (!list || !list.length) return "";
    return list[Math.floor(Math.random() * list.length)];
  }

  // 2026-12-11: the fact sentence the pacing question carries — the number
  // the chart shows, so the model answers from the same figure the card
  // displays.  "" when there is no number: the question stays as it is.
  function paceFact(lang, n) {
    if (typeof n !== "number" || !isFinite(n)) return "";
    const tpl = analysisUi(lang).paceFact;
    if (!tpl) return "";  // a dictionary without the sentence: no fact, never "undefined"
    return fillTpl(tpl, { n: Math.round(n) });
  }

  // 2026-12-12: the question a feature chip asks (user request): the term, a
  // one-sentence description, and one or two examples from the video.  The
  // chip text rides as-is — the LLM wrote it in the report's language, and
  // the template's language follows the report too.  "" for an empty term:
  // app.js falls back to its own English sentence.
  function deviceQuestion(chip, lang) {
    const term = String(chip == null ? "" : chip).trim();
    if (!term) return "";
    const tpl = analysisUi(lang).deviceQuestion;
    if (!tpl) return "";
    return fillTpl(tpl, { chip: term });
  }

  // Build the analysis block from report.analysis: one card per dimension
  function analysisBlock(state) {
    // 2026-12-13: during a run the result arrives via stage_end
    // (state.runAnalysis); after done it comes from the report.
    const a = state.runAnalysis || (state.report && state.report.analysis) || null;
    if (!a) return null;
    const t = analysisUi(state.reportLang);  // 5d: the UI strings for this language
    // The English enums: they locate the current step on the scale (5d keeps
    // them English; the display labels come from the dictionary / the LLM).
    const STEP_NAMES = ["very casual", "casual", "neutral", "formal", "academic"];
    const DIMENSIONS = ["sentiment", "tone", "structure", "clarity", "rhythm"];
    const dimensions = [];

    // Chips helper: collect text items that are not blank
    function chipsOf(arr) {
      const out = [];
      if (!Array.isArray(arr)) return out;
      for (let i = 0; i < arr.length; i++) {
        const t = arr[i];
        if (typeof t === "string") {
          // A chip is a tag, not a sentence (user, 2026-12-11: "as
          // etiquetas têm palavras a mais"): the parenthetical examples go;
          // a chip that was only an example disappears.
          const s = t.trim().replace(/\s*\([^)]*\)/g, "").trim();
          if (s.length) out.push(s);
        }
      }
      return out;
    }

    for (const key of DIMENSIONS) {
      const dim = a[key];
      const name = key.charAt(0).toUpperCase() + key.slice(1);
      // 5d: the displayed name — only set when the dictionary's differs from
      // the English one, so the EN blocks keep their exact shape (name drives
      // the CSS class and the chat question; title is what the card shows).
      const title = t[key] && t[key] !== name ? t[key] : null;
      let summary = null;
      let text = "";
      let chips = [];
      let outline = [];
      let closureVal = null;  // 2026-12-11: the closure enum, for the badge
      let meterVal = null;    // 2026-12-11: the clarity level index, for the meter
      let chipAsk = false;    // 2026-12-12: the chips are features — clickable questions
      let sentimentScale = null;
      let formalityScale = null;

      // undefined: key not in the object, skip entirely
      if (dim === undefined) continue;
      // explicitly null: "Not available."
      if (dim === null || typeof dim !== "object") {
        const card = { name: name, summary: t.notAvailable, text: "", chips: [], sentiment: null, formality: null };
        if (title) card.title = title;
        dimensions.push(card);
        continue;
      }

      // ── Sentiment: reads overall, label, notes (nothing else) ──
      if (key === "sentiment") {
        // 5d: the LLM's localized label wins over the English enum
        const sentWord = dim.label_display || dim.label;
        if (dim.overall !== undefined) {
          const o = dim.overall;
          if (typeof o === "number" && !isNaN(o) && isFinite(o) && typeof o !== "boolean") {
            if (o >= -1 && o <= 1) {
              const position = Math.round((o + 1) / 2 * 1000) / 10;
              const label_at = Math.max(12, Math.min(88, position));
              const label = sentWord ? sentWord + ", " + o.toFixed(2) : o.toFixed(2);
              sentimentScale = { position: position, label_at: label_at, label: label, ends: t.ends };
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
          if (d.register) parts.push(d.register_label || d.register);  // 5d
          if (typeof d.confidence === "number" && !isNaN(d.confidence) && isFinite(d.confidence)) {
            parts.push(t.confidence + " " + d.confidence.toFixed(2));
          }
          return parts;
        };
        if (dim.formality !== undefined) {
          const idx = STEP_NAMES.indexOf(dim.formality);
          if (idx !== -1) {
            // 5d: the scale's step labels come from the dictionary (EN keeps
            // the same array); the name shows only when localized.
            formalityScale = { steps: t.steps, current: idx };
            if (t.formalityName !== "Formality") formalityScale.name = t.formalityName;
            summary = registerParts(dim).length ? registerParts(dim).join(" · ") : "";
          } else {
            summary = [dim.formality_label || dim.formality].concat(registerParts(dim)).join(" · ");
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
          if (chips.length) chipAsk = true;  // 2026-12-12: click asks about the feature
        }
      }

      // ── Rhythm: reads pacing, words_per_minute, rhetorical_devices (nothing else) ──
      if (key === "rhythm") {
        const rhythmParts = [];
        if (dim.pacing) rhythmParts.push(dim.pacing_label || dim.pacing);  // 5d
        if (typeof dim.words_per_minute === "number" && !isNaN(dim.words_per_minute) && isFinite(dim.words_per_minute)) {
          rhythmParts.push(fillTpl(t.wpm, { n: Math.round(dim.words_per_minute) }));
        }
        summary = rhythmParts.length ? rhythmParts.join(" · ") : "";
        // Chips: Rhythm reads rhetorical_devices (nothing else)
        if (dim.rhetorical_devices) {
          chips = chipsOf(dim.rhetorical_devices);
          if (chips.length) chipAsk = true;  // 2026-12-12: click asks about the device
        }
      }

      // ── Structure: reads outline, closure, notes (nothing else) ──
      // 2026-12-11: the plan of the video — the moves in order, whether the
      // ending pays it off, and notes; the outline renders as its own ordered
      // list in the card (app.js).
      if (key === "structure") {
        outline = chipsOf(dim.outline);
        const closureWord = dim.closure_label || dim.closure;
        if (closureWord) summary = String(closureWord);
        const cl = dim.closure;
        if (cl === "delivers" || cl === "partial" || cl === "missing") closureVal = cl;
        if (dim.notes) text = String(dim.notes).trim();
      }

      // ── Clarity: reads level, notes, examples (nothing else) ──
      if (key === "clarity") {
        const levelWord = dim.level_label || dim.level;
        if (levelWord) summary = String(levelWord);
        const lvIdx = ["very clear", "clear", "mixed", "unclear"].indexOf(dim.level);
        // 2026-12-11: segments filled = clarity amount — very clear fills 4,
        // unclear fills 1 (the list runs best → worst).
        if (lvIdx !== -1) meterVal = 4 - lvIdx;
        if (dim.notes) text = String(dim.notes).trim();
        if (dim.examples) chips = chipsOf(dim.examples);
      }

      // Label fallback: summary is "" or null after processing; use label text
      // (5d: the localized label wins over the English enum)
      if ((summary === "" || summary === null) && !sentimentScale) {
        const word = dim.label_display || dim.label;
        if (word) summary = word;
      }

      // A dimension with nothing to show has no card (summary must be truthy, or have content)
      if (!summary && !text && !chips.length && !sentimentScale && !formalityScale
          && !outline.length) continue;

      const card = { name: name, summary: summary, text: text, chips: chips, sentiment: sentimentScale, formality: formalityScale };
      if (title) card.title = title;
      if (outline.length) card.outline = outline;
      if (closureVal) card.closure = closureVal;
      if (meterVal) card.meter = meterVal;
      if (chipAsk) card.chipAsk = true;
      dimensions.push(card);
    }

    if (!dimensions.length) return null;
    return {
      kind: "analysis",
      text: dimensions.map(function(d) { return d.title || d.name; }).join(" · "),
      dimensions: dimensions,
    };
  }

  // after done: the sections come only from the report (it replaces the tokens)
  function reportSections(state) {
    const out = [];
    const r = state.report;
    const t = analysisUi(state.reportLang);  // 5d: the pace chart's strings
    if (r.summary) out.push({ kind: "heading", text: "Summary" }, { kind: "text", text: String(r.summary) });
    if (r.keypoints && r.keypoints.length) {
      out.push({ kind: "heading", text: "Key points" });
      for (const k of r.keypoints) out.push({ kind: "item", text: String(k) });
    }
    if (r.chapters && r.chapters.length) {
      out.push({ kind: "heading", text: chaptersHeading(r.chapters) });
      const notice = detectedNotice(r.chapters);
      if (notice) out.push(notice);
      out.push(...chapterBlocks(r.chapters, r.content));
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
        label: formatTime(b.start) + '\u2013' + formatTime(b.end) + ' \u00b7 ' + fillTpl(t.wpm, { n: b.wpm }),
      }));
      const highest = Math.max(...p.bars.map((b) => b.wpm));
      const span = p.span;
      const axis = [0, span / 4, span / 2, (3 * span) / 4, span].map((s) => formatTime(s));
      const barWidth = Math.round(span / p.bars.length);
      const note = fillTpl(t.paceNote, { w: barWidth, h: highest });
      const scale = [fillTpl(t.wpm, { n: highest }), Math.round(highest / 2) + "", "0"];
      const avgLabel = fillTpl(t.avgWpm, { n: p.average });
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
        text: fillTpl(t.paceTitle, { n: p.average }),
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

  // Área 28 (2026-12-13): the report as markdown, built from the state —
  // "Copy as Markdown" no longer scrapes the DOM (textContent lost the
  // model's formatting, the chapter links, the metadata and the whole chat
  // panel).  The shape mirrors the CLI's markdown (render/markdown.py) plus
  // what only the page has: the model and the conversation.
  function conversationPairs(state, r) {
    const msgs = state.chatMessages || [];
    if (msgs.length) {
      // The live/replayed bubbles: a user message opens a pair, the next
      // assistant message closes it.
      const pairs = [];
      let q = null;
      for (const m of msgs) {
        if (m.role === "user") {
          if (q !== null) pairs.push([q, ""]);
          q = String(m.text || "");
        } else if (q !== null) {
          pairs.push([q, String(m.text || "")]);
          q = null;
        }
      }
      if (q !== null) pairs.push([q, ""]);  // an unanswered last question
      return pairs;
    }
    const hist = r && r.conversation_history;
    if (Array.isArray(hist)) {
      return hist
        .filter((p) => p && (p.question || p.answer))
        .map((p) => [String(p.question || ""), String(p.answer || "")]);
    }
    return [];
  }

  function toMarkdown(state) {
    const r = state.report;
    if (!r) return "";  // no stored/done report: nothing to copy
    const out = [];
    const c = r.content || state.content || null;

    // # Title, then the meta line — the CLI's shape.
    if (c) {
      const title = String(c.translated_title || c.title || "").trim();
      if (title) out.push("# " + title, "");
      const meta = [];
      if (c.channel) meta.push("**" + c.channel + "**");
      if (c.duration) meta.push(formatLength(c.duration));
      if (r.chapters && r.chapters.length) {
        meta.push(r.chapters.length === 1 ? "1 chapter" : r.chapters.length + " chapters");
      }
      if (c.upload_date) meta.push(String(c.upload_date));
      if (c.video_id) {
        meta.push("[" + c.video_id + "](https://youtube.com/watch?v=" + c.video_id + ")");
      }
      if (meta.length) out.push(meta.join(" · "), "");
    }
    const head = [];
    if (r.transcript) {
      head.push("*" + r.transcript.word_count + " words* (" + r.transcript.language + ")");
    }
    const model = (state.terminal && state.terminal.model)
      || (state.history && state.history.model);
    if (model) head.push("Model: " + model);
    if (head.length) out.push(head.join(" · "), "");

    // Summary + key points: the raw text keeps the model's markdown.
    if (r.summary) out.push("## Summary", "", String(r.summary), "");
    if (r.keypoints && r.keypoints.length) {
      out.push("## Key Points", "");
      for (const k of r.keypoints) out.push("- " + String(k));
      out.push("");
    }

    // Chapters: timestamped links + the summary on the next line (the CLI's
    // hard break: two trailing spaces).
    if (Array.isArray(r.chapters)) {
      out.push("## " + chaptersHeading(r.chapters), "");
      if (r.chapters.length) {
        for (const ch of r.chapters) {
          const dur = formatLength(ch.end - ch.start);
          const name = ch.translated_title
            ? `${ch.translated_title} (${ch.title}) — ${dur}`
            : `${ch.title} (${dur})`;
          const line = `- **[${formatTime(ch.start)}](${ch.url || ""})** ${name}`;
          if (ch.summary) {
            out.push(line + "  ", "  " + String(ch.summary));
          } else {
            out.push(line);
          }
        }
      } else {
        out.push("*No chapters in this video.*");
      }
      out.push("");
    }

    // Questions: the report's initial ones.
    if (r.questions && r.questions.length) {
      out.push("## Questions", "");
      for (const q of r.questions) {
        out.push("### " + String(q.question || ""), "");
        if (q.answer) out.push(String(q.answer), "");
      }
    }

    // Chat: the conversation (live bubbles, else the stored pairs).
    const pairs = conversationPairs(state, r);
    if (pairs.length) {
      out.push("## Chat", "");
      for (const [q, a] of pairs) {
        out.push("### " + q, "");
        if (a) out.push(a, "");
      }
    }

    // Analysis: the server's lines (sentiment/tone/pacing) + structure and
    // clarity (which analysis_lines does not cover).
    if (r.analysis && Object.keys(r.analysis).length) {
      out.push("## Analysis", "");
      for (const line of (state.analysisLines || [])) out.push("- " + String(line));
      const st = r.analysis.structure;
      if (st && typeof st === "object") {
        const bits = [];
        if (st.closure_label || st.closure) bits.push(String(st.closure_label || st.closure));
        if (Array.isArray(st.outline) && st.outline.length) {
          bits.push("outline: " + st.outline.join(" → "));
        }
        if (st.notes) bits.push(String(st.notes));
        if (bits.length) out.push("- Structure: " + bits.join(" — "));
      }
      const cl = r.analysis.clarity;
      if (cl && typeof cl === "object") {
        const bits = [];
        if (cl.level_label || cl.level) bits.push(String(cl.level_label || cl.level));
        if (cl.notes) bits.push(String(cl.notes));
        if (Array.isArray(cl.examples) && cl.examples.length) {
          bits.push("e.g. " + cl.examples.join("; "));
        }
        if (bits.length) out.push("- Clarity: " + bits.join(" — "));
      }
      out.push("");
    }

    return out.join("\n").replace(/\n{3,}/g, "\n\n").trim() + "\n";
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
    markdownBlocks,
    toMarkdown,     // Área 28: the report as markdown, from the state
    elaborateQuestion,
    paceFact,
    deviceQuestion,
  });
})();
