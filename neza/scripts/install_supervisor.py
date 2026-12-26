#!/usr/bin/env python3
"""Install the Neza backend and dashboard as launchd LaunchAgents.

    scripts/install_supervisor.py               # install + start both
    scripts/install_supervisor.py --status      # launchd and port state
    scripts/install_supervisor.py --uninstall   # stop + remove both
    scripts/install_supervisor.py --dry-run     # print the plists, change nothing

`make serve` detaches the servers from the launching shell, which fixes "they
died when the terminal closed" for one session. It does not survive a reboot, a
crash, or a laptop waking up. That matters here because the trading loop re-arms
the equity stops — `day` orders that expire at every close — and it can only do
that while it is alive. "Running" has to mean running until an operator stops it.

Two agents because the two processes fail differently:

  * com.neza.backend   — the trading loop. `--reload` is deliberately absent: a
    supervised process must not restart mid-cycle because a file changed, and
    uvicorn's reloader parent/child split makes KeepAlive and PID tracking lie.
  * com.neza.frontend  — the Vite dev server for the dashboard.

The backend binds 0.0.0.0 and serves the built dashboard itself, so a phone on
the same Wi-Fi opens http://<mac-ip>:8000 and gets HTML, /api and /ws from one
origin with no Vite proxy in the path. That proxy is what a phone cannot get
through: iOS Safari allows six connections per host, and the dev server needs
~66 unbundled module requests plus a WebSocket upgrade before the stream will
ever open.

0.0.0.0 rather than `::`: uvicorn leaves IPV6_V6ONLY at the macOS default, so
`--host ::` answers on ::1 and refuses every IPv4 connection — including the
phone's, and including Vite's proxy target (http://127.0.0.1:8000).

This is not a new exposure. Vite proxies every /api call server side, POSTs
included, so the order-placing API and the live-trading flag were already
reachable from the LAN through :5173 — the loopback bind never isolated them.
The same trust assumption applies: anything on this Wi-Fi can trade until the
API requires a token.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
LOGS = ROOT / ".logs"
AGENTS = Path.home() / "Library" / "LaunchAgents"

LABELS = {"backend": "com.neza.backend", "frontend": "com.neza.frontend"}
PORTS = {"backend": 8000, "frontend": 5173}

# launchd starts jobs with almost nothing in the environment: no Homebrew, no
# pyenv, often no LANG. Anything the app shells out to has to be findable here.
BASE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _node() -> str:
    """Absolute node, because launchd will not consult a shell PATH."""
    found = shutil.which("node")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
        if Path(candidate).exists():
            return candidate
    return "node"  # let launchd fail loudly rather than silently picking a stub


def render(kind: str) -> dict:
    """Build the plist for `kind` ("backend" | "frontend") from this checkout."""
    label = LABELS[kind]
    LOGS.mkdir(exist_ok=True)

    if kind == "backend":
        program = [
            str(BACKEND / ".venv/bin/python"),
            "-m",
            "uvicorn",
            "app.main:app",
            # IPv4 wildcard: loopback for the Mac, the LAN address for the phone,
            # and the host Vite's proxy targets. `::` would be IPv6-only here.
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
        ]
        cwd = BACKEND
        out = LOGS / "backend.supervisor.log"
        err = LOGS / "backend.supervisor.err.log"
    else:
        program = [
            _node(),
            str(FRONTEND / "node_modules/vite/bin/vite.js"),
            "--host",
            "::",
            "--port",
            "5173",
            "--strictPort",
        ]
        cwd = FRONTEND
        out = LOGS / "vite.supervisor.log"
        err = LOGS / "vite.supervisor.err.log"

    return {
        "Label": label,
        "ProgramArguments": program,
        "WorkingDirectory": str(cwd),
        # Restart on crash and on clean exit: a trading loop that stops is a bug,
        # not a finished job. ThrottleInterval keeps a hard crash-loop from
        # spinning the fans at one restart per second.
        "KeepAlive": True,
        "RunAtLoad": True,
        "ThrottleInterval": 30,
        "EnvironmentVariables": {
            "PATH": BASE_PATH,
            "HOME": str(Path.home()),
            "LANG": "en_US.UTF-8",
            # Unbuffered, so .logs/ shows the failure that killed it, not the
            # last flush before the buffer was lost.
            "PYTHONUNBUFFERED": "1",
        },
        "StandardOutPath": str(out),
        "StandardErrorPath": str(err),
    }


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _loaded(label: str) -> bool:
    return _launchctl("print", f"{_domain()}/{label}").returncode == 0


def _bootout(label: str, timeout: float = 15.0) -> None:
    """Unload a job and wait for it to actually leave the domain.

    `launchctl bootout` returns before the job is gone; bootstrapping the same
    label in that window fails with "Bootstrap failed: 5: Input/output error",
    which reads like a broken plist but is only a race.
    """
    if not _loaded(label):
        return
    _launchctl("bootout", f"{_domain()}/{label}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _loaded(label):
            time.sleep(0.5)  # let launchd finish reaping the process
            return
        time.sleep(0.3)
    _launchctl("bootout", f"{_domain()}/{label}")
    time.sleep(1.5)


def _bootstrap(label: str, path: Path, attempts: int = 3) -> str | None:
    """Load the job. Returns an error string, or None on success."""
    error = None
    for attempt in range(attempts):
        result = _launchctl("bootstrap", _domain(), str(path))
        if result.returncode == 0 or _loaded(label):
            return None
        error = result.stderr.strip() or result.stdout.strip()
        time.sleep(1.5 * (attempt + 1))
    return error


def _dev_servers():
    """Reuse the port probes from dev_servers so both launch paths agree."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dev_servers

    return dev_servers


