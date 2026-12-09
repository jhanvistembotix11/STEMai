"""
Runs student code for the Programming Lab without handing it the server.

Before this module, student code ran as the backend's own user with the
backend's environment, so `open('../../.env').read()` printed every API key.

On Linux each run now goes through bubblewrap (`bwrap`):
  * no network          (--unshare-all)
  * no /home, no .env   (only /usr and a throwaway work dir are visible)
  * empty environment   (--clearenv: no API keys inherited)
  * own process tree    (everything dies when the run ends)
plus kernel resource limits (CPU seconds, memory, max file size) so an
infinite loop or `print` flood can't take the box down.

If bwrap isn't installed the code still runs (limits + clean env only) and
a warning is logged — unless LAB_REQUIRE_SANDBOX=true, in which case the
lab refuses to run anything. Turn that on before opening the lab widely.

On Windows (local dev) none of this exists; code just runs.

Two ways to run: run_code() runs a program to the end with no keyboard (the Run button), and
start_session()/send_input() keep a program running so a student can answer its input() prompts
(the Terminal tab).
"""

import asyncio
import codecs
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import time
import uuid

log = logging.getLogger(__name__)

IS_POSIX = os.name != "nt"
BWRAP = shutil.which("bwrap") if IS_POSIX else None
REQUIRE_SANDBOX = os.getenv("LAB_REQUIRE_SANDBOX", "false").strip().lower() in ("1", "true", "yes")

RUN_TIMEOUT = 10          # wall-clock seconds for the student's program
COMPILE_TIMEOUT = 20      # g++ is slow on a 1-vCPU box
MAX_OUTPUT = 64 * 1024    # characters of output we send back
MAX_FILE = 1024 * 1024    # bytes any single file (incl. stdout) may grow to
MEMORY = 512 * 1024 * 1024

if IS_POSIX and not BWRAP:
    log.warning("Programming Lab: bwrap not found — student code runs WITHOUT a sandbox "
                "(apt install bubblewrap). Set LAB_REQUIRE_SANDBOX=true to refuse instead.")


def _limits(cpu_seconds: int, limit_memory: bool):
    """Return a preexec_fn that applies kernel limits in the child before exec."""
    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE, MAX_FILE))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if limit_memory:
            # Node's V8 reserves lots of virtual memory up front and dies under
            # RLIMIT_AS, so JS is capped with --max-old-space-size instead.
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    return apply


def _bwrap_prefix(workdir: str) -> list[str]:
    return [
        BWRAP,
        "--unshare-all", "--die-with-parent", "--new-session",
        "--ro-bind", "/usr", "/usr",
        # On most distros these are symlinks into /usr; -try skips missing ones.
        "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--bind", workdir, "/work",
        "--chdir", "/work",
        "--clearenv",
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", "/work",
        "--setenv", "LANG", "C.UTF-8",
        "--",
    ]



def _spawn(cmd: list[str], workdir: str, cpu_seconds: int, limit_memory: bool) -> tuple[list[str], dict]:
    """The command and Popen options that run `cmd` sandboxed (see the module docstring)."""
    if not IS_POSIX:
        return cmd, {"cwd": workdir}
    kwargs = {"preexec_fn": _limits(cpu_seconds, limit_memory),
              "start_new_session": True}  # own process group, so we can kill all of it
    if BWRAP:
        return _bwrap_prefix(workdir) + cmd, {**kwargs, "cwd": "/"}
    return cmd, {**kwargs, "cwd": workdir,
                 "env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": workdir, "LANG": "C.UTF-8"}}


def _kill(proc) -> None:
    try:
        if IS_POSIX:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, OSError):
        pass


def _ending(code: int | None, timeout: int) -> str:
    """A line explaining why the program stopped, when it was stopped by a limit."""
    if code is None:
        return f"\nStopped: program ran longer than {timeout} seconds"
    if IS_POSIX and code == -signal.SIGXFSZ:
        return "\n... output too large, program stopped"
    if IS_POSIX and code == -signal.SIGXCPU:
        return f"\nStopped: program used more than {timeout} seconds of computing time"
    return ""


