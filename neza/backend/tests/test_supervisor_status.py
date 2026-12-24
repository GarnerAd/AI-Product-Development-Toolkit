"""`make supervisor-status` must name the reason launchd did not start a job.

A job launchd refuses to *exec* exits 78 (EX_CONFIG) and writes nothing to its
own logs, so without this the status line reads "NOT answering — see .logs/"
while the logs stay empty.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "install_supervisor.py"


def _module():
    spec = importlib.util.spec_from_file_location("install_supervisor", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_launchd_exec_failure_names_tcc_and_documents():
    job = (
        "gui/501/com.neza.backend = {\n"
        "\tactive count = 0\n"
        "\tstate = spawn scheduled\n"
        "\truns = 4\n"
        "\tlast exit code = 78: EX_CONFIG\n"
        "}\n"
    )

    hint = _module().spawn_failure_hint(job)

    assert hint is not None
    assert "EX_CONFIG" in hint
    assert "~/Documents" in hint
    assert "make serve" in hint


def test_a_running_job_is_not_reported_as_a_spawn_failure():
    """`last exit code` outlives the failure; a live pid means it did start."""
    job = (
        "\tstate = running\n"
        "\tpid = 22166\n"
        "\tlast exit code = 78: EX_CONFIG\n"
    )

    assert _module().spawn_failure_hint(job) is None


def test_other_states_stay_quiet():
    job = "\tstate = running\n\tpid = 22166\n\tlast exit code = 0\n"

    assert _module().spawn_failure_hint(job) is None
