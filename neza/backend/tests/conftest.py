"""Test-session defaults.

The suite runs unlocked. A machine that serves the dashboard to a phone has a
real `API_TOKEN` in `neza/.env`, and `Settings` reads that file — so without
this every test that calls `/api` would be answered with a 401. The guard is
right; the session is what makes the other tests readable. `test_api_auth.py`
sets a token for the tests that are about the guard.
"""
from __future__ import annotations

import os

from app.config import get_settings

# An environment variable outranks the env_file in pydantic-settings, so this
# wins over whatever the developer's .env says.
os.environ["API_TOKEN"] = ""

# Any Settings built during collection is now stale.
get_settings.cache_clear()
