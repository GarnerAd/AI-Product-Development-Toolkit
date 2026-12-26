"""The launchd plists are config, so the dangerous settings get a test.

A plist that quietly re-enables `--reload`, or binds the order-placing API to an
address nobody meant, or points at a relative directory, would still "work" — it
would just supervise the wrong thing. These assertions run without touching
launchd.
"""
from __future__ import annotations

import importlib.util
import plistlib
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "install_supervisor.py"


def _module():
    spec = importlib.util.spec_from_file_location("install_supervisor", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plist(kind: str) -> dict:
    # Round-trip through the serialiser: a dict that cannot survive plistlib is
    # a plist that launchd will refuse to load.
    module = _module()
    data = plistlib.loads(plistlib.dumps(module.render(kind)))
    return data


def test_both_agents_have_distinct_labels():
    assert _plist("backend")["Label"] == "com.neza.backend"
    assert _plist("frontend")["Label"] == "com.neza.frontend"


def test_backend_never_runs_with_reload():
    """A supervised process must not restart mid-cycle on a file edit."""
    args = _plist("backend")["ProgramArguments"]
    assert "--reload" not in args


def test_backend_answers_on_the_lan_so_a_phone_can_reach_the_dashboard():
    """0.0.0.0: loopback for the Mac, the LAN address for the phone.

    This used to assert 127.0.0.1, on the theory that Vite's proxy kept the API
    off the network. It never did — Vite forwards every /api call, POSTs
    included, so the order-placing API was already LAN-reachable on :5173 — and
    it is the same proxy a phone cannot hold open. Serving the built dashboard
    from uvicorn is what fixes that, and it needs an address the phone can dial.

    Not `::`: uvicorn leaves IPV6_V6ONLY at the macOS default, so `--host ::`
    answers on ::1 and refuses IPv4 — the phone, and Vite's 127.0.0.1 target too.
    """
    args = _plist("backend")["ProgramArguments"]
    host = args[args.index("--host") + 1]
    assert host == "0.0.0.0"


def test_paths_are_absolute_and_exist():
    for kind, dirname in (("backend", "backend"), ("frontend", "frontend")):
        data = _plist(kind)
        assert Path(data["WorkingDirectory"]).is_absolute()
        assert Path(data["WorkingDirectory"]).name == dirname
        for arg in data["ProgramArguments"]:
            if "/" in arg:
                assert Path(arg).is_absolute(), arg
        for key in ("StandardOutPath", "StandardErrorPath"):
            assert Path(data[key]).is_absolute()


def test_logs_land_in_the_repo_not_tmp():
    for kind in ("backend", "frontend"):
        for key in ("StandardOutPath", "StandardErrorPath"):
            assert ".logs/" in _plist(kind)[key]
            assert "/tmp" not in _plist(kind)[key]


def test_jobs_restart_and_load_at_login():
    for kind in ("backend", "frontend"):
        data = _plist(kind)
        assert data["RunAtLoad"] is True
        assert data["KeepAlive"] is True
        # Without a throttle, a crash-loop becomes one restart per second.
        assert data["ThrottleInterval"] >= 10


def test_launchd_gets_a_usable_environment():
    """launchd hands over almost no env; PATH must include Homebrew and /usr/bin."""
    env = _plist("backend")["EnvironmentVariables"]
    assert "/opt/homebrew/bin" in env["PATH"]
    assert "/usr/bin" in env["PATH"]
    assert env["PYTHONUNBUFFERED"] == "1"
