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
"""

import logging
import os
import shutil
import signal
import subprocess
import tempfile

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


def _exec(cmd: list[str], workdir: str, timeout: int, limit_memory: bool = True) -> tuple[int | None, str]:
    """Run cmd (paths relative to the work dir). Returns (exit code or None on timeout, output)."""
    with tempfile.TemporaryFile() as out:
        kwargs = dict(stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if IS_POSIX:
            kwargs.update(
                preexec_fn=_limits(timeout, limit_memory),
                start_new_session=True,  # own process group, so we can kill all of it
            )
            if BWRAP:
                cmd = _bwrap_prefix(workdir) + cmd
                kwargs["cwd"] = "/"
            else:
                kwargs.update(cwd=workdir, env={
                    "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": workdir, "LANG": "C.UTF-8",
                })
        else:
            kwargs["cwd"] = workdir

        proc = subprocess.Popen(cmd, **kwargs)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if IS_POSIX:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait()
            code = None

        out.seek(0)
        text = out.read(MAX_OUTPUT + 1).decode("utf-8", errors="replace")

    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + "\n... output truncated"
    elif IS_POSIX and code == -signal.SIGXFSZ:
        text += "\n... output too large, program stopped"
    if code is None:
        text += f"\nStopped: program ran longer than {timeout} seconds"
    return code, text


def run_code(code: str, lang: str) -> str:
    if IS_POSIX and REQUIRE_SANDBOX and not BWRAP:
        return "Code runner is not available right now (sandbox not installed on the server)."

    workdir = tempfile.mkdtemp(prefix="lab-")
    try:
        if lang == "python":
            _write(workdir, "main.py", code)
            python = "python3" if IS_POSIX else "python"
            return _exec([python, "-I", "main.py"], workdir, RUN_TIMEOUT)[1]

        if lang == "javascript":
            _write(workdir, "main.js", code)
            return _exec(["node", "--max-old-space-size=256", "main.js"],
                         workdir, RUN_TIMEOUT, limit_memory=False)[1]

        if lang in ("c", "cpp"):
            # Compile inside the sandbox too: `#include "/path/.env"` would
            # otherwise print secrets in the compiler error.
            _write(workdir, "main.cpp", code)
            exe = "main.exe" if not IS_POSIX else "main"
            rc, out = _exec(["g++", "main.cpp", "-o", exe], workdir, COMPILE_TIMEOUT)
            if rc != 0:
                return out
            run = os.path.join(workdir, exe) if not IS_POSIX else "./" + exe
            return _exec([run], workdir, RUN_TIMEOUT)[1]

        return "Unsupported language"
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
