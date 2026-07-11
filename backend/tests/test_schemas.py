"""Regression tests for the Pydantic response schemas.

The most important contract here is that server-only sentinel keys
stashed inside ``Task.result_contract`` (currently just
``_pending_user_role``) must never leak to API consumers — frontend,
share viewers, or external integrators.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.schemas import (
    INTERNAL_RESULT_CONTRACT_KEYS,
    SharedTask,
    TaskDetail,
    _public_result_contract,
)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def test_public_result_contract_strips_internal_keys() -> None:
    """The helper strips every key in ``INTERNAL_RESULT_CONTRACT_KEYS``
    while keeping the rest of the payload intact."""
    rc = {
        "_pending_user_role": {"role": "乙方", "name": "李四"},
        "overview": {"contract_type": "租赁"},
        "summary": "hello",
    }
    cleaned = _public_result_contract(rc)
    for k in INTERNAL_RESULT_CONTRACT_KEYS:
        assert k not in cleaned, f"{k} leaked through _public_result_contract"
    assert cleaned["overview"] == {"contract_type": "租赁"}
    assert cleaned["summary"] == "hello"


def test_public_result_contract_handles_none_and_non_dict() -> None:
    """Defensive: must not raise on None or unexpected types."""
    assert _public_result_contract(None) == {}
    assert _public_result_contract([]) == {}
    assert _public_result_contract("nope") == {}


# ---------------------------------------------------------------------------
# TaskDetail
# ---------------------------------------------------------------------------


def _make_task_detail(rc: dict) -> TaskDetail:
    """Build a minimally-valid TaskDetail from a result_contract payload."""
    now = datetime.now(timezone.utc)
    return TaskDetail.model_validate(
        {
            "id": "t1",
            "filename": "test.pdf",
            "file_type": "pdf",
            "status": "done",
            "created_at": now,
            "updated_at": now,
            "result_contract": rc,
        }
    )


def test_task_detail_scrubs_pending_user_role_sentinel() -> None:
    """Regression: ``_pending_user_role`` must NOT be serialized to the
    client. It's a server-side bookkeeping key used to carry the user's
    chosen perspective across a contract_review rerun."""
    td = _make_task_detail(
        {
            "_pending_user_role": {"role": "乙方", "name": "李四"},
            "overview": {"contract_type": "租赁"},
        }
    )
    assert "_pending_user_role" not in td.result_contract
    assert td.result_contract["overview"] == {"contract_type": "租赁"}


def test_task_detail_scrubs_legacy_string_sentinel() -> None:
    """The pre-dict sentinel shape was a bare string — same rule applies."""
    td = _make_task_detail({"_pending_user_role": "乙方"})
    assert "_pending_user_role" not in td.result_contract


def test_task_detail_handles_empty_result_contract() -> None:
    """No-op on the common done-task shape."""
    td = _make_task_detail({})
    assert td.result_contract == {}


# ---------------------------------------------------------------------------
# SharedTask (public share endpoint)
# ---------------------------------------------------------------------------


def test_shared_task_also_scrubs_internal_keys() -> None:
    """The public share endpoint is the highest-risk leak point — a
    shared link could otherwise expose the sentinel to anyone."""
    now = datetime.now(timezone.utc)
    st = SharedTask.model_validate(
        {
            "id": "t1",
            "filename": "test.pdf",
            "file_type": "pdf",
            "created_at": now,
            "result_contract": {
                "_pending_user_role": {"role": "乙方", "name": "李四"},
                "summary": "public summary",
            },
        }
    )
    assert "_pending_user_role" not in st.result_contract
    assert st.result_contract["summary"] == "public summary"
