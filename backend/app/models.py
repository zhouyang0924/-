from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """A registered account. Owns the tasks they upload.

    Email is the login identifier (lowercased / trimmed at the route
    layer). ``hashed_password`` stores a passlib-encoded bcrypt digest;
    raw passwords are never persisted. ``display_name`` is optional —
    falls back to the email's local-part on the frontend when unset.

    The ``is_active`` flag lets us soft-disable an account without
    deleting their data (e.g. abuse, payment lapsed); the auth dependency
    rejects requests from inactive users.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(64), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )


class Session(Base):
    """Server-side bearer-token session.

    We picked DB-backed sessions over JWT because contracts are sensitive
    enough that immediate revocation matters (compromised laptop, "log
    out everywhere", etc.). The token itself is a random 32-byte
    URL-safe string the client sends in the ``Authorization: Bearer ...``
    header (or, for ``EventSource`` connections that can't set headers,
    the ``?token=`` query string).
    """

    __tablename__ = "sessions"

    # The token IS the primary key — saves a JOIN at the cost of using a
    # 43-char string PK, which is fine at any plausible session count.
    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    # Optional UA / IP capture for the "where am I logged in" UI later.
    user_agent: Mapped[str] = mapped_column(String(255), default="")


class Task(Base):
    """Single contract-review job.

    Each row tracks one uploaded contract from intake to finished analysis.
    The pipeline writes its outputs into the various ``result_*`` columns
    so the frontend can render partial state during streaming, and so a
    finished task is fully self-contained for display / share / export.
    """

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    filename: Mapped[str] = mapped_column(String(512))
    file_type: Mapped[str] = mapped_column(String(32))  # pdf | docx | image | text
    original_text: Mapped[str] = mapped_column(Text, default="")
    # SHA-256 of the cleaned ``original_text``. Used to dedup re-uploads of
    # the same contract so we don't burn API budget twice. Empty for legacy rows.
    content_hash: Mapped[str] = mapped_column(String(64), default="", index=True)

    # Owning user for the new account system (P0-1). NULL = legacy task
    # uploaded before accounts existed; the routes treat those as
    # belonging to a "shared pool" the first authenticated user can claim
    # via /api/auth/claim-legacy. Indexed because every list / detail
    # query filters by it post-launch.
    owner_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("users.id", ondelete="SET NULL"),
        default=None,
        nullable=True,
        index=True,
    )

    status: Mapped[str] = mapped_column(String(32), default="pending")
    error_msg: Mapped[str] = mapped_column(Text, default="")

    # Stage flags so the SSE stream can resume / report progress.
    progress: Mapped[dict] = mapped_column(JSON, default=dict)

    # Figures / scans extracted from the raw PDF (no LLM involved). Kept
    # because contracts often include attached floor plans, equipment
    # photos, signature pages, or stamped seal images that the user may
    # want to inspect alongside the textual analysis.
    result_figures: Mapped[list] = mapped_column(JSON, default=list)

    # Structured contract review payload (populated by the
    # ``contract_review`` analyzer). Shape (current draft):
    # {
    #   "overview":         {...ContractOverview...},
    #   "clauses":          [{...ClauseAnalysis...}, ...],
    #   "missing_clauses":  [{...MissingClause...}, ...],
    #   "summary":          "...",
    # }
    result_contract: Mapped[dict] = mapped_column(JSON, default=dict)

    # Surface the detected contract type as a top-level column so the
    # history list can filter by "只看劳动合同" without parsing the JSON
    # blob on every row. Mirrors ``result_contract.overview.contract_type``.
    contract_type: Mapped[str | None] = mapped_column(
        String(64), default=None, nullable=True, index=True
    )

    # User-applied organisation: free-form string tags + a boolean star.
    # Both are mutated via PATCH /api/tasks/{id}/tags and /star and surfaced
    # in TaskBrief so the history list can render them without a refetch.
    tags: Mapped[list] = mapped_column(JSON, default=list)
    starred: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # Public read-only share token. NULL = task is private. Anyone with the
    # token can read the analysis result via /api/share/{token} without
    # needing AUTH_TOKEN. Generated by POST /tasks/{id}/share.
    #
    # NOTE: contracts are intrinsically sensitive — the share endpoint
    # additionally redacts ``original_text`` so a shared link can't leak
    # the raw contract content.
    share_token: Mapped[str | None] = mapped_column(
        String(48), default=None, nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )
