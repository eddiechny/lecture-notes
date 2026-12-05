"""The job queue: file -> mp3 -> transcript -> summary -> Notion, resumable at every step.

One thread does the GPU work so transcriptions never overlap; a small pool does summaries and uploads.
"""
import json
import queue
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config, media, notion, proc, progress, summarize, text

STEPS = ("convert", "transcribe", "summary", "notion")
JOBS_FILE = config.DATA / "jobs.json"
WATCH_FILE = config.DATA / "watch_seen.json"
WATCH_EVERY = 15
TRANSCRIBE_TIMEOUT = 2 * 60 * 60


class Silent(Exception):
    """The lecture has no sound, so there is nothing to transcribe."""


@dataclass
class Job:
    id: str
    subject: str
    name: str
    source: str
    mp3: str = ""
    status: str = "waiting"  # waiting | running | done | failed | silent | interrupted
    message: str = ""
    url: str = ""
    language: str = ""
    engine: str = ""
    overwrite: bool = False
    warnings: list = field(default_factory=list)
    steps: dict = field(default_factory=lambda: {s: "pending" for s in STEPS})


def ensure_model(log):
    marker = config.MODEL_DIR / ".complete"
    if marker.exists():
        return
    from huggingface_hub import snapshot_download
    log("전사 모델을 처음 한 번 내려받아요 (약 790MB).")
    snapshot_download(config.MODEL_REPO, local_dir=config.MODEL_DIR)
    marker.write_text("ok", encoding="utf-8")


