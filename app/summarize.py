"""Write summary.md with the chosen model (Codex, or Gemini first when picked), then Codex, then Claude; an API key is only ever used if the user saved one."""
import json
import os
import shutil
from pathlib import Path

from .config import PROMPTS, load_env
from .proc import run
from .text import valid_summary

TIMEOUT = 40 * 60
USAGE_WARN_PERCENT = 70
# the model button cycles through these; every launch starts on the first
CHOICES = [
    {"codex_model": "gpt-6.1-sol", "codex_effort": "medium", "detailed": False},  # first in every 2026-11 blind comparison
    # best on concept lectures in the 2026-11-23 comparison, but leaves worked calculations uncomputed
    {"gemini_model": "gemini-4-neon-high", "detailed": False},
    {"codex_model": "gpt-6.2-sol", "codex_effort": "medium", "detailed": False},
    {"codex_model": "gpt-6.1-terra", "codex_effort": "medium", "detailed": True},  # about 80% fewer credits than 6.1 Sol
]
FALLBACK_CODEX = CHOICES[0]  # what Codex runs when a Gemini summary fails
# Terra writes much shorter summaries without this; Sol doesn't need it
DETAIL = ("- 분량을 줄이지 않는다. 전사본에 나온 설명·조건·사례·수치를 빠뜨리지 않고, 짧게 요약하려고 생략하지 않는다. "
          "예제는 주어진 값, 세운 식, 중간 계산, 구한 결과 전부를 단계별로 적고, 합계와 최종값은 다시 계산해 검산한다. "
          "시점별·항목별로 나열된 내용은 모두 적는다.\n")


def model_name(settings):
    """'gpt-6.2-sol' with 'medium' -> '6.2 Sol medium'; 'gemini-4-neon-high' -> 'Gemini Neon high'."""
    if settings.get("gemini_model"):
        family, effort = settings["gemini_model"].split("-")[-2:]
        return f"Gemini {family.capitalize()} {effort}"
    version, _, family = settings["codex_model"].removeprefix("gpt-").rpartition("-")
    return f"{version} {family.capitalize()} {settings['codex_effort']}"


def build_prompt(subject, name, detailed=False):
    fixes = f" 이 과목에서 자주 나오는 오류: {subject.fixes}." if subject.fixes else ""
    template = (PROMPTS / "summary.txt").read_text(encoding="utf-8")
    return (template.replace("[[subject]]", subject.name).replace("[[name]]", name)
            .replace("[[context]]", subject.context).replace("[[fixes]]", fixes)
            .replace("[[detail]]", DETAIL if detailed else ""))


def _codex(prompt, folder, settings, on_line):
    # the prompt goes through stdin: codex.cmd cuts multi-line arguments at the first newline
    run(["codex.cmd", "exec", "--skip-git-repo-check", "-s", "workspace-write", "-C", str(folder),
         "-m", settings["codex_model"], "-c", f'model_reasoning_effort="{settings["codex_effort"]}"',
         "-c", "features.fast_mode=false", "-"], input=prompt, timeout=TIMEOUT, on_line=on_line)


def agy_exe():
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    return shutil.which("agy") or (str(local) if local.exists() else "agy")


def _gemini(prompt, folder, settings, on_line):
    # agy itself, not agent-hq's agy.mjs: that wrapper adds a web-search rule and swaps models when the quota runs out.
    # stream-json input: a long multi-line prompt as an argument gets mangled on Windows
    message = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
    out = run([agy_exe(), "--model", settings["gemini_model"], "--mode", "accept-edits", "--input-format", "stream-json",
               "--output-format", "stream-json", "-p="], input=message + "\n", cwd=str(folder), timeout=TIMEOUT, on_line=on_line)
    for line in reversed(out.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "result":
            result = event.get("result") or {}
            if result.get("status") != "SUCCESS":
                raise RuntimeError(result.get("error") or f"agy {result.get('status')}")
            return
    raise RuntimeError(f"agy가 결과 없이 끝남: {out[-300:]}")  # a half-written summary.md must not pass


def _claude(prompt, folder, settings, on_line, api_key=None):
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # never bill a key by accident
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
    exe = shutil.which("claude") or "claude"
    run([exe, "-p", "--model", settings["claude_model"], "--permission-mode", "acceptEdits",
         "--allowedTools", "Read,Write,Edit"], input=prompt, cwd=str(folder), env=env, timeout=TIMEOUT, on_line=on_line)


def engines(gemini=False):
    """(name, runner) in the order to try."""
    chain = [("Gemini", _gemini)] if gemini else []
    chain += [("Codex", _codex), ("Claude", _claude)]
    key = load_env().get("ANTHROPIC_API_KEY")
    if key:
        chain.append(("Claude API 키", lambda p, f, s, o: _claude(p, f, s, o, api_key=key)))
    return chain


def summarize(subject, name, folder, settings, log, on_line=lambda line: None, choice=0):
    """Create folder/summary.md and return the engine that wrote it."""
    folder = Path(folder)
    shutil.copy(PROMPTS / "example.summary.md", folder / "example.summary.md")
    picked = CHOICES[choice]
    prompt = build_prompt(subject, name, detailed=picked["detailed"])
    codex = picked if "codex_model" in picked else FALLBACK_CODEX
    settings = {**settings, "codex_model": codex["codex_model"], "codex_effort": codex["codex_effort"]}
    if "gemini_model" in picked:
        settings["gemini_model"] = picked["gemini_model"]
    log(f"{name}: 요약 모델 {model_name(picked)}")
    output, previous = folder / "summary.md", folder / "summary.previous.md"
    if output.exists():  # a redo that fails must not cost the summary we already have
        os.replace(output, previous)
    failures = []
    for engine, runner in engines(gemini="gemini_model" in picked):
        output.unlink(missing_ok=True)
        log(f"{name}: {engine}로 요약 시작")
        try:
            runner(prompt, folder, settings, on_line)
            text = output.read_text(encoding="utf-8-sig") if output.exists() else ""
            if valid_summary(text):
                output.write_text(text, encoding="utf-8")  # drops the BOM some engines add
                previous.unlink(missing_ok=True)
                return engine
            failures.append(f"{engine}: 요약 형식이 맞지 않음")
        except (RuntimeError, OSError) as e:  # OSError: the CLI isn't installed
            failures.append(f"{engine}: {e}")
        log(f"{name}: {failures[-1][:200]}")
    output.unlink(missing_ok=True)
    if previous.exists():
        os.replace(previous, output)
    raise RuntimeError("요약 실패 — " + " / ".join(f[:200] for f in failures))


def codex_used():
    """Highest used percent across Codex's rate-limit windows in the newest session log, or None."""
    root = Path.home() / ".codex" / "sessions"
    if not root.exists():
        return None
    for log_file in sorted(root.rglob("*.jsonl"), key=os.path.getmtime, reverse=True)[:5]:
        for line in reversed(log_file.read_text(encoding="utf-8", errors="replace").splitlines()):
            if '"rate_limits"' not in line:
                continue
            try:
                limits = json.loads(line)["payload"]["rate_limits"]
                return max(limits[w]["used_percent"] for w in ("primary", "secondary") if limits.get(w))
            except (KeyError, ValueError, TypeError):
                continue
    return None
