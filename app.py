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
DEFAULT_TIMEOUT = int(os.environ.get("BASH_MCP_DEFAULT_TIMEOUT", "300"))
MAX_TIMEOUT = int(os.environ.get("BASH_MCP_MAX_TIMEOUT", "1800"))
MAX_OUTPUT = int(os.environ.get("BASH_MCP_MAX_OUTPUT", "100000"))


def clamp_timeout(requested):
    if requested is None:
        requested = DEFAULT_TIMEOUT
    return max(1, min(int(requested), MAX_TIMEOUT))


def resolve_cwd(cwd):
    """Resolve cwd relative to PROJECTS_ROOT; raise ValueError if it escapes
    the root or does not exist."""
    root = PROJECTS_ROOT.resolve()
    target = (root / (cwd or ".")).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"cwd {cwd!r} escapes the projects root")
    if not target.is_dir():
        raise ValueError(f"cwd {cwd!r} is not an existing directory")
    return target


def cap_output(data: bytes):
    """Return (text, truncated). Keep the tail when over MAX_OUTPUT, since the
    most recent output is usually the relevant error."""
    if len(data) <= MAX_OUTPUT:
        return data.decode("utf-8", "replace"), False
    dropped = len(data) - MAX_OUTPUT
    tail = data[-MAX_OUTPUT:]
    return f"…[truncated {dropped} bytes]…\n" + tail.decode("utf-8", "replace"), True


async def run_command(command: str, cwd_path: Path, timeout: int):
    proc = await asyncio.create_subprocess_exec(
        "bash", "-lc", command,
        cwd=str(cwd_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return stdout, stderr, proc.returncode, False
    except asyncio.TimeoutError:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = await proc.communicate()
        except Exception:
            stdout, stderr = b"", b""
        return stdout, stderr, 124, True


class RunBashRequest(BaseModel):
    command: str
    cwd: str | None = None
    timeout: int | None = None


app = FastAPI(
    title="Bash (coding)",
    description="Run bash commands in the OWUI coding workspace. Filesystem "
    "state persists between calls; pass cwd to choose the project subdirectory.",
)


@app.post("/run_bash")
async def run_bash(req: RunBashRequest):
    """Run a bash command in the coding workspace and return its output."""
    try:
        cwd_path = resolve_cwd(req.cwd)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    timeout = clamp_timeout(req.timeout)
    raw_out, raw_err, exit_code, timed_out = await run_command(
        req.command, cwd_path, timeout
    )
    stdout, out_trunc = cap_output(raw_out)
    stderr, err_trunc = cap_output(raw_err)
    return {
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "truncated": out_trunc or err_trunc,
        "cwd": str(cwd_path.relative_to(PROJECTS_ROOT.resolve())),
    }
