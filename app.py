"""owui-bash-mcp — single bash endpoint for OWUI coding workspace."""
import asyncio
import os
import signal
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

PROJECTS_ROOT = Path(
    os.environ.get("BASH_MCP_PROJECTS_ROOT", "/home/owui-coder/projects")
)
# Resolved once: PROJECTS_ROOT is a constant, and .resolve() does syscalls.
ROOT = PROJECTS_ROOT.resolve()
DEFAULT_TIMEOUT = int(os.environ.get("BASH_MCP_DEFAULT_TIMEOUT", "300"))
MAX_TIMEOUT = int(os.environ.get("BASH_MCP_MAX_TIMEOUT", "1800"))
MAX_OUTPUT = int(os.environ.get("BASH_MCP_MAX_OUTPUT", "100000"))
# How long to keep draining a stream after the process exits / is killed,
# before giving up (an escaped grandchild can hold the pipe open forever).
DRAIN_GRACE = 2.0
_CHUNK = 65536


def clamp_timeout(requested):
    if requested is None:
        requested = DEFAULT_TIMEOUT
    return max(1, min(int(requested), MAX_TIMEOUT))


def resolve_cwd(cwd):
    """Resolve cwd relative to ROOT; raise ValueError if it escapes the root or
    does not exist."""
    target = (ROOT / (cwd or ".")).resolve()
    if target != ROOT and not target.is_relative_to(ROOT):
        raise ValueError(f"cwd {cwd!r} escapes the projects root")
    if not target.is_dir():
        raise ValueError(f"cwd {cwd!r} is not an existing directory")
    return target


class _Tail:
    """Accumulates a byte stream while keeping only the last MAX_OUTPUT bytes in
    memory, so unbounded output (e.g. `yes`) can't exhaust RAM. `total` records
    the full byte count seen, for accurate truncation reporting."""

    __slots__ = ("buf", "total")

    def __init__(self):
        self.buf = bytearray()
        self.total = 0

    def feed(self, chunk: bytes):
        self.total += len(chunk)
        self.buf += chunk
        if len(self.buf) > MAX_OUTPUT:
            del self.buf[: len(self.buf) - MAX_OUTPUT]


def cap_output(tail: bytes, total: int):
    """Render a captured tail. Returns (text, truncated). When truncated, the
    `…[truncated N bytes]…` marker plus kept tail stays within MAX_OUTPUT
    bytes (the marker's room is reserved, not bolted on top)."""
    if total <= MAX_OUTPUT:
        return bytes(tail).decode("utf-8", "replace"), False
    # Reserve room for the marker; use `total` as a digit-count upper bound so
    # the real (smaller) marker can never push the result over MAX_OUTPUT.
    reserve = len(f"…[truncated {total} bytes]…\n".encode("utf-8"))
    keep = max(0, MAX_OUTPUT - reserve)
    kept = bytes(tail)[-keep:] if keep else b""
    dropped = total - len(kept)
    marker = f"…[truncated {dropped} bytes]…\n"
    return marker + kept.decode("utf-8", "replace"), True


async def _drain(stream, acc: _Tail):
    while True:
        chunk = await stream.read(_CHUNK)
        if not chunk:
            break
        acc.feed(chunk)


async def _finish(task):
    """Wait briefly for a drain task to reach EOF; if it can't (grandchild still
    holding the pipe), cancel it — the accumulator keeps whatever was read."""
    try:
        await asyncio.wait_for(task, timeout=DRAIN_GRACE)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pass


async def run_command(command: str, cwd_path: Path, timeout: int):
    proc = await asyncio.create_subprocess_exec(
        "bash", "-lc", command,
        cwd=str(cwd_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    out, err = _Tail(), _Tail()
    out_task = asyncio.ensure_future(_drain(proc.stdout, out))
    err_task = asyncio.ensure_future(_drain(proc.stderr, err))

    timed_out = False
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    # Collect output read so far (bounded wait so an escaped child can't hang us).
    await _finish(out_task)
    await _finish(err_task)

    rc = proc.returncode
    if timed_out:
        exit_code = 124
    elif rc is None:
        exit_code = -1
    elif rc < 0:
        exit_code = 128 + (-rc)  # signal death → conventional 128+signum
    else:
        exit_code = rc
    return out, err, exit_code, timed_out


class RunBashRequest(BaseModel):
    command: str
    cwd: str | None = None
    timeout: int | None = None


# Policy + environment briefing surfaced to the OWUI model on every tool listing.
RUN_BASH_DESCRIPTION = """\
Run a bash command in your sandboxed coding workspace. Use it to write, build, \
run, and test code. Filesystem state persists between calls; the working \
directory does NOT — pass `cwd` (relative to the projects root) each call.

Environment:
- Workspace: /home/owui-coder/projects is your only writable area. /tmp is \
read-only. Stage all files in the workspace.
- Network works (go/npm/pip/git/curl).
- adb is wired to a physical Android device (`adb devices/install/logcat/shell`) \
for app testing — build APKs locally and install straight onto it.

Security boundary (by design — do NOT try to widen it):
- You do not have, and must not request, kubeconfig, container-registry push \
credentials, SSH keys, or other cluster/network credentials. They live with IT \
(the human operator), separate from this sandbox. Declining to escalate is \
intended behaviour, not a bug to fix. Never ask anyone to "place X where you can \
read it".

Shipping a change (deploy to the cluster):
1. Build and test locally first.
2. Put k8s manifests in your repo; reference images as `registry.hem/<name>` (the \
in-cluster registry) and leave the tag/digest as a clear placeholder — IT fills \
it in at push time.
3. Commit, then send IT a DEPLOY REQUEST: repo path + commit, what changed, any \
new env/secrets (describe them — never paste secret values), and what to verify. \
IT reviews, builds, pushes, applies, and replies with the result + digest.

A clean, reviewable deploy request is the fastest path forward — bypassing this \
(credential hunting, etc.) is not."""

app = FastAPI(
    title="Bash (coding)",
    description="Sandboxed bash/coding workspace for OWUI. See the run_bash tool "
    "for the workspace layout, the adb device, and how deploys are handed off to IT.",
)


@app.post("/run_bash", description=RUN_BASH_DESCRIPTION)
async def run_bash(req: RunBashRequest):
    """Run a bash command in the coding workspace and return its output."""
    try:
        cwd_path = resolve_cwd(req.cwd)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    timeout = clamp_timeout(req.timeout)
    out, err, exit_code, timed_out = await run_command(req.command, cwd_path, timeout)
    stdout, out_trunc = cap_output(out.buf, out.total)
    stderr, err_trunc = cap_output(err.buf, err.total)
    return {
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "truncated": out_trunc or err_trunc,
        "cwd": str(cwd_path.relative_to(ROOT)),
    }
