#!/usr/bin/env python3
"""Mint the shared secret the dashboard sends to /api and /ws.

    make token           # create one if neza/.env has none, else show it
    make token-rotate    # replace it — every unlocked device asks again

The value is written as `API_TOKEN=` in neza/.env (gitignored). It is printed
here, to stdout, because there is nowhere else to read it back: the server logs
only *whether* a token is set, never what it is. Rotating is the recovery path
for a token that was pasted into the wrong place.

The file is edited in place — every other line of .env is left alone, because
that file is hand-written and holds the broker keys.
"""
from __future__ import annotations

import re
import secrets
import sys
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
KEY = "API_TOKEN"


def read_token(text: str) -> str:
    """The token in .env text, or "" when the line is missing or empty."""
    match = re.search(rf"^{KEY}=(.*)$", text, re.MULTILINE)
    if not match:
        return ""
    # Quoted and space-padded values are read as the token they contain, so a
    # hand-edited line still compares equal to what the browser sends.
    return match.group(1).strip().strip("\"'").strip()


def with_token(text: str, token: str) -> str:
    """`text` with API_TOKEN set, appending the line when it is absent.

    `re.sub` with a function rather than a replacement string: a token is
    base64url, but a hand-edited one could contain a backslash and a pattern
    replacement would then either fail or silently rewrite it.
    """
    line = f"{KEY}={token}"
    if re.search(rf"^{KEY}=", text, re.MULTILINE):
        return re.sub(rf"^{KEY}=.*$", lambda _m: line, text, count=1, flags=re.MULTILINE)
    separator = "" if not text or text.endswith("\n") else "\n"
    tail = "" if not text or text.endswith("\n\n") else "\n"
    return f"{text}{separator}{tail}{line}\n"


def main(argv: list[str] | None = None, env_path: Path | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = ENV_PATH if env_path is None else env_path
    rotate = "--rotate" in args

    text = path.read_text(encoding="utf-8") if path.exists() else ""
    token = read_token(text)
    if not token or rotate:
        token = secrets.token_urlsafe(32)
        path.write_text(with_token(text, token), encoding="utf-8")
        state = "rotated — restart the API, then unlock each device again" if rotate else "written"
    else:
        state = "already set (use 'make token-rotate' to replace it)"

    print(token)
    print(f"API_TOKEN in {path}: {state}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
