"""`make token` writes the secret the API asks for.

The file it edits is `neza/.env` — hand-written, holds the broker keys, and not
in git. A rewrite that dropped a line would be discovered at the worst possible
moment, and minting a fresh token on every run would sign every phone out for
no reason. So: the API_TOKEN line is set in place, the rest is left alone, and
a second run just prints what is already there.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "set_api_token.py"


def _module():
    spec = importlib.util.spec_from_file_location("set_api_token", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_with_token_sets_the_line_in_place_and_keeps_the_rest() -> None:
    module = _module()
    text = "TRADING_MODE=PAPER\nAPI_TOKEN=\nALPACA_API_KEY=keep-me\n"
    assert module.with_token(text, "fresh") == (
        "TRADING_MODE=PAPER\nAPI_TOKEN=fresh\nALPACA_API_KEY=keep-me\n"
    )


def test_with_token_appends_the_line_when_it_is_missing() -> None:
    module = _module()
    assert module.with_token("TRADING_MODE=PAPER", "fresh").endswith("\nAPI_TOKEN=fresh\n")


def test_read_token_ignores_quotes_and_whitespace() -> None:
    module = _module()
    assert module.read_token('API_TOKEN="  abc123  "\n') == "abc123"
    assert module.read_token("TRADING_MODE=PAPER\n") == ""


def test_a_second_run_does_not_mint_a_new_token(tmp_path: Path) -> None:
    module = _module()
    env = tmp_path / ".env"
    env.write_text("TRADING_MODE=PAPER\n", encoding="utf-8")

    module.main([], env)
    first = module.read_token(env.read_text(encoding="utf-8"))
    module.main([], env)
    second = module.read_token(env.read_text(encoding="utf-8"))

    assert first and first == second
    # Long enough that guessing it is not the cheapest way in.
    assert len(first) >= 32
    # Everything that was in the file is still in the file.
    assert "TRADING_MODE=PAPER" in env.read_text(encoding="utf-8")


def test_rotate_replaces_the_token(tmp_path: Path) -> None:
    module = _module()
    env = tmp_path / ".env"
    module.main([], env)
    first = module.read_token(env.read_text(encoding="utf-8"))

    module.main(["--rotate"], env)
    rotated = module.read_token(env.read_text(encoding="utf-8"))

    assert rotated and rotated != first
    assert env.read_text(encoding="utf-8").count("API_TOKEN=") == 1


def test_the_script_targets_the_real_env_file() -> None:
    """A `make token` that wrote somewhere else would set nothing at all."""
    module = _module()
    assert module.ENV_PATH == SCRIPT.parents[1] / ".env"
