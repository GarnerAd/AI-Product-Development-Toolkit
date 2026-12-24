#!/usr/bin/env python3
"""Verify the LLM endpoint and detect silent heuristic fallback.

`services/llm/deepseek.py` swallows every API error and returns a keyword
heuristic, so a revoked key or an unfunded account looks identical to success in
the agent log. This script probes the configured endpoint directly to surface the
real status code, then reports which path `sentiment_summary()` actually took.

Works against any OpenAI-compatible endpoint (DeepSeek by default; override with
LLM_BASE_URL / LLM_MODEL / LLM_API_KEY).

    cd neza/backend
    .venv/bin/python ../scripts/check_llm.py

Exit code 0 when the LLM replied, 1 when sentiment fell back to the heuristic.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.services.llm.deepseek import _resolve, llm_status, sentiment_summary  # noqa: E402

HEADLINES = [
    "Nvidia beats estimates and raises guidance on record AI chip demand",
    "Fed officials signal patience on rate cuts as inflation stays sticky",
    "Crude slides after a surprise build in US inventories",
]

# The heuristic path is the only one whose summary matches this phrasing.
HEURISTIC_MARKER = "bearish keyword signals"


def probe(llm) -> tuple[str, str]:
    """Return (status, detail) from a minimal chat-completion request."""
    try:
        resp = httpx.post(
            llm.url,
            headers={"Authorization": f"Bearer {llm.key}"} if llm.key else {},
            json={
                "model": llm.model,
                "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
                "max_tokens": 5,
            },
            timeout=25.0,
        )
    except Exception as exc:  # noqa: BLE001 — surface any transport failure
        return "transport-error", f"{type(exc).__name__}: {exc}"

    if resp.status_code == 200:
        body = resp.json()
        text = body["choices"][0]["message"]["content"].strip()
        return "200", f"reply={text!r} usage={json.dumps(body.get('usage') or {})}"

    try:
        error = resp.json().get("error", {})
        message = str(error.get("message", ""))[:200]
        return str(resp.status_code), f"{error.get('type', '?')}: {message}"
    except ValueError:
        return str(resp.status_code), resp.text[:200]


def main() -> int:
    settings = get_settings()
    llm = _resolve()

    print(f"env_file         : {settings.model_config['env_file']}")
    print(f"endpoint         : {llm.url}")
    print(f"model            : {llm.model}")
    print(f"timeout          : {llm.timeout:.0f}s")
    if llm.key:
        source = "LLM_API_KEY" if (getattr(settings, 'llm_api_key', '') or '').strip() else "DEEPSEEK_API_KEY"
        print(f"{source:<17}: set (len {len(llm.key)})")
    elif llm.is_local:
        print("auth             : not required (local endpoint)")
    else:
        print("auth             : MISSING")

    if not llm.configured:
        print("\nNo key configured, so sentiment always uses the keyword heuristic.")
        return 1

    print("\n-- direct API probe --")
    status, detail = probe(llm)
    print(f"HTTP status      : {status}")
    print(f"detail           : {detail}")

    print("\n-- sentiment_summary() --")
    result = sentiment_summary(HEADLINES)
    fell_back = HEURISTIC_MARKER in result["summary"]
    print(f"tone             : {result['tone']}")
    print(f"summary          : {result['summary']}")
    print(f"path             : {'HEURISTIC (LLM unusable)' if fell_back else 'LLM'}")
    print(f"health record    : {json.dumps(llm_status()['last_call'])}")

    if fell_back:
        print("\nRESULT: fallback - the analyst is keyword-counting, not reasoning.")
        return 1
    print("\nRESULT: LLM reachable and responding.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
