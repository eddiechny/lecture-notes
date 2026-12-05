"""Transcribe raw PCM with OpenVINO GenAI. Runs as its own process so the GPU memory is freed afterwards.

usage: transcribe_worker.py <model_dir> <audio.pcm> <out.json> <auto|GPU|CPU> <auto|ko|en>
The whole file goes to the model at once: cutting it into pieces broke sentences at the cuts.
"""
import json
import re
import sys
import time

SR = 16000
WINDOW = 10 * SR
LOUD_RMS = 0.002
SILENT_IF_LOUD_BELOW = 0.01
MIN_HOLE_SEC = 45
WINDOW_ADVANCE_SEC = 27  # measured average of the audio one Whisper window moves forward


def loud_windows(samples, np):
    """One bool per 10 seconds: is there sound above background noise?"""
    return [bool(np.sqrt(np.mean(np.square(samples[i:i + WINDOW]))) > LOUD_RMS) for i in range(0, len(samples), WINDOW)]


def find_holes(segments, duration, loud):
    """Stretches of at least MIN_HOLE_SEC with sound in them but no transcript, as (start, end) seconds."""
    holes, cursor = [], 0.0
    for start, end in [(s["start"] / 1000, s["end"] / 1000) for s in segments] + [(duration, duration)]:
        if start - cursor >= MIN_HOLE_SEC:
            flags = loud[int(cursor // 10):int(start // 10) + 1]
            if flags and sum(flags) / len(flags) >= 0.5:
                holes.append((cursor, start))
        cursor = max(cursor, end)
    return holes


def window_counter(duration, running):
    """A streamer printing PROGRESS <percent>. Whisper calls it once per window and never says where it is."""
    windows = 0

    def on_window(_text):
        nonlocal windows
        windows += 1
        print(f"PROGRESS {min(99, windows * WINDOW_ADVANCE_SEC * 100 // max(1, int(duration)))}", flush=True)
        return running
    return on_window


def transcribe(pipe, samples, cfg, base=0.0, streamer=None):
    segments = []
    for c in pipe.generate(samples, cfg, streamer=streamer).chunks:
        if c.text.strip():
            segments.append({"start": round((base + c.start_ts) * 1000), "end": round((base + max(c.end_ts, c.start_ts)) * 1000), "text": c.text})
    return segments


def detect_language(pipe, samples):
    """Vote over three 30-second samples: Whisper alone only hears the very start of the lecture."""
    cfg = pipe.get_generation_config()
    cfg.task, cfg.max_new_tokens = "transcribe", 200
    votes = {"ko": 0, "en": 0}
    for ratio in (0.15, 0.5, 0.8):
        start = int(len(samples) * ratio)
        text = pipe.generate(samples[start:start + 30 * SR], cfg).texts[0]
        hangul, latin = len(re.findall(r"[가-힣]", text)), len(re.findall(r"[A-Za-z]", text))
        if hangul or latin:
            votes["ko" if hangul >= latin else "en"] += 1
    return "en" if votes["en"] > votes["ko"] else "ko"


def open_pipe(ov, model, device):
    if device != "auto":
        return ov.WhisperPipeline(model, device), device
    try:
        return ov.WhisperPipeline(model, "GPU"), "GPU"
    except RuntimeError:
        return ov.WhisperPipeline(model, "CPU"), "CPU"


def main():
    import numpy as np
    import openvino_genai as ov

    model, pcm, out, device, language = sys.argv[1:6]
    samples = np.fromfile(pcm, dtype=np.float32)
    duration = len(samples) / SR
    loud = loud_windows(samples, np)
    meta = {"duration": duration, "loud": loud}
    if not loud or sum(loud) / len(loud) < SILENT_IF_LOUD_BELOW:
        json.dump({"segments": [], "meta": {**meta, "silent": True}}, open(out, "w", encoding="utf-8"))
        return

    started = time.time()
    pipe, used = open_pipe(ov, model, device)
    print("PROGRESS 0", flush=True)
    if language == "auto":
        language = detect_language(pipe, samples)
    cfg = pipe.get_generation_config()
    cfg.language, cfg.task, cfg.return_timestamps, cfg.max_new_tokens = f"<|{language}|>", "transcribe", True, 440
    segments = transcribe(pipe, samples, cfg, streamer=window_counter(duration, ov.StreamingStatus.RUNNING))
    holes = find_holes(segments, duration, loud)
    for a, b in holes:  # the model sometimes skips a stretch; a second pass on only that part recovers it
        segments += transcribe(pipe, samples[int(a * SR):int(b * SR)], cfg, base=a)
    segments.sort(key=lambda s: s["start"])
    meta.update(language=language, device=used, elapsed=round(time.time() - started, 1), holes_refilled=len(holes))
    json.dump({"segments": segments, "meta": meta}, open(out, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
