"""Run child processes without console windows, pause the local heavy ones, and kill them all when the app closes."""
import subprocess
import threading

import psutil

NO_WINDOW = 0x08000000
WAIT_TICK = 0.25
_active = set()
_pausable = set()
_lock = threading.Lock()
_closing = threading.Event()
_resumed = threading.Event()
_resumed.set()


def _feed(stdin, text):
    try:
        if text:
            stdin.write(text)
        stdin.close()
    except OSError:  # the child exited without reading
        pass


def _collect(stream, lines, on_line):
    with stream:
        for line in stream:
            lines.append(line)
            if on_line:
                on_line(line)


def _start(cmd, cwd, env, pausable):
    """Popen, but a pausable command that comes up during a pause waits for resume first."""
    while True:
        if pausable:
            _resumed.wait()
        with _lock:
            if _closing.is_set():
                raise RuntimeError("앱을 닫는 중이에요.")
            if pausable and not _resumed.is_set():
                continue
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", cwd=cwd, env=env, creationflags=NO_WINDOW,
            )
            _active.add(proc)
            if pausable:
                _pausable.add(proc)
            return proc


def run(cmd, input=None, cwd=None, env=None, timeout=None, on_line=None, pausable=False):
    """Run cmd and return stdout; raise RuntimeError with the output's tail on failure.

    on_line, if given, is called from another thread with each line of stdout or stderr as it arrives.
    pausable commands are frozen by pause(), and the time they spend frozen doesn't count toward timeout.
    """
    proc = _start(cmd, cwd, env, pausable)
    out_lines, err_lines = [], []
    readers = [threading.Thread(target=_collect, args=args, daemon=True)
               for args in ((proc.stdout, out_lines, on_line), (proc.stderr, err_lines, on_line))]
    for thread in [*readers, threading.Thread(target=_feed, args=(proc.stdin, input), daemon=True)]:
        thread.start()
    used = 0.0
    try:
        while True:
            try:
                proc.wait(timeout=WAIT_TICK)
                break
            except subprocess.TimeoutExpired:
                if not pausable or _resumed.is_set():
                    used += WAIT_TICK
                if timeout is not None and used >= timeout:
                    _kill(proc)
                    raise RuntimeError(f"시간 초과: {cmd[0]}")
    finally:
        with _lock:
            _active.discard(proc)
            _pausable.discard(proc)
    for reader in readers:
        reader.join(5)  # bounded: a leftover grandchild can keep the pipe open
    out, err = "".join(out_lines), "".join(err_lines)
    if proc.returncode:
        raise RuntimeError(f"{cmd[0]} 실패(코드 {proc.returncode}): {out[-600:]} {err[-600:]}".strip())
    return out


def _kill(proc):
    # taskkill /T: codex.cmd and claude start child processes of their own
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=NO_WINDOW)


def kill_all():
    """Stop everything for good: workers still queued can't start a new process after this."""
    with _lock:
        _closing.set()
        _resumed.set()  # anything waiting out a pause wakes up and sees _closing
        procs = list(_active)
    for proc in procs:
        _kill(proc)


def _signal_tree(proc, action):
    # the whole tree: a virtual-environment python.exe is only a launcher for the real interpreter
    try:
        root = psutil.Process(proc.pid)
        tree = [root, *root.children(recursive=True)]
    except psutil.Error:  # already finished
        return
    for member in tree:
        try:
            getattr(member, action)()
        except psutil.Error:
            pass


def is_paused():
    return not _resumed.is_set()


def wait_resumed():
    _resumed.wait()


def pause():
    with _lock:
        if _closing.is_set() or not _resumed.is_set():
            return
        _resumed.clear()
        for proc in _pausable:
            _signal_tree(proc, "suspend")


def resume():
    with _lock:
        if _resumed.is_set():
            return
        for proc in _pausable:
            _signal_tree(proc, "resume")
        _resumed.set()