def _exec(cmd: list[str], workdir: str, timeout: int, limit_memory: bool = True) -> tuple[int | None, str]:
    """Run cmd to the end with no keyboard input. Returns (exit code or None on timeout, output)."""
    cmd, kwargs = _spawn(cmd, workdir, timeout, limit_memory)
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            proc.wait()
            code = None
        out.seek(0)
        text = out.read(MAX_OUTPUT + 1).decode("utf-8", errors="replace")
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + "\n... output truncated"
    return code, text + _ending(code, timeout)


def _prepare(code: str, lang: str, workdir: str, interactive: bool = False):
    """Writes the program into workdir (compiling C/C++ first) and returns (cmd, limit_memory),
    or a string to show instead: a compile error or an unsupported language."""
    if lang == "python":
        _write(workdir, "main.py", code)
        # -u: no output buffering, so a prompt shows before input() waits for the answer.
        return ["python3" if IS_POSIX else "python", "-I", "-u", "main.py"], True

    if lang == "javascript":
        _write(workdir, "main.js", code)
        # Node's V8 reserves lots of virtual memory and dies under RLIMIT_AS; its heap is capped instead.
        return ["node", "--max-old-space-size=256", "main.js"], False

    if lang in ("c", "cpp"):
        # Compile inside the sandbox too: `#include "/path/.env"` would
        # otherwise print secrets in the compiler error.
        _write(workdir, "main.cpp", code)
        exe = "main" if IS_POSIX else "main.exe"
        rc, out = _exec(["g++", "main.cpp", "-o", exe], workdir, COMPILE_TIMEOUT)
        if rc != 0:
            return out
        cmd = ["./" + exe] if IS_POSIX else [os.path.join(workdir, exe)]
        # A C program's printf waits in a buffer when nobody is typing at a real terminal, so a
        # prompt would show only after the answer. stdbuf turns that buffer off.
        if interactive and IS_POSIX and shutil.which("stdbuf"):
            cmd = ["stdbuf", "-o0", "-e0"] + cmd
        return cmd, True

    return "Unsupported language"


def run_code(code: str, lang: str) -> str:
    """Runs a program to the end with no keyboard input (the Run button)."""
    if IS_POSIX and REQUIRE_SANDBOX and not BWRAP:
        return NO_SANDBOX
    workdir = tempfile.mkdtemp(prefix="lab-")
    try:
        prepared = _prepare(code, lang, workdir)
        if isinstance(prepared, str):
            return prepared
        cmd, limit_memory = prepared
        return _exec(cmd, workdir, RUN_TIMEOUT, limit_memory)[1]
    except FileNotFoundError as e:
        return f"Runtime not installed on server: {e.filename}"
    except Exception as e:  # never let a student's run crash the endpoint
        log.exception("Programming Lab run failed")
        return str(e)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _write(workdir: str, name: str, code: str) -> None:
    with open(os.path.join(workdir, name), "w", encoding="utf-8") as f:
        f.write(code)


# ── Interactive programs (the Terminal tab) ─────────────────────────────
# A program that calls input()/scanf/cin keeps running between requests: the page starts it, shows
# what it printed, and sends each line the student types. A reply is ready when the program ends or
# has printed nothing for QUIET seconds (it is then usually waiting for input).
#
# The CPU limit still stops infinite loops (waiting for input uses no CPU), and a session nobody
# types into for SESSION_IDLE seconds is killed. ponytail: sessions live in this process, so the
# backend must run as a single worker (it does: run.py starts one).

NO_SANDBOX = "Code runner is not available right now (sandbox not installed on the server)."
QUIET = 0.6             # seconds of silence that mean "waiting for input"
SESSION_IDLE = 300      # a student has five minutes to type an answer
MAX_SESSIONS = 20       # running programs at once, across all students

_sessions: dict[str, "_Session"] = {}


