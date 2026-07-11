from __future__ import annotations

import logging
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()

engine = create_async_engine(settings.db_url, echo=False, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


# ----------------------------------------------------------------------------
# Tiny SQLite "additive only" migration helper.
#
# We don't use Alembic for this small project, but we still want to be able to
# add new columns to existing tables without users losing their history. The
# pattern below: introspect existing columns via PRAGMA, ALTER TABLE if a
# model field is missing. Only supports SQLite — for Postgres/MySQL deploys
# the user should adopt a real migration tool.
# ----------------------------------------------------------------------------

# Columns the application requires to be present on the ``tasks`` table.
# Format: column_name → (SQL DDL fragment, optional CREATE INDEX SQL).
_TASKS_ADDITIVE_COLUMNS: dict[str, tuple[str, str | None]] = {
    "content_hash": (
        "ALTER TABLE tasks ADD COLUMN content_hash VARCHAR(64) DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS ix_tasks_content_hash ON tasks(content_hash)",
    ),
    # User-organisation columns added in v0.4.
    "tags": (
        "ALTER TABLE tasks ADD COLUMN tags JSON DEFAULT '[]'",
        None,
    ),
    "starred": (
        "ALTER TABLE tasks ADD COLUMN starred BOOLEAN DEFAULT 0",
        "CREATE INDEX IF NOT EXISTS ix_tasks_starred ON tasks(starred)",
    ),
    "share_token": (
        "ALTER TABLE tasks ADD COLUMN share_token VARCHAR(48)",
        "CREATE INDEX IF NOT EXISTS ix_tasks_share_token ON tasks(share_token)",
    ),
    # PDF attachment images (floor plans / equipment photos / stamped
    # signature pages). Empty list for plain-text contracts.
    "result_figures": (
        "ALTER TABLE tasks ADD COLUMN result_figures JSON DEFAULT '[]'",
        None,
    ),
    # Structured contract review payload — populated by the
    # ``contract_review`` analyzer.
    "result_contract": (
        "ALTER TABLE tasks ADD COLUMN result_contract JSON DEFAULT '{}'",
        None,
    ),
    # Detected contract type, surfaced as a top-level column so the
    # history list can filter by it without parsing the JSON blob.
    "contract_type": (
        "ALTER TABLE tasks ADD COLUMN contract_type VARCHAR(64)",
        "CREATE INDEX IF NOT EXISTS ix_tasks_contract_type ON tasks(contract_type)",
    ),
    # User-account system (v0.5). Nullable: tasks uploaded before
    # accounts existed remain unowned ("legacy" / shared pool).
    "owner_id": (
        "ALTER TABLE tasks ADD COLUMN owner_id VARCHAR(32)",
        "CREATE INDEX IF NOT EXISTS ix_tasks_owner_id ON tasks(owner_id)",
    ),
}


async def _sqlite_migrate(conn) -> None:
    """Apply any missing additive columns to the ``tasks`` table on SQLite."""
    res = await conn.execute(text("PRAGMA table_info(tasks)"))
    existing = {row[1] for row in res.fetchall()}  # row[1] is the column name
    for col, (alter_sql, index_sql) in _TASKS_ADDITIVE_COLUMNS.items():
        if col not in existing:
            logger.info("sqlite migrate: adding column %s", col)
            await conn.execute(text(alter_sql))
            if index_sql:
                await conn.execute(text(index_sql))


async def init_db() -> None:
    # Import models so they register with Base before create_all
    from . import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Only run the lightweight migration on SQLite; other backends should
        # use a real migration tool.
        if engine.url.get_backend_name() == "sqlite":
            await _sqlite_migrate(conn)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