def _answers(port: int) -> bool:
    return _dev_servers()._answers(port)


def _listening(port: int) -> int | None:
    pids = _listeners(port)
    return pids[0] if pids else None


def _listeners(port: int) -> list[int]:
    return _dev_servers()._listeners(port)


def _servers(port: int) -> list[int]:
    """Listener PIDs collapsed to one per server: a reloader pair is one server."""
    return _dev_servers()._servers(port)


def _stop_adhoc() -> None:
    """Free the ports: `make serve` leftovers would crash-loop under launchd."""
    servers = _dev_servers()
    for name in ("backend", "frontend"):
        if servers._listening(servers.TARGETS[name]["port"]) is not None:
            servers._stop(name)


def _http_ok(kind: str, port: int, timeout: float = 3.0) -> bool:
    """True if the app answers over HTTP, not merely if the socket is bound.

    uvicorn binds its socket before the app has finished starting, so a TCP
    connect says "listening" while every request still hangs. "Up" has to mean
    answering.
    """
    path = "/api/system/health" if kind == "backend" else "/"
    for host in ("127.0.0.1", "[::1]"):
        try:
            with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=timeout) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            continue
    return False


def _wait_ready(kind: str, timeout: float = 40.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _answers(PORTS[kind]) and _http_ok(kind, PORTS[kind]):
            return True
        time.sleep(0.5)
    return False


def install() -> int:
    python = BACKEND / ".venv/bin/python"
    vite = FRONTEND / "node_modules/vite/bin/vite.js"
    if not python.exists():
        return _fail(f"missing {python} — run ./scripts/bootstrap.sh")
    if not vite.exists():
        return _fail(f"missing {vite} — run ./scripts/bootstrap.sh")

    # Unload first: launchd should stop its own children before we look at ports,
    # otherwise we kill them from underneath the job that is about to restart them.
    for label in LABELS.values():
        _bootout(label)
    _stop_adhoc()
    # Refuse to start on a port someone else still holds. Two listeners can
    # coexist on one port when they pick different address families — the client's
    # resolver then decides which backend answers, and both schedulers trade the
    # same account. Cheap check, catastrophic failure it prevents.
    for kind, port in PORTS.items():
        left = _listeners(port)
        if left:
            return _fail(
                f"port {port} still held by pid(s) {', '.join(map(str, left))} — "
                f"kill them first (make stop), then re-run make supervise"
            )
    AGENTS.mkdir(parents=True, exist_ok=True)

    for kind, label in LABELS.items():
        path = AGENTS / f"{label}.plist"
        path.write_bytes(plistlib.dumps(render(kind)))
        error = _bootstrap(label, path)
        if error:
            return _fail(f"{label}: launchctl bootstrap failed: {error}")
        print(f"{kind:<9} installed {path.name}")

    for kind, label in LABELS.items():
        if not _wait_ready(kind):
            # RunAtLoad should have started it; one explicit kick covers the case
            # where the job loaded before its dependencies were ready.
            _launchctl("kickstart", "-k", f"{_domain()}/{label}")
            if not _wait_ready(kind, timeout=25):
                print(f"{kind:<9} NOT answering on :{PORTS[kind]} — see {LOGS}/")
                return 1
        print(f"{kind:<9} up on :{PORTS[kind]}")

    print("\nSupervised. Starts at login, restarts on crash.")
    print("  make supervisor-status   # launchd state")
    print("  make unsupervise         # stop and remove")
    return 0


def uninstall() -> int:
    for kind, label in LABELS.items():
        if _loaded(label):
            _bootout(label)
            print(f"{kind:<9} unloaded {label}")
        path = AGENTS / f"{label}.plist"
        if path.exists():
            path.unlink()
            print(f"{kind:<9} removed {path.name}")
    # bootout leaves the process a moment to die; report what is actually left.
    time.sleep(1.5)
    for kind in LABELS:
        pid = _listening(PORTS[kind])
        print(f"{kind:<9} :{PORTS[kind]} " + (f"still bound by {pid}" if pid else "down"))
    return 0


def spawn_failure_hint(text: str) -> str | None:
    """Explain a job launchd refuses to spawn, from `launchctl print` output.

    Exit 78 (EX_CONFIG) with no pid is launchd failing to *exec* the program, not
    the program crashing. On macOS the usual cause is TCC: a LaunchAgent cannot
    start a binary inside a protected folder, and this checkout lives under
    ~/Documents, so posix_spawn returns EPERM — the job's own logs stay empty and
    only the system log says why, which is not where anyone looks.
    """
    if "last exit code = 78: EX_CONFIG" not in text or "pid = " in text:
        return None
    return (
        "launchd cannot spawn it (exit 78: EX_CONFIG) — macOS TCC blocks exec from a"
        " protected folder such as ~/Documents. `make serve` still works because it"
        " inherits your session's permissions; to supervise, move the checkout out of"
        " ~/Documents or grant Full Disk Access to the interpreter."
    )


def status() -> int:
    worst = 0
    for kind, label in LABELS.items():
        if not _loaded(label):
            print(f"{kind:<9} NOT LOADED — run make supervise")
            worst = 1
            continue
        text = _launchctl("print", f"{_domain()}/{label}").stdout
        state = next((ln.split("=", 1)[1].strip() for ln in text.splitlines() if "state = " in ln), "?")
        pid = next(
            (ln.split("=", 1)[1].strip() for ln in text.splitlines() if ln.strip().startswith("pid = ")),
            "-",
        )
        live = _listeners(PORTS[kind])
        healthy = _answers(PORTS[kind])
        print(f"{kind:<9} {state:<10} pid={pid:<7} :{PORTS[kind]} " + ("up" if healthy else "NOT answering"))
        servers = _servers(PORTS[kind])
        if len(servers) > 1:
            # Two servers on one port: the resolver decides which backend
            # answers, and both schedulers trade the same account. A uvicorn
            # reloader and its worker are one server, not two.
            worst = 1
            print(f"          {len(servers)} servers hold :{PORTS[kind]} ({', '.join(map(str, servers))}) — not a valid state")
        if not healthy:
            worst = 1
            if not live and state == "running":
                print("          launchd says running, nothing is listening — see the .supervisor.log")
        hint = spawn_failure_hint(text)
        if hint:
            # The job launchd will not start is the failure. A port that answers
            # anyway is `make serve`, not supervision.
            worst = 1
            print(f"          {hint}")
            if healthy:
                print("          the port answers from a process launchd does not own — not supervised")
    return worst


def dry_run() -> int:
    for kind in LABELS:
        print(f"# ---- {AGENTS / (LABELS[kind] + '.plist')} ----")
        print(plistlib.dumps(render(kind)).decode())
    return 0


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--uninstall", action="store_true", help="stop and remove the agents")
    group.add_argument("--status", action="store_true", help="report launchd and port state")
    group.add_argument("--dry-run", action="store_true", help="print the plists only")
    args = parser.parse_args()

    if args.uninstall:
        return uninstall()
    if args.status:
        return status()
    if args.dry_run:
        return dry_run()
    return install()


if __name__ == "__main__":
    raise SystemExit(main())
