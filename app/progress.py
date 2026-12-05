"""What a running lecture reports, and how the window words it. Only convert has an exact percent."""
import time
from dataclasses import dataclass, field

WEIGHTS = {"convert": 5, "transcribe": 20, "summary": 70, "notion": 5}  # rough share of a lecture's total time
BAR_CELLS = 10
SUMMARY_TYPICAL_SEC = 300  # measured: 233-315 s; the engines report no position
ESTIMATE_CAP = 95
ESTIMATED = {"transcribe", "summary"}
LOCAL_STEPS = {"convert", "transcribe"}  # the steps a pause can freeze; a summary runs on the engine's server
# Codex stays silent for up to 3.5 minutes while writing, and claude -p prints nothing until it ends
STALL_AFTER = {"convert": 300, "transcribe": 300, "summary": 900, "notion": 300}
MENTION_SILENCE_AFTER = 60


@dataclass
class Live:
    step: str
    started: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    percent: float | None = None
    frozen_at: float | None = None  # set while the step is paused

    def touch(self, percent=None):
        self.touched = time.monotonic()
        if percent is not None:
            self.percent = percent

    def freeze(self):
        if self.frozen_at is None:
            self.frozen_at = time.monotonic()

    def thaw(self):
        """Resume the clock as if the pause never happened."""
        if self.frozen_at is not None:
            gap = time.monotonic() - self.frozen_at
            self.started += gap
            self.touched += gap
            self.frozen_at = None

    def step_percent(self, now):
        if self.step == "summary":
            return min(ESTIMATE_CAP, (now - self.started) / SUMMARY_TYPICAL_SEC * 100)
        return self.percent

    def stalled(self, now):
        return self.frozen_at is None and now - self.touched >= STALL_AFTER[self.step]


def overall_percent(steps, live, now):
    done = sum(WEIGHTS[s] for s, state in steps.items() if state == "done")
    if live and steps.get(live.step) != "done":
        done += WEIGHTS[live.step] * (live.step_percent(now) or 0) / 100
    return min(100, int(done))


def bar(percent):
    filled = percent * BAR_CELLS // 100
    return "█" * filled + "░" * (BAR_CELLS - filled) + f" {percent}%"


def step_text(mark, live, now):
    """The running step's cell: its percent when there is one, else the plain mark."""
    percent = live.step_percent(now) if live else None
    if percent is None:
        return mark
    return f"약 {int(percent)}%" if live.step in ESTIMATED else f"{int(percent)}%"


def duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}분 {seconds}초" if minutes else f"{seconds}초"


def message(base, live, now):
    if not live:
        return base
    if live.frozen_at is not None:
        return f"{base} · 일시정지"
    silent = now - live.touched
    if live.stalled(now):
        return f"{base} · {duration(silent)}째 신호 없음, 멈췄을 수 있어요"
    text = f"{base} · {duration(now - live.started)} 경과"
    return f"{text} · 마지막 신호 {duration(silent)} 전" if silent >= MENTION_SILENCE_AFTER else text
