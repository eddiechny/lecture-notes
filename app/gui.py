"""The window: drop lecture files, watch each step, retry or open the result."""
import ctypes
import os
import queue
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import DND_FILES, TkinterDnD

from . import config, media, notion, proc, progress
from .pipeline import STEPS, Manager

FONT = "Malgun Gothic"
MARKS = {"pending": "·", "running": "진행 중", "done": "✓", "failed": "✕", "skipped": "–"}
STATUS = {"waiting": "대기", "running": "진행 중", "done": "완료", "failed": "실패", "silent": "건너뜀", "interrupted": "멈춤"}
LANGUAGES = {"자동 판별": "auto", "한국어": "ko", "영어": "en"}
DEVICES = {"자동 (GPU 우선)": "auto", "GPU": "GPU", "CPU": "CPU"}
ADD_SUBJECT = "+ 과목 추가"
NOTION_HELP = ("1. notion.so/profile/integrations 에서 새 내부 통합을 만들고 토큰을 복사합니다.\n"
               "2. 노션의 '강의' 페이지 오른쪽 위 ··· → 연결 → 방금 만든 통합을 추가합니다.\n"
               "3. 아래에 토큰을 붙여 넣고 저장합니다.")


class App:
    def __init__(self):
        self.root = TkinterDnD.Tk()
        self.root.title("강의 노트")
        self.scale = self.root.winfo_fpixels("1i") / 96  # fonts follow the Windows display scale; pixel sizes must too
        width = min(int(1180 * self.scale), int(self.root.winfo_screenwidth() * 0.95))
        height = min(int(680 * self.scale), int(self.root.winfo_screenheight() * 0.9))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(int(820 * self.scale), int(520 * self.scale))
        self.root.option_add("*Font", (FONT, 10))
        ttk.Style().configure("Treeview", rowheight=int(30 * self.scale), font=(FONT, 10))
        ttk.Style().configure("Treeview.Heading", font=(FONT, 10))
        self.events = queue.Queue()
        self.rows = {}  # tree row id -> job
        self.manager = Manager(on_change=lambda j: self.events.put(("job", j)),
                               on_log=lambda line: self.events.put(("log", line)))
        self._build()
        for job in self.manager.jobs.values():
            self._show(job)
        self._refresh_buttons()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(150, self._drain)
        self.root.after(1000, self._tick)

    def _build(self):
        top = ttk.Frame(self.root, padding=(14, 12, 14, 6))
        top.pack(fill="x")
        ttk.Label(top, text="과목").pack(side="left")
        self.subject = ttk.Combobox(top, state="readonly", width=18)
        self.subject.pack(side="left", padx=(6, 12))
        self.subject.bind("<<ComboboxSelected>>", self._subject_chosen)
        self._reload_subjects()
        ttk.Button(top, text="파일 추가", command=self._pick).pack(side="left")
        ttk.Button(top, text="설정", command=lambda: Settings(self)).pack(side="right")
        ttk.Button(top, text="과목 관리", command=lambda: Subjects(self)).pack(side="right", padx=6)
        self.watch = tk.BooleanVar(value=self.manager.settings["watch"])
        ttk.Checkbutton(top, text="과목의 mp4 폴더 자동 감지", variable=self.watch,
                        command=lambda: self.manager.set_watch(self.watch.get())).pack(side="right", padx=12)

        drop = tk.Label(self.root, text="강의 영상이나 음성 파일을 여기로 끌어다 놓으세요",
                        bg="#eef2f7", fg="#44546a", height=4, relief="groove", bd=1)
        drop.pack(fill="x", padx=14, pady=6)

        middle = ttk.Frame(self.root)
        middle.pack(fill="both", expand=True, padx=14)
        columns = ("name", "subject", *STEPS, "progress", "status", "message")
        self.tree = ttk.Treeview(middle, columns=columns, show="headings", selectmode="browse")
        headings = {"name": ("강의", 170), "subject": ("과목", 110), "convert": ("변환", 66), "transcribe": ("전사", 66),
                    "summary": ("요약", 66), "notion": ("노션", 66), "progress": ("전체 진행", 150),
                    "status": ("상태", 70), "message": ("내용", 330)}
        for col, (label, width) in headings.items():
            self.tree.heading(col, text=label)
            self.tree.column(col, width=int(width * self.scale), anchor="w" if col in ("name", "subject", "message") else "center",
                             stretch=col == "message")
        bar = ttk.Scrollbar(middle, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.tree.tag_configure("failed", foreground="#b3261e")
        self.tree.tag_configure("done", foreground="#1b6e3c")
        self.tree.tag_configure("stalled", foreground="#b26a00")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self._refresh_buttons())
        self.tree.bind("<Double-1>", lambda _: self._open_notion())

        actions = ttk.Frame(self.root, padding=(14, 8))
        actions.pack(fill="x")
        self.buttons = {}
        for key, label, command in (("pause", "일시정지", self._toggle_pause), ("retry", "다시 시도", self._retry), ("again", "요약부터 다시", self._again),
                                    ("notion", "노션 열기", self._open_notion), ("folder", "파일 폴더 열기", self._open_folder),
                                    ("clear", "목록 비우기", self._clear)):
            self.buttons[key] = ttk.Button(actions, text=label, command=command)
            self.buttons[key].pack(side="left", padx=(0, 6))
        self.usage = ttk.Label(actions, text="", foreground="#44546a")
        self.usage.pack(side="right")
        self.model = ttk.Button(actions, text=f"요약 모델: {self.manager.model_name()}", command=self._toggle_model)
        self.model.pack(side="right", padx=(0, 12))

        self.log = tk.Text(self.root, height=7, state="disabled", wrap="word", bg="#fafafa", relief="flat", font=(FONT, 9))
        self.log.pack(fill="x", padx=14, pady=(0, 12))

        for widget in (self.root, drop, self.tree):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._dropped)

    def _reload_subjects(self, select=None):
        names = [s.name for s in self.manager.subjects]
        self.subject["values"] = [*names, ADD_SUBJECT]
        if select:
            self.subject.set(select)
        elif self.subject.get() not in names:
            self.subject.set(names[0] if names else "")
        self.chosen_subject = self.subject.get()

    def _subject_chosen(self, _):
        if self.subject.get() != ADD_SUBJECT:
            self.chosen_subject = self.subject.get()
            return
        self.subject.set(self.chosen_subject)  # the add entry is an action, never the current subject
        self.root.after_idle(lambda: AddSubject(self))

    # --- adding files ----------------------------------------------------------
    def _dropped(self, event):
        self._add(self.root.tk.splitlist(event.data))

    def _pick(self):
        kinds = " ".join(f"*{e}" for e in sorted(media.VIDEO | media.AUDIO))
        self._add(filedialog.askopenfilenames(title="강의 파일 선택", filetypes=[("강의 파일", kinds)]))

    def _add(self, paths):
        for raw in paths:
            path = Path(raw)
            files = [p for p in sorted(path.iterdir()) if p.is_file()] if path.is_dir() else [path]
            for file in files:
                job, reason = self.manager.add(file, self.subject.get())
                if not job:
                    self._write_log(reason)

    # --- showing state ---------------------------------------------------------
    def _drain(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "job":
                self._show(value)
            else:
                self._write_log(value)
        percent = self.manager.codex_percent
        self.usage["text"] = f"Codex 사용량 {percent:.0f}%" if percent is not None else ""
        self.root.after(150, self._drain)

    def _tick(self):
        for job in list(self.rows.values()):
            if job.status == "running":
                self._show(job)
        self.root.after(1000, self._tick)

    def _row(self, job):
        return next((iid for iid, j in self.rows.items() if j.id == job.id), None)

    def _show(self, job):
        iid = self._row(job)
        if job.id not in self.manager.jobs:
            if iid:
                self.tree.delete(iid)
                del self.rows[iid]
            self._refresh_buttons()
            return
        now = time.monotonic()
        live = self.manager.live.get(job.id) if job.status == "running" else None
        cells = (progress.step_text(MARKS[job.steps[s]], live if live and live.step == s else None, now) for s in STEPS)
        overall = "" if job.status == "silent" else progress.bar(progress.overall_percent(job.steps, live, now))
        values = (job.name, job.subject, *cells, overall, STATUS[job.status], progress.message(job.message, live, now))
        tags = ("stalled",) if live and live.stalled(now) else (job.status,) if job.status in ("failed", "done") else ()
        if iid:
            self.tree.item(iid, values=values, tags=tags)
        else:
            iid = self.tree.insert("", "end", values=values, tags=tags)
            self.rows[iid] = job
        self._refresh_buttons()

    def _write_log(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _selected(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def _refresh_buttons(self):
        job = self._selected()
        idle = bool(job) and not self.manager.active(job)
        paused = proc.is_paused()
        self.buttons["pause"]["text"] = "다시 시작" if paused else "일시정지"
        enabled = {"pause": paused or self.manager.any_active(), "retry": idle and job.status in ("failed", "interrupted"),
                   "again": idle and job.steps["transcribe"] == "done",
                   "notion": bool(job and job.url), "folder": bool(job),
                   "clear": any(not self.manager.active(j) for j in self.rows.values())}
        for key, button in self.buttons.items():
            button.state(["!disabled" if enabled[key] else "disabled"])

    # --- row actions -----------------------------------------------------------
    def _toggle_model(self):
        self.manager.next_model()
        self.model["text"] = f"요약 모델: {self.manager.model_name()}"

    def _toggle_pause(self):
        (self.manager.resume if proc.is_paused() else self.manager.pause)()
        for job in list(self.rows.values()):
            self._show(job)
        self._refresh_buttons()

    def _retry(self):
        self.manager.retry(self._selected())

    def _again(self):
        job = self._selected()
        if messagebox.askokcancel("요약부터 다시", f"'{job.name}'을 다시 요약하고 노션 페이지 내용을 새 요약으로 바꿀까요?"):
            self.manager.resummarize(job)

    def _open_notion(self):
        job = self._selected()
        if job and job.url:
            webbrowser.open(job.url)

    def _open_folder(self):
        job = self._selected()
        if job:
            os.startfile(Path(job.source).parent)

    def _clear(self):
        if messagebox.askokcancel("목록 비우기", "처리가 끝난 강의를 목록에서 모두 지울까요?\n"
                                  "진행 중이거나 대기 중인 강의는 남아요. 영상 파일과 노션 페이지는 지워지지 않아요."):
            self.manager.clear()

    def _close(self):
        if self.manager.any_active() and not messagebox.askokcancel(
                "닫기", "아직 처리 중인 강의가 있어요. 닫으면 멈추고, 다음에 다시 시도로 이어갈 수 있어요. 닫을까요?"):
            return
        proc.kill_all()
        self.root.destroy()


class Dialog(tk.Toplevel):
    def __init__(self, app, title):
        super().__init__(app.root)
        self.app, self.manager = app, app.manager
        self.title(title)
        self.transient(app.root)
        self.grab_set()
        self.body = ttk.Frame(self, padding=16)
        self.body.pack(fill="both", expand=True)


class Settings(Dialog):
    def __init__(self, app):
        super().__init__(app, "설정")
        env = config.load_env()
        ttk.Label(self.body, text=NOTION_HELP, justify="left").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        self.token = self._secret(1, "노션 토큰", env.get("NOTION_TOKEN", ""))
        self.check = ttk.Button(self.body, text="연결 확인", command=self._test)
        self.check.grid(row=1, column=2, padx=(6, 0))
        self.result = ttk.Label(self.body, text="")
        self.result.grid(row=2, column=1, columnspan=2, sticky="w")
        ttk.Label(self.body, text="전사 장치").grid(row=3, column=0, sticky="w", pady=6)
        current = next(k for k, v in DEVICES.items() if v == self.manager.settings["device"])
        self.device = ttk.Combobox(self.body, state="readonly", values=list(DEVICES), width=20)
        self.device.set(current)
        self.device.grid(row=3, column=1, sticky="w")
        ttk.Label(self.body, text="요약은 Codex → Claude 순서로 시도해요. 아래 키를 넣으면 둘 다 안 될 때만 키를 씁니다(요금 발생).",
                  wraplength=560, justify="left").grid(row=4, column=0, columnspan=3, sticky="w", pady=(12, 4))
        self.api_key = self._secret(5, "Claude API 키 (선택)", env.get("ANTHROPIC_API_KEY", ""))
        ttk.Button(self.body, text="저장", command=self._save).grid(row=6, column=2, sticky="e", pady=(14, 0))

    def _secret(self, row, label, value):
        ttk.Label(self.body, text=label).grid(row=row, column=0, sticky="w", pady=6, padx=(0, 10))
        entry = ttk.Entry(self.body, show="•", width=48)
        entry.insert(0, value)
        entry.grid(row=row, column=1, sticky="we")
        return entry

    def _test(self):
        token = self.token.get().strip()
        self.result["text"] = "확인 중…"

        def work():
            try:
                message = f"연결됨: {notion.Notion(token).bot_name()}"
            except notion.NotionError as e:
                message = str(e)
            self.after(0, lambda: self.result.configure(text=message))
        threading.Thread(target=work, daemon=True).start()

    def _save(self):
        config.save_env(NOTION_TOKEN=self.token.get(), ANTHROPIC_API_KEY=self.api_key.get())
        self.manager.settings["device"] = DEVICES[self.device.get()]
        config.save_settings(self.manager.settings)
        self.destroy()


class AddSubject(Dialog):
    def __init__(self, app):
        super().__init__(app, "과목 추가")
        ttk.Label(self.body, text="과목 이름").grid(row=0, column=0, padx=(0, 10))
        self.name = ttk.Entry(self.body, width=30)
        self.name.grid(row=0, column=1)
        self.name.bind("<Return>", lambda _: self._submit())
        self.name.focus_set()
        self.add = ttk.Button(self.body, text="추가", command=self._submit)
        self.add.grid(row=0, column=2, padx=(6, 0))
        self.result = ttk.Label(self.body, text="폴더와 노션 페이지는 자동으로 만들어져요.", wraplength=int(420 * app.scale), justify="left")
        self.result.grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))

    def _submit(self):
        if self.add.instate(["disabled"]):
            return
        name = self.name.get()
        self.add.state(["disabled"])
        self.result["text"] = "만드는 중…"
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # the worker reports back to this window

        def work():
            try:
                subject, error = self.manager.add_subject(name), ""
            except Exception as e:  # shown to the user; an escaped error would leave the window stuck
                subject, error = None, str(e)
            self.after(0, lambda: self._finished(subject, error))
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, subject, error):
        if subject:
            self.app._reload_subjects(select=subject.name)
            self.destroy()
            return
        self.result["text"] = error
        self.add.state(["!disabled"])
        self.protocol("WM_DELETE_WINDOW", self.destroy)


