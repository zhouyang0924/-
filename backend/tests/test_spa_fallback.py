"""Regression tests for the SPA fallback path containment check.

Earlier, ``main.spa_fallback`` would happily serve any file the resolved
``FRONTEND_DIR / full_path`` pointed at, which made path-traversal
escapes (e.g. ``GET /../etc/passwd``) a worry — Starlette's ``path``
converter does not normalise ``..`` segments. We now require the
resolved candidate to live under the resolved frontend dir.

The safety logic lives in the pure ``main.resolve_spa_path`` helper so
these tests don't have to spin up TestClient / reload the module.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.main import resolve_spa_path


@pytest.fixture
def fake_frontend(tmp_path: Path) -> Path:
    """Throwaway frontend tree with an index.html, an asset, and a sibling
    secret file we hope nobody can reach."""
    static = tmp_path / "static"
    assets = static / "assets"
    assets.mkdir(parents=True)
    (static / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    (assets / "app.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("PRIVATE", encoding="utf-8")
    return static


def test_returns_existing_asset(fake_frontend: Path) -> None:
    target = resolve_spa_path(fake_frontend, "assets/app.css")
    assert target is not None
    assert target.name == "app.css"
    assert target.is_relative_to(fake_frontend.resolve())


def test_returns_index_directly(fake_frontend: Path) -> None:
    target = resolve_spa_path(fake_frontend, "index.html")
    assert target is not None
    assert target.name == "index.html"


def test_unknown_path_returns_none(fake_frontend: Path) -> None:
    """SPA virtual route — file doesn't exist; caller should serve index."""
    assert resolve_spa_path(fake_frontend, "tasks/123") is None


def test_traversal_is_blocked(fake_frontend: Path) -> None:
    """``../secret.txt`` resolves outside the frontend dir and must NOT be
    returned even though the file exists."""
    assert resolve_spa_path(fake_frontend, "../secret.txt") is None


def test_traversal_with_subdir_is_blocked(fake_frontend: Path) -> None:
    assert resolve_spa_path(fake_frontend, "assets/../../secret.txt") is None


def test_absolute_path_is_blocked(fake_frontend: Path) -> None:
    """A leading ``/`` makes ``Path / "/etc"`` resolve to /etc on POSIX
    or C:\\etc on Windows; either way the containment check rejects it."""
    # Use a path that obviously isn't inside the temp frontend.
    other = fake_frontend.parent / "secret.txt"
    assert other.exists()  # sanity — the secret file is real
    assert resolve_spa_path(fake_frontend, str(other)) is None


def test_empty_path_returns_none(fake_frontend: Path) -> None:
    assert resolve_spa_path(fake_frontend, "") is None


def test_directory_path_returns_none(fake_frontend: Path) -> None:
    """Even a path that resolves *inside* the frontend dir but points at a
    directory (rather than a file) shouldn't be served — FileResponse on a
    directory would either error or expose its listing."""
    assert resolve_spa_path(fake_frontend, "assets") is None
