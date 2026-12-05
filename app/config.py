"""Paths, subjects, settings and secrets. Secrets live only in the git-ignored .env."""
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LECTURES = DATA / "lectures"
MODEL_DIR = ROOT / "models" / "whisper-large-v3-turbo-int8-ov"
MODEL_REPO = "OpenVINO/whisper-large-v3-turbo-int8-ov"
PROMPTS = ROOT / "prompts"
SUBJECTS_FILE = ROOT / "subjects.json"
SETTINGS_FILE = DATA / "settings.json"
ENV_FILE = ROOT / ".env"
APP_ID = "AgentHQ.LectureNotes"  # ties the window to its shortcut so a taskbar pin relaunches the app, not bare Python

DEFAULT_SETTINGS = {
    "device": "auto",  # auto = GPU if present, else CPU
    "codex_model": "gpt-6.1-sol",
    "codex_effort": "medium",
    "claude_model": "sonnet",
    "summary_workers": 2,
    "watch": False,
}


@dataclass
class Subject:
    name: str
    folder: str
    notion_page_id: str
    language: str = "auto"
    context: str = ""
    fixes: str = ""


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_subjects():
    return [Subject(**s) for s in json.loads(SUBJECTS_FILE.read_text(encoding="utf-8"))]


def save_subjects(subjects):
    write_atomic(SUBJECTS_FILE, json.dumps([asdict(s) for s in subjects], ensure_ascii=False, indent=2) + "\n")


CODE_CHOSEN = ("codex_model", "codex_effort")  # set here and by the model button, never remembered, so a new default reaches every PC


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        settings.update({k: v for k, v in saved.items() if k not in CODE_CHOSEN})
    return settings


def save_settings(settings):
    write_atomic(SETTINGS_FILE, json.dumps({k: v for k, v in settings.items() if k not in CODE_CHOSEN}, ensure_ascii=False, indent=2))


def load_env():
    env = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                env[key.strip()] = value.strip()
    return env


def save_env(**values):
    env = load_env()
    for key, value in values.items():
        if value:
            env[key] = value.strip()
        else:
            env.pop(key, None)
    write_atomic(ENV_FILE, "".join(f"{k}={v}\n" for k, v in env.items()))


def parse_page_id(text):
    """Accept a Notion URL or a raw id, return the 32-character id, or '' if there is none."""
    path = text.strip().split("?")[0].replace("-", "")
    found = re.findall(r"[0-9a-fA-F]{32}", path)
    return found[-1].lower() if found else ""
