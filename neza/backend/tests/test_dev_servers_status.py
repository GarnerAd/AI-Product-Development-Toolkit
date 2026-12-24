"""Port status: one `uvicorn --reload` backend is two listeners, not two servers.

`make serve` starts uvicorn with `--reload`, so the reloader parent and its
worker child both hold the LISTEN socket. Counting raw listener PIDs reported
"one account, two schedulers" on every healthy start — the warning is meant for
a genuinely second server, so it has to keep firing there.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev_servers.py"


def _module():
    spec = importlib.util.spec_from_file_location("dev_servers", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_port(
    monkeypatch: pytest.MonkeyPatch, pids: list[int], parents: dict[int, int]
):
    """Point `_status` at a made-up set of listeners and their parents."""
    module = _module()
    monkeypatch.setattr(module, "_listeners", lambda port: list(pids))
    monkeypatch.setattr(module, "_parent", lambda pid: parents.get(pid))
    monkeypatch.setattr(module, "_answers", lambda port: True)
    monkeypatch.setattr(
        module,
        "TARGETS",
        {
            "backend": {"port": 8000, "log": Path("backend.log")},
            "frontend": {"port": 5173, "log": Path("vite.log")},
        },
    )
    return module


def test_reloader_and_its_worker_count_as_one_server(monkeypatch, capsys):
    module = _fake_port(monkeypatch, [22166, 22179], {22166: 1, 22179: 22166})

    module._status()

    out = capsys.readouterr().out
    assert "up (pid 22166, 22179)" in out
    assert "one account, two schedulers" not in out


def test_two_unrelated_listeners_are_still_two_servers(monkeypatch, capsys):
    """A second server on the port is the failure the warning exists for."""
    module = _fake_port(monkeypatch, [3001, 3002], {3001: 1, 3002: 1})

    module._status()

    out = capsys.readouterr().out
    assert "one account, two schedulers" in out
    assert "2 servers hold :8000 (3001, 3002)" in out


def test_servers_collapses_only_direct_children(monkeypatch):
    module = _fake_port(monkeypatch, [3001, 3002, 3003], {3001: 1, 3002: 1, 3003: 3002})

    assert module._servers(8000) == [3001, 3002]
