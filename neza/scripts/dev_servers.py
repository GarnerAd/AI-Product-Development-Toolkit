#!/usr/bin/env python3
"""Start (or stop) the Neza dev servers detached from the launching shell.

Usage:
    scripts/dev_servers.py            # kill stale listeners, start both servers
    scripts/dev_servers.py --status   # report what is listening
    scripts/dev_servers.py --stop     # stop both servers

Both servers are started with their own session (`start_new_session=True`) and
with stdin/stdout/stderr wired to files under `.logs/`. Two failures this
avoids, both of which look like "the site is down" or worse, "the site is up but
dead":

  * A process left in the launching shell's process group is killed when that
    shell is reaped. `nohup` alone does not survive it — the child needs its own
    session, which is why servers kept dying after the tool that launched them
    finished.
  * macOS tops a background process that reads from a terminal (SIGTTIN). The
    port stays bound, so `lsof` looks healthy while every request hangs. stdin
    must be /dev/null, and `make dev` in a real terminal is unaffected.

Logs go to `.logs/backend.log` and `.logs/vite.log` (gitignored) rather than
`/tmp`, so a reboot or `/tmp` sweep does not take the diagnosis trail with it.
"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
LOGS = ROOT / ".logs"

# host: dual-stack bind, so `localhost` (::1 first on macOS), 127.0.0.1 and the
# LAN address all answer. An IPv4-only bind is what made the documented
# `http://localhost:5173` hang while 127.0.0.1 worked.
UVICORN = [str(BACKEND / ".venv/bin/uvicorn"), "app.main:app", "--reload", "--host", "::", "--port", "8000"]
VITE = [str(FRONTEND / "node_modules/.bin/vite")]

TARGETS = {
    "backend": {"cmd": UVICORN, "cwd": BACKEND, "port": 8000, "log": LOGS / "backend.log"},
    "frontend": {"cmd": VITE, "cwd": FRONTEND, "port": 5173, "log": LOGS / "vite.log"},
}


def _listeners(port: int) -> list[int]:
    """Every PID holding a LISTEN socket on `port`, IPv4 and IPv6.

    `uvicorn --reload` is two processes: the reloader parent owns the socket and
    a worker child serves it. Stopping only the first PID found leaves the parent
    alive — it respawns a worker and keeps the port, so a server reported as
    "stopped" goes on serving. Worse, the survivor may hold the other address
    family, letting a second server bind the same port and trade the same account
    twice.
    """
    try:
        out = subprocess.run(
            ["lsof", "-n", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({int(line) for line in out.split() if line.strip().isdigit()})


def _listening(port: int) -> int | None:
    """Return a PID holding `port`, if any (IPv4 or IPv6)."""
    pids = _listeners(port)
    return pids[0] if pids else None


def _parent(pid: int) -> int | None:
    """The PPID of `pid`, or None when it has already exited."""
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return int(out) if out.isdigit() else None


def _servers(port: int) -> list[int]:
    """Listener PIDs collapsed to one entry per server instance.

    `uvicorn --reload` is a reloader parent plus a worker child, and the worker
    inherits the LISTEN socket, so one healthy backend always answers as two
    listeners. Only a listener whose parent is *not* also on the port is a
    separate server; counting raw PIDs made every `make serve` finish by claiming
    two schedulers were trading one account.
    """
    pids = _listeners(port)
    return [pid for pid in pids if _parent(pid) not in pids]


def _answers(port: int) -> bool:
    """True if the port speaks HTTP over either address family."""
    for family, host in ((socket.AF_INET6, "::1"), (socket.AF_INET, "127.0.0.1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(2)
                sock.connect((host, port))
                return True
        except OSError:
            continue
    return False


def _stop(name: str) -> None:
    port = TARGETS[name]["port"]
    pids = _listeners(port)
    if not pids:
        print(f"{name}: not running")
        return
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as exc:
            print(f"{name}: could not signal pid {pid} ({exc})")
    for _ in range(40):
        if not _listeners(port):
            print(f"{name}: stopped pid(s) {', '.join(map(str, pids))}")
            return
        time.sleep(0.25)
    # A uvicorn reloader can ignore SIGTERM, and it owns the LISTEN socket. Every
    # survivor has to go, not just the first: two servers on one port means two
    # schedulers placing orders against the same account.
    survivors = _listeners(port)
    for pid in survivors:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    for _ in range(20):
        if not _listeners(port):
            print(f"{name}: killed pid(s) {', '.join(map(str, survivors))} after SIGTERM was ignored")
            return
        time.sleep(0.25)
    print(f"{name}: STILL bound by {_listeners(port)} — kill them before starting another")


def _start(name: str) -> None:
    spec = TARGETS[name]
    if _listening(spec["port"]) is not None:
        if _answers(spec["port"]):
            print(f"{name}: already up on :{spec['port']}")
            return
        print(f"{name}: port :{spec['port']} is bound but dead — restarting")
        _stop(name)

    cmd, log_path = spec["cmd"], spec["log"]
    if not Path(cmd[0]).exists():
        sys.exit(f"{name}: missing {cmd[0]} (run ./scripts/bootstrap.sh)")

    log_path.parent.mkdir(exist_ok=True)
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            cmd,
            cwd=spec["cwd"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # own session: survives the launching shell
        )
    print(f"{name}: started pid {proc.pid} on :{spec['port']} (log {log_path.relative_to(ROOT)})")


def _wait_ready(name: str, port: int, timeout: float = 25.0) -> bool:
    """Block until the port answers. uvicorn imports the world before it listens."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _answers(port):
            return True
        time.sleep(0.4)
    print(f"{name}: not answering on :{port} after {timeout:.0f}s — see {TARGETS[name]['log']}")
    return False


def _status() -> None:
    for name, spec in TARGETS.items():
        port = spec["port"]
        pids = _listeners(port)
        if not pids:
            print(f"{name:<9} :{port}  down")
        elif _answers(port):
            print(f"{name:<9} :{port}  up (pid {', '.join(map(str, pids))})")
            servers = _servers(port)
            if len(servers) > 1:
                # Two independent servers on one port: whichever answer arrives
                # depends on the client's address family, and both schedulers
                # trade the same account. Never a legitimate state.
                print(
                    f"{'':<9} {len(servers)} servers hold :{port} "
                    f"({', '.join(map(str, servers))}) — one account, two schedulers"
                )
        else:
            print(f"{name:<9} :{port}  bound by pid {', '.join(map(str, pids))} but not answering")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--stop", action="store_true", help="stop both servers")
    group.add_argument("--status", action="store_true", help="report listener state")
    args = parser.parse_args()

    if args.status:
        _status()
        return 0
    if args.stop:
        for name in TARGETS:
            _stop(name)
        return 0

    for name in TARGETS:
        _start(name)
    for name, spec in TARGETS.items():
        _wait_ready(name, spec["port"])
    _status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
