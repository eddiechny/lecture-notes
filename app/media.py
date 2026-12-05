"""ffmpeg work: conversion to mp3 / raw PCM, and filing originals under <subject>/mp4 and /mp3."""
import filecmp
import json
import os
import shutil
from pathlib import Path

from .proc import run

VIDEO = {".mp4", ".mkv", ".mov", ".webm", ".avi"}
AUDIO = {".mp3", ".m4a", ".wav", ".aac"}
MAX_DRIFT_SEC = 3


def probe(path):
    """Return (duration in seconds, whether the file has an audio stream)."""
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(path)])
    info = json.loads(out)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return float(info.get("format", {}).get("duration", 0) or 0), has_audio


def is_complete(mp3, source_duration):
    """True if mp3 exists, is readable and is not cut short compared with its source."""
    try:
        return abs(probe(mp3)[0] - source_duration) <= MAX_DRIFT_SEC
    except (RuntimeError, ValueError):
        return False


def reusable_mp3(mp3, source, source_duration):
    """An existing mp3 counts only if it was made after this source and isn't cut short."""
    mp3 = Path(mp3)
    return mp3.exists() and mp3.stat().st_mtime >= Path(source).stat().st_mtime and is_complete(mp3, source_duration)


def ffmpeg_progress(duration, report):
    """A line handler for ffmpeg -progress: calls report(percent), or report(None) for any other line."""
    def on_line(line):
        key, _, value = line.strip().partition("=")
        known = key == "out_time_us" and value.isdigit() and duration > 0
        report(min(100, int(value) / 1_000_000 / duration * 100) if known else None)
    return on_line


def to_mp3(src, dst, report=lambda percent: None):
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.stem + ".part.mp3")
    duration = probe(src)[0]
    # aresample=async fills gaps in the source's audio timestamps with silence; without it a recording that
    # dropped audio packets comes out seconds shorter than its source and looks like an unfinished download
    run(["ffmpeg", "-y", "-v", "error", "-nostats", "-progress", "pipe:1", "-i", str(src),
         "-vn", "-af", "aresample=async=1", "-ac", "1", "-ar", "44100", "-b:a", "96k", str(part)],
        on_line=ffmpeg_progress(duration, report), pausable=True)
    if not is_complete(part, duration):
        part.unlink(missing_ok=True)
        raise RuntimeError("변환된 mp3가 원본보다 짧아요. 원본이 아직 내려받는 중인지 확인해 주세요.")
    os.replace(part, dst)


def to_pcm(src, dst):
    """Decode to 16 kHz mono 32-bit float, the format the transcription worker reads."""
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", str(dst)], pausable=True)


def place_source(path, subject_folder):
    """Move a dropped file into <subject>/mp4 or /mp3 and return its new path.

    Files already in any subfolder of the subject stay put (older lectures live in
    folders such as 수업 영상/N주차). Nothing is ever overwritten.
    """
    path, root = Path(path).resolve(), Path(subject_folder).resolve()
    if path.parent != root and root in path.parents:
        return path
    kind = "mp4" if path.suffix.lower() in VIDEO else "mp3"
    target = root / kind / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not path.exists():  # moved earlier, but the app closed before recording it
        return target
    if target.exists():
        if filecmp.cmp(target, path, shallow=False):
            return target
        raise RuntimeError(f"같은 이름의 다른 파일이 이미 있어요: {target}")
    shutil.move(str(path), str(target))
    return target