class Manager:
    def __init__(self, on_change=lambda job: None, on_log=lambda line: None):
        self.on_change, self.on_log = on_change, on_log
        self.settings = config.load_settings()
        self.subjects = config.load_subjects()
        self.lock = threading.Lock()
        self.jobs = self._load()
        self.live = {}  # job id -> progress.Live for the step running right now; never saved
        self.choice = 0  # index into summarize.CHOICES; every launch starts back on the first
        self.prep_queue, self.post_queue = queue.Queue(), queue.Queue()
        self.codex_percent = None
        self._stable = {}
        threading.Thread(target=self._loop, args=(self.prep_queue, self._prep), daemon=True).start()
        for _ in range(max(1, int(self.settings["summary_workers"]))):
            threading.Thread(target=self._loop, args=(self.post_queue, self._post), daemon=True).start()
        threading.Thread(target=self._watch_loop, daemon=True).start()

    # --- state ---------------------------------------------------------------
    def _load(self):
        if not JOBS_FILE.exists():
            return {}
        jobs = {j["id"]: Job(**j) for j in json.loads(JOBS_FILE.read_text(encoding="utf-8"))}
        for job in jobs.values():  # anything cut off by closing the app waits for a retry click
            if job.status in ("waiting", "running"):
                job.status, job.message = "interrupted", "앱이 닫혀서 멈췄어요. 다시 시도를 눌러 주세요."
                job.steps = {s: "pending" if v == "running" else v for s, v in job.steps.items()}
        return jobs

    def _save(self, job):
        with self.lock:
            payload = json.dumps([asdict(j) for j in self.jobs.values()], ensure_ascii=False, indent=1)
            config.write_atomic(JOBS_FILE, payload)
        self.on_change(job)

    def log(self, message):
        line = time.strftime("%H:%M:%S ") + message
        config.DATA.mkdir(parents=True, exist_ok=True)
        with open(config.DATA / "app.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
        self.on_log(line)

    def subject(self, name):
        return next((s for s in self.subjects if s.name == name), None)

    def subject_of_path(self, path):
        resolved = Path(path).resolve()
        for s in self.subjects:
            if Path(s.folder).resolve() in resolved.parents:
                return s
        return None

    def add_subject(self, name):
        """Create the Notion page and folder for a new subject next to the existing ones, then save it."""
        name = name.strip()
        if not name or name.endswith(".") or set(name) & set('\\/:*?"<>|'):
            raise ValueError('과목 이름을 넣어 주세요. \\ / : * ? " < > | 는 쓸 수 없고, 마침표로 끝날 수 없어요.')
        if self.subject(name):
            raise ValueError("같은 이름의 과목이 이미 있어요.")
        if not self.subjects:
            raise ValueError("기준이 될 과목이 없어요. 과목 관리에서 첫 과목을 직접 넣어 주세요.")
        sibling = self.subjects[0]
        page_id = notion.Notion(config.load_env().get("NOTION_TOKEN", "")).subject_page(sibling.notion_page_id, name)
        folder = Path(sibling.folder).parent / name
        (folder / "mp4").mkdir(parents=True, exist_ok=True)
        self.subjects.append(config.Subject(name=name, folder=str(folder), notion_page_id=page_id))
        config.save_subjects(self.subjects)
        return self.subjects[-1]

    def folder(self, job):
        path = config.LECTURES / job.subject / job.name
        path.mkdir(parents=True, exist_ok=True)
        return path

    # --- queue actions -------------------------------------------------------
    def add(self, path, subject_name):
        """Queue a file. Returns (job, None), or (None, reason) when it can't be queued."""
        path = Path(path)
        if path.suffix.lower() not in media.VIDEO | media.AUDIO:
            return None, f"영상·음성 파일이 아니에요: {path.name}"
        subject = self.subject_of_path(path) or self.subject(subject_name)
        if not subject:
            return None, "과목을 먼저 골라 주세요."
        job_id = f"{subject.name}/{path.stem}"
        job = Job(id=job_id, subject=subject.name, name=path.stem, source=str(path))
        with self.lock:  # the GUI and the folder watcher can add the same file at the same moment
            if job_id in self.jobs:
                return None, f"이미 목록에 있어요: {path.stem}"
            self.jobs[job_id] = job
        self._save(job)
        self._enqueue(job)
        return job, None

    def _enqueue(self, job):
        job.status, job.message = "waiting", "대기 중"
        self._save(job)
        needs_gpu = job.steps["convert"] != "done" or job.steps["transcribe"] != "done"
        (self.prep_queue if needs_gpu else self.post_queue).put(job)

    def active(self, job):
        return job.status in ("waiting", "running")

    def any_active(self):
        return any(self.active(j) for j in self.jobs.values())

    def retry(self, job):
        if not self.active(job):
            job.steps = {s: "pending" if v != "done" else v for s, v in job.steps.items()}
            self._enqueue(job)

    def resummarize(self, job):
        """Write a new summary and replace the Notion page with it."""
        if not self.active(job) and job.steps["transcribe"] == "done":
            job.steps.update(summary="pending", notion="pending")
            job.overwrite, job.url = True, ""
            self._enqueue(job)

    def next_model(self):
        self.choice = (self.choice + 1) % len(summarize.CHOICES)
        self.log(f"이제부터 시작하는 요약은 {self.model_name()} 모델을 써요.")

    def model_name(self):
        return summarize.model_name(summarize.CHOICES[self.choice])

    def pause(self):
        proc.pause()
        for live in list(self.live.values()):
            if live.step in progress.LOCAL_STEPS:
                live.freeze()
        self.log("일시정지: 변환·전사를 멈췄어요. 이미 시작한 요약은 끝까지 진행되고, 다음 단계는 시작하지 않아요.")

    def resume(self):
        for live in list(self.live.values()):
            live.thaw()
        proc.resume()
        self.log("다시 시작했어요.")

    def clear(self):
        """Forget every job that isn't queued or running. Files and Notion pages stay."""
        for job in list(self.jobs.values()):
            if not self.active(job):
                del self.jobs[job.id]
                self._save(job)

    # --- workers -------------------------------------------------------------
    def _loop(self, q, work):
        while True:
            job = q.get()
            job.status = "running"
            try:
                work(job)
            except Silent as e:
                job.status, job.message = "silent", str(e)
                job.steps = {s: "skipped" if v != "done" else v for s, v in job.steps.items()}
                self.log(f"{job.name}: {e}")
                self._save(job)
            except Exception as e:  # any failure stays on this job; the queue keeps going
                for step in STEPS:
                    if job.steps[step] == "running":
                        job.steps[step] = "failed"
                job.status, job.message = "failed", str(e)
                self.log(f"{job.name}: 실패 — {e}")
                self._save(job)
            finally:
                self.live.pop(job.id, None)

    def _begin(self, job, step, message):
        if proc.is_paused():
            job.message = "일시정지 중: 다시 시작하면 이어져요"
            self._save(job)
            proc.wait_resumed()
        job.steps[step], job.message = "running", message
        live = self.live[job.id] = progress.Live(step)
        if proc.is_paused() and step in progress.LOCAL_STEPS:  # the pause landed just after the wait above
            live.freeze()
        self._save(job)

    def _end(self, job, step):
        job.steps[step] = "done"
        self.live.pop(job.id, None)
        self._save(job)

    def _prep(self, job):
        subject = self.subject(job.subject)
        if job.steps["convert"] != "done":
            self._begin(job, "convert", "음성으로 변환 중")
            self._convert(job, subject)
            self._end(job, "convert")
        if job.steps["transcribe"] != "done":
            self._begin(job, "transcribe", "GPU로 전사 중")
            self._transcribe(job, subject)
            self._end(job, "transcribe")
        job.message = "요약 차례를 기다리는 중"
        self._save(job)
        self.post_queue.put(job)

    def _convert(self, job, subject):
        source = media.place_source(job.source, subject.folder)
        job.source = str(source)
        duration, has_audio = media.probe(source)
        if not has_audio:
            raise Silent("소리가 없는 영상이라 건너뛰었어요.")
        if source.suffix.lower() in media.VIDEO:
            mp3 = Path(subject.folder) / "mp3" / f"{source.stem}.mp3"
            if not media.reusable_mp3(mp3, source, duration):
                media.to_mp3(source, mp3, self.live[job.id].touch)
            job.mp3 = str(mp3)
        else:
            job.mp3 = str(source)

    def _transcribe(self, job, subject):
        ensure_model(self.log)
        folder = self.folder(job)
        pcm, out = folder / "audio.pcm", folder / "transcript.json"
        try:
            media.to_pcm(job.mp3, pcm)
            device = self.settings["device"]
            worker = Path(__file__).with_name("transcribe_worker.py")
            live = self.live[job.id]

            def on_line(line):
                live.touch(int(line.split()[1]) if line.startswith("PROGRESS ") else None)
            proc.run([sys.executable.replace("pythonw.exe", "python.exe"), str(worker), str(config.MODEL_DIR),
                      str(pcm), str(out), device, subject.language], timeout=TRANSCRIBE_TIMEOUT, on_line=on_line, pausable=True)
        finally:
            pcm.unlink(missing_ok=True)
        result = json.loads(out.read_text(encoding="utf-8"))
        meta = result["meta"]
        if meta.get("silent"):
            raise Silent("소리가 거의 없는 파일이라 건너뛰었어요.")
        job.language = meta["language"]
        job.warnings = text.check_transcript(result["segments"], meta["duration"], meta["loud"])
        (folder / "script.md").write_text(text.script_markdown(result["segments"]), encoding="utf-8")
        self.log(f"{job.name}: 전사 끝 ({meta['device']}, {meta['language']}, {meta['elapsed']:.0f}초, "
                 f"구간 다시 전사 {meta['holes_refilled']}곳)")
        for warning in job.warnings:
            self.log(f"{job.name}: 확인 필요 — {warning}")

    def _post(self, job):
        folder = self.folder(job)
        subject = self.subject(job.subject)
        if job.steps["summary"] != "done":
            self._begin(job, "summary", "요약 중")
            live = self.live[job.id]
            job.engine = summarize.summarize(subject, job.name, folder, self.settings, self.log, lambda _line: live.touch(),
                                             choice=self.choice)
            self._end(job, "summary")
            self._report_codex_usage()
        self._begin(job, "notion", "노션에 올리는 중")
        content = text.notion_content((folder / "summary.md").read_text(encoding="utf-8-sig"),
                                      (folder / "script.md").read_text(encoding="utf-8-sig"))
        (folder / "notion.md").write_text(content, encoding="utf-8")
        client = notion.Notion(config.load_env().get("NOTION_TOKEN", ""))
        job.url, created = client.publish(subject.notion_page_id, job.name, content, overwrite=job.overwrite)
        job.overwrite = False
        job.steps["notion"] = "done"
        job.status = "done"
        job.message = "완료" if created else "노션에 같은 제목이 이미 있어 그대로 뒀어요."
        if job.warnings:
            job.message += " (전사 확인 필요)"
        self.log(f"{job.name}: {job.message} {job.url}")
        self._save(job)

    def _report_codex_usage(self):
        used = summarize.codex_used()
        if used is None:
            return
        self.codex_percent = used
        if used >= summarize.USAGE_WARN_PERCENT:
            self.log(f"Codex 사용량 {used:.0f}%: 곧 소진되면 Claude로 자동으로 넘어가요.")

    # --- folder watching -----------------------------------------------------
    def _watch_targets(self):
        return [(s, p) for s in self.subjects for p in (Path(s.folder) / "mp4").glob("*.mp4")]

    def set_watch(self, enabled):
        if enabled:  # only files that arrive from now on count, never the existing archive
            config.write_atomic(WATCH_FILE, json.dumps([str(p) for _, p in self._watch_targets()], ensure_ascii=False))
        self._stable.clear()
        self.settings["watch"] = enabled
        config.save_settings(self.settings)

    def scan_watch(self):
        seen = set(json.loads(WATCH_FILE.read_text(encoding="utf-8"))) if WATCH_FILE.exists() else set()
        for subject, path in self._watch_targets():
            key = str(path)
            if key in seen:
                continue
            size = path.stat().st_size
            if self._stable.get(key) != size:  # still growing, or first sighting
                self._stable[key] = size
                continue
            seen.add(key)
            config.write_atomic(WATCH_FILE, json.dumps(sorted(seen), ensure_ascii=False))
            job, reason = self.add(path, subject.name)
            self.log(f"폴더에서 새 강의 발견: {path.name}" if job else f"{path.name}: {reason}")

    def _watch_loop(self):
        while True:
            time.sleep(WATCH_EVERY)
            if self.settings["watch"]:
                try:
                    self.scan_watch()
                except (OSError, ValueError) as e:
                    self.log(f"폴더 감지 오류: {e}")
