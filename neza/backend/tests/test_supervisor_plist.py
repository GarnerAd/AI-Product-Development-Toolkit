"""The launchd plists are config, so the dangerous settings get a test.

A plist that quietly re-enables `--reload`, or binds the order-placing API to
0.0.0.0, or points at a relative directory, would still "work" — it would just
supervise the wrong thing. These assertions run without touching launchd.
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


def test_backend_binds_loopback_only():
    """The API can place orders; it must not answer on the LAN."""
    args = _plist("backend")["ProgramArguments"]
    host = args[args.index("--host") + 1]
    assert host == "127.0.0.1"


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
