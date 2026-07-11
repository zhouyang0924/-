"""Pytest configuration shared by all backend tests.

Adds ``backend/`` to ``sys.path`` so tests can do ``from app import ...``
without an editable install, and forces ``AUTH_TOKEN``/DeepSeek env vars
to known values so tests don't depend on the developer's ``.env``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Make ``app`` importable as a top-level package.
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# Deterministic settings during tests.
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key-not-used")
os.environ.setdefault("DEEPSEEK_BASE_URL", "https://example.invalid")
os.environ.setdefault("DEEPSEEK_MODEL", "deepseek-chat")
os.environ.setdefault("DATA_DIR", str(BACKEND_DIR / ".pytest_data"))
os.environ.setdefault(
    "DB_URL", "sqlite+aiosqlite:///:memory:"
)
os.environ.setdefault("AUTH_TOKEN", "")