class _Session:
    def __init__(self, proc, workdir: str):
        self.proc, self.workdir = proc, workdir
        self.chunks: list[str] = []
        self.size, self.flooded = 0, False
        self.last_output = time.monotonic()
        self.expires = time.monotonic() + SESSION_IDLE
        self._decode = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        while True:
            chunk = await self.proc.stdout.read(4096)
            if not chunk:
                return
            self.last_output = time.monotonic()
            self.size += len(chunk)
            if self.size > MAX_OUTPUT:
                self.flooded = True
                _kill(self.proc)
                return
            self.chunks.append(self._decode.decode(chunk))

    async def collect(self) -> dict:
        """What the program printed since the last call, once it ends or goes quiet."""
        start = time.monotonic()
        while not self.reader.done():
            now = time.monotonic()
            if now - max(self.last_output, start) >= QUIET or now - start >= RUN_TIMEOUT:
                break
            await asyncio.sleep(0.05)
        if self.reader.done():
            try:
                await asyncio.wait_for(self.proc.wait(), 2)
            except asyncio.TimeoutError:
                _kill(self.proc)
                await self.proc.wait()
        out, self.chunks = "".join(self.chunks), []
        code = self.proc.returncode
        if code is not None:
            out += "\n... output too large, program stopped" if self.flooded else _ending(code, RUN_TIMEOUT)
        return {"output": out, "done": code is not None, "exit_code": code}

    async def send(self, line: str) -> dict:
        self.expires = time.monotonic() + SESSION_IDLE
        try:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass        # it already ended; collect() reports how
        return await self.collect()

    async def close(self):
        if self.proc.returncode is None:
            _kill(self.proc)
            try:
                await asyncio.wait_for(self.proc.wait(), 2)
            except asyncio.TimeoutError:
                pass
        self.reader.cancel()
        shutil.rmtree(self.workdir, ignore_errors=True)


async def _reap():
    now = time.monotonic()
    for sid in [sid for sid, s in _sessions.items() if s.expires < now]:
        await _sessions.pop(sid).close()


async def start_session(code: str, lang: str) -> dict:
    """Starts an interactive program. Returns {session_id, output, done, exit_code} or {error}."""
    await _reap()
    if IS_POSIX and REQUIRE_SANDBOX and not BWRAP:
        return {"error": NO_SANDBOX}
    if len(_sessions) >= MAX_SESSIONS:
        return {"error": "Too many programs are running right now. Try again in a minute."}
    workdir = tempfile.mkdtemp(prefix="lab-")
    try:
        prepared = await asyncio.to_thread(_prepare, code, lang, workdir, True)
        if isinstance(prepared, str):     # compile error: nothing to run
            shutil.rmtree(workdir, ignore_errors=True)
            return {"session_id": None, "output": prepared, "done": True, "exit_code": 1}
        cmd, limit_memory = prepared
        cmd, kwargs = _spawn(cmd, workdir, RUN_TIMEOUT, limit_memory)
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, **kwargs)
    except FileNotFoundError as e:
        shutil.rmtree(workdir, ignore_errors=True)
        return {"error": f"Runtime not installed on server: {e.filename}"}
    except Exception as e:
        shutil.rmtree(workdir, ignore_errors=True)
        log.exception("Programming Lab session failed to start")
        return {"error": str(e)}

    s = _Session(proc, workdir)
    r = await s.collect()
    if r["done"]:
        await s.close()
        return {"session_id": None, **r}
    sid = uuid.uuid4().hex
    _sessions[sid] = s
    return {"session_id": sid, **r}


async def send_input(sid: str, line: str) -> dict | None:
    """Sends one typed line to a running program. None if the session is gone."""
    await _reap()
    s = _sessions.get(sid or "")
    if not s:
        return None
    r = await s.send(line)
    if r["done"]:
        await _sessions.pop(sid).close()
    return r


async def stop_session(sid: str) -> None:
    s = _sessions.pop(sid or "", None)
    if s:
        await s.close()