class Subjects(Dialog):
    def __init__(self, app):
        super().__init__(app, "과목 관리")
        self.listbox = tk.Listbox(self.body, width=20, height=12, exportselection=False)
        self.listbox.grid(row=0, column=0, rowspan=7, sticky="ns", padx=(0, 14))
        self.listbox.bind("<<ListboxSelect>>", lambda _: self._load())
        self.fields = {}
        for row, (key, label) in enumerate((("name", "과목 이름"), ("folder", "폴더"), ("notion", "노션 페이지 주소"),
                                            ("context", "강의 안내 (교재 등)"), ("fixes", "자주 틀리는 말"))):
            ttk.Label(self.body, text=label).grid(row=row, column=1, sticky="w", pady=4, padx=(0, 10))
            self.fields[key] = ttk.Entry(self.body, width=54)
            self.fields[key].grid(row=row, column=2, sticky="we")
        ttk.Button(self.body, text="찾기", command=self._browse).grid(row=1, column=3, padx=(6, 0))
        ttk.Label(self.body, text="언어").grid(row=5, column=1, sticky="w", pady=4)
        self.language = ttk.Combobox(self.body, state="readonly", values=list(LANGUAGES), width=12)
        self.language.grid(row=5, column=2, sticky="w")
        buttons = ttk.Frame(self.body)
        buttons.grid(row=6, column=1, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="새 과목", command=self._new).pack(side="left", padx=4)
        ttk.Button(buttons, text="삭제", command=self._delete).pack(side="left", padx=4)
        ttk.Button(buttons, text="저장", command=self._save).pack(side="left", padx=4)
        self.current = None
        self._fill_list()
        self._new()

    def _fill_list(self):
        self.listbox.delete(0, "end")
        for subject in self.manager.subjects:
            self.listbox.insert("end", subject.name)

    def _set(self, key, value):
        self.fields[key].delete(0, "end")
        self.fields[key].insert(0, value)

    def _new(self):
        self.current = None
        self.listbox.selection_clear(0, "end")
        for key in self.fields:
            self._set(key, "")
        self.language.set("자동 판별")

    def _load(self):
        selection = self.listbox.curselection()
        if not selection:
            return
        self.current = self.manager.subjects[selection[0]]
        for key, value in (("name", self.current.name), ("folder", self.current.folder), ("notion", self.current.notion_page_id),
                           ("context", self.current.context), ("fixes", self.current.fixes)):
            self._set(key, value)
        self.language.set(next(k for k, v in LANGUAGES.items() if v == self.current.language))

    def _browse(self):
        chosen = filedialog.askdirectory(parent=self, title="과목 폴더 선택")
        if chosen:
            self._set("folder", str(Path(chosen)))

    def _save(self):
        name, folder = self.fields["name"].get().strip(), self.fields["folder"].get().strip()
        page_id = config.parse_page_id(self.fields["notion"].get())
        taken = any(s.name == name and s is not self.current for s in self.manager.subjects)
        if not name or not folder or not page_id or taken:
            reason = "같은 이름의 과목이 이미 있어요." if taken else "이름, 폴더, 노션 페이지 주소를 모두 넣어 주세요."
            messagebox.showerror("과목 저장", reason, parent=self)
            return
        values = {"name": name, "folder": folder, "notion_page_id": page_id, "language": LANGUAGES[self.language.get()],
                  "context": self.fields["context"].get().strip(), "fixes": self.fields["fixes"].get().strip()}
        if self.current and name != self.current.name and any(j.subject == self.current.name for j in self.manager.jobs.values()):
            messagebox.showerror("과목 저장", "목록에 이 과목의 강의가 있어서 이름은 바꿀 수 없어요.", parent=self)
            return
        if self.current:
            self.current.__dict__.update(values)
        else:
            self.manager.subjects.append(config.Subject(**values))
        config.save_subjects(self.manager.subjects)
        self._fill_list()
        self.app._reload_subjects()
        self._new()

    def _delete(self):
        if self.current and messagebox.askokcancel("삭제", f"'{self.current.name}' 과목을 목록에서 뺄까요? 파일과 노션은 그대로예요.", parent=self):
            self.manager.subjects.remove(self.current)
            config.save_subjects(self.manager.subjects)
            self._fill_list()
            self.app._reload_subjects()
            self._new()


def main():
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(config.APP_ID)  # must precede the first window
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    App().root.mainloop()


if __name__ == "__main__":
    main()
