"""Pure text helpers: script formatting, transcript checks and Notion markup."""
import collections
import re

TAG = re.compile(r"</?(?:b|span)\b[^>]*>")


def script_markdown(segments):
    """Paragraphs of about 30 seconds, each led by a gray timestamp."""
    paragraphs, current, start = [], [], None
    for segment in segments:
        if start is None:
            start = segment["start"]
        current.append(segment["text"].strip())
        if segment["end"] - start >= 30000:
            paragraphs.append((start, current))
            current, start = [], None
    if current:
        paragraphs.append((start, current))
    lines = []
    for begin, texts in paragraphs:
        sec = begin // 1000
        lines.append(f'<span color="gray">{sec // 60}:{sec % 60:02d} </span>' + " ".join(texts))
    return "\n\n".join(lines)


def check_transcript(segments, duration, loud):
    """Return warnings a person should look at. An empty list means the transcript looks whole."""
    if not segments:
        return ["전사 결과가 비어 있어요."]
    warnings = []
    end = max(s["end"] for s in segments) / 1000
    tail = loud[int(end // 10) + 1:]
    if duration - end > 60 and any(tail):
        warnings.append(f"끝부분 {(duration - end) / 60:.0f}분이 전사되지 않았어요.")
    texts = [s["text"].strip() for s in segments if len(s["text"].strip()) >= 4]
    if texts:
        text, count = collections.Counter(texts).most_common(1)[0]
        if count >= 10 and count / len(texts) >= 0.15:
            warnings.append(f"같은 문장이 {count}번 반복돼 잘못 인식됐을 수 있어요: {text[:30]}")
    return warnings


def valid_summary(text):
    return (text.startswith("# ") and len(text) >= 400
            and all(h in text for h in ("## 개요", "## 핵심 개념", "## 상세 노트")))


def notion_escape(text):
    """Escape characters Notion markdown would read as math, tags or styles, keeping our own <b>/<span>."""
    parts = []
    for part in TAG.split(text):
        for ch in "\\$~_*":
            part = part.replace(ch, "\\" + ch)
        parts.append(part.replace("<", "&lt;"))
    tags = TAG.findall(text)
    return "".join(p + (tags[i] if i < len(tags) else "") for i, p in enumerate(parts))


def notion_content(summary_md, script_md):
    summary = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", summary_md.strip())
    return (f"<tabs>\n<tab>\n요약\n\n{notion_escape(summary)}\n</tab>\n"
            f"<tab>\n스크립트\n\n{notion_escape(script_md.strip())}\n</tab>\n</tabs>\n")
