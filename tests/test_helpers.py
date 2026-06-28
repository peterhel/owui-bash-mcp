import os
os.environ.setdefault("BASH_MCP_PROJECTS_ROOT", "/tmp/owui-bash-test-root")

import pytest
from pathlib import Path

from app import (
    clamp_timeout,
    resolve_cwd,
    cap_output,
    PROJECTS_ROOT,
    MAX_OUTPUT,
)


def test_clamp_timeout_default_when_none():
    assert clamp_timeout(None) == 300


def test_clamp_timeout_floors_at_one():
    assert clamp_timeout(0) == 1
    assert clamp_timeout(-5) == 1


def test_clamp_timeout_caps_at_max():
    assert clamp_timeout(99999) == 1800


def test_clamp_timeout_passthrough():
    assert clamp_timeout(120) == 120


def _mkroot():
    PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    (PROJECTS_ROOT / "proj").mkdir(exist_ok=True)


def test_resolve_cwd_default_is_root():
    _mkroot()
    assert resolve_cwd(None) == PROJECTS_ROOT.resolve()
    assert resolve_cwd("") == PROJECTS_ROOT.resolve()


def test_resolve_cwd_subdir_ok():
    _mkroot()
    assert resolve_cwd("proj") == (PROJECTS_ROOT / "proj").resolve()


def test_resolve_cwd_rejects_dotdot_escape():
    _mkroot()
    with pytest.raises(ValueError):
        resolve_cwd("../../etc")


def test_resolve_cwd_rejects_absolute_escape():
    _mkroot()
    with pytest.raises(ValueError):
        resolve_cwd("/etc")


def test_resolve_cwd_rejects_missing_dir():
    _mkroot()
    with pytest.raises(ValueError):
        resolve_cwd("does-not-exist")


def test_cap_output_under_limit():
    text, truncated = cap_output(b"hello")
    assert text == "hello"
    assert truncated is False


def test_cap_output_over_limit_keeps_tail():
    data = b"A" * (MAX_OUTPUT + 50)
    text, truncated = cap_output(data)
    assert truncated is True
    assert text.startswith("…[truncated 50 bytes]…")
    assert text.rstrip().endswith("A")
    assert text.count("A") == MAX_OUTPUT


def test_cap_output_decodes_invalid_utf8():
    text, truncated = cap_output(b"\xff\xfe")
    assert truncated is False
    assert isinstance(text, str)
