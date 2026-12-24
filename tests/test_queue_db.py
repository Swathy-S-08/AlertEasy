import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.agentic_rag import rewrite_alert_agentic
from src.alerts import LANGUAGES, format_alert_document, load_alerts, rewrite_alert
from src.queue_db import (
    REJECTION_REASONS,
    QueueDB,
    format_expiry_countdown,
    read_cap_queue_metadata,
)

ALERTS_DIR = Path(__file__).resolve().parent.parent / "data" / "alerts"


def _t(offset_hours: float = 0) -> datetime:
    return datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc) + timedelta(hours=offset_hours)


def test_schema_columns_and_unique_key(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    with sqlite3.connect(db.db_path) as conn:
        msg_cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
        log_cols = {row[1] for row in conn.execute("PRAGMA table_info(status_log)").fetchall()}

    expected_msg_cols = {
        "id",
        "alert_id",
        "language",
        "version",
        "text",
        "status",
        "flag_source",
        "flag_reason",
        "severity",
        "urgency",
        "expires_at",
        "reviewer",
        "created_at",
        "updated_at",
    }
    expected_log_cols = {"id", "message_id", "from_status", "to_status", "who", "reason", "time"}
    assert expected_msg_cols.issubset(msg_cols)
    assert expected_log_cols.issubset(log_cols)

    db.insert_draft("A1", "English", "msg", "Moderate", "Expected", _t(5).isoformat(), version=1, now=_t())
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_draft("A1", "English", "dup", "Moderate", "Expected", _t(5).isoformat(), version=1, now=_t())


def test_insert_routes_failed_check_to_flagged_and_logs(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid_ok = db.insert_draft(
        "A1", "English", "ok draft", "Moderate", "Expected", _t(5).isoformat(), check_passed=True, now=_t()
    )
    mid_bad = db.insert_draft(
        "A2",
        "हिन्दी",
        "bad draft",
        "Severe",
        "Immediate",
        _t(5).isoformat(),
        check_passed=False,
        check_reason="Missing number 40",
        now=_t(),
    )
    assert db.get_message(mid_ok)["status"] == "pending"
    bad = db.get_message(mid_bad)
    assert bad["status"] == "flagged"
    assert bad["flag_source"] == "checker"
    assert bad["flag_reason"] == "Missing number 40"

    assert len(db.get_status_log(mid_ok)) == 1
    assert db.get_status_log(mid_bad)[0]["to_status"] == "flagged"


def test_pending_sort_order_cancel_severity_urgency_age(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    exp = _t(24).isoformat()
    db.insert_draft("mod_future", "English", "m", "Moderate", "Future", exp, now=_t(0))
    db.insert_draft("mod_imm_old", "English", "m", "Moderate", "Immediate", exp, now=_t(1))
    db.insert_draft("mod_imm_new", "English", "m", "Moderate", "Immediate", exp, now=_t(2))
    db.insert_draft("sev_exp", "English", "m", "Severe", "Expected", exp, now=_t(3))
    db.insert_draft("ext_fut", "English", "m", "Extreme", "Future", exp, now=_t(4))
    db.insert_draft("cancel_low", "English", "cancel", "Minor", "Past", exp, msg_type="Cancel", now=_t(5))

    ordered = [r["alert_id"] for r in db.get_pending_messages()]
    assert ordered == [
        "cancel_low",
        "ext_fut",
        "sev_exp",
        "mod_imm_old",
        "mod_imm_new",
        "mod_future",
    ]


def test_source_conflict_blocks_approval(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid = db.insert_draft(
        "CONF-1",
        "English",
        "Conflicting expiry",
        "Severe",
        "Immediate",
        _t(5).isoformat(),
        source_conflict_reason="Headline says 12 hours, expires says 24 hours",
        now=_t(),
    )
    msg = db.get_message(mid)
    assert msg["flag_source"] == "source_conflict"
    assert msg["status"] == "flagged"

    # Even if forced back into pending while source_conflict remains unresolved, Approve must fail.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE messages SET status = 'pending' WHERE id = ?", (mid,))
    with pytest.raises(ValueError, match="source-conflict"):
        db.approve_message(mid, "Ravi", now=_t(1))


def test_reject_requires_allowed_reason_and_stores_note(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid = db.insert_draft("A1", "English", "draft", "Moderate", "Expected", _t(5).isoformat(), now=_t())

    with pytest.raises(ValueError, match="Invalid rejection reason"):
        db.reject_message(mid, "Asha", "bad reason", now=_t(1))

    assert "hedging changed" in REJECTION_REASONS
    db.reject_message(mid, "Asha", "hedging changed", note="likely became certain", now=_t(1))
    msg = db.get_message(mid)
    assert msg["status"] == "flagged"
    assert msg["flag_source"] == "reviewer"
    assert msg["flag_reason"] == "hedging changed: likely became certain"

    log = db.get_status_log(mid)
    assert (log[-1]["from_status"], log[-1]["to_status"], log[-1]["who"]) == ("pending", "flagged", "Asha")


def test_edit_approved_message_returns_to_pending_and_rechecks(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid = db.insert_draft("A1", "English", "orig", "Moderate", "Expected", _t(5).isoformat(), now=_t())
    db.approve_message(mid, "Ravi", now=_t(1))
    assert db.get_message(mid)["status"] == "approved"
    assert mid in db.get_approval_times()

    new_status = db.edit_message(mid, "edited ok", "Meera", check_passed=True, now=_t(2))
    assert new_status == "pending"
    assert db.get_message(mid)["status"] == "pending"

    # Editing again with failed check moves to flagged with checker source.
    new_status2 = db.edit_message(mid, "bad 999", "Meera", check_passed=False, check_reason="bad digits", now=_t(3))
    assert new_status2 == "flagged"
    assert db.get_message(mid)["flag_source"] == "checker"

    statuses = [e["to_status"] for e in db.get_status_log(mid)]
    assert statuses == ["pending", "approved", "pending", "flagged"]


def test_regenerate_with_feedback_returns_to_pending(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid = db.insert_draft("A1", "English", "bad draft", "Moderate", "Expected", _t(5).isoformat(), now=_t())
    db.reject_message(mid, "Asha", "instruction missing", note="add evacuate", now=_t(1))
    assert db.get_message(mid)["status"] == "flagged"

    status = db.regenerate_with_feedback(
        mid,
        "good draft with evacuate",
        who="agentic_rag",
        check_passed=True,
        feedback="instruction missing: add evacuate",
        now=_t(2),
    )
    assert status == "pending"
    msg = db.get_message(mid)
    assert msg["status"] == "pending"
    assert msg["version"] == 2
    assert msg["flag_source"] is None
    assert msg["flag_reason"] is None

    # Verify feedback is passed into rewrite_alert_agentic prompt.
    alert = load_alerts(ALERTS_DIR)[9]
    ref = rewrite_alert(alert)[1][0]
    seen_prompts = []

    def fake_llm(prompt):
        seen_prompts.append(prompt)
        return ref

    result = rewrite_alert_agentic(
        alert,
        LANGUAGES[0],
        lambda q, k: [(format_alert_document(alert), f"{alert.identifier}__0")],
        fake_llm,
        reference_draft=ref,
        reviewer_feedback="instruction missing: keep evacuation note",
    )
    assert "instruction missing: keep evacuation note" in seen_prompts[0]
    assert result.grounded is True


def test_expiry_and_superseding_on_update_or_cancel(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    mid_exp = db.insert_draft("EXP-1", "English", "old", "Moderate", "Expected", _t(-1).isoformat(), now=_t(-2))
    mid_live = db.insert_draft("LIVE-1", "English", "live", "Moderate", "Expected", _t(5).isoformat(), now=_t(0))
    assert db.expire_overdue_messages(now=_t(0)) == 1
    assert db.get_message(mid_exp)["status"] == "expired"
    assert db.get_message(mid_live)["status"] == "pending"

    # Newer Update for same alert_id supersedes older active version.
    mid_upd = db.insert_draft(
        "LIVE-1", "English", "updated", "Severe", "Immediate", _t(6).isoformat(), msg_type="Update", now=_t(1)
    )
    assert db.get_message(mid_live)["status"] == "superseded"
    assert db.get_message(mid_upd)["status"] == "pending"

    # Newer Cancel referencing another alert supersedes it and sits at top of Pending.
    mid_cancel = db.insert_draft(
        "CANCEL-1", "English", "cancelled", "Minor", "Future", _t(6).isoformat(), msg_type="Cancel", now=_t(2)
    )
    assert db.supersede_referenced_alerts(["LIVE-1"], "CANCEL-1", "Cancel", now=_t(2)) == 1
    assert db.get_message(mid_upd)["status"] == "superseded"
    assert db.get_pending_messages()[0]["id"] == mid_cancel


def test_seed_from_real_alerts_persists_across_instances(tmp_path):
    db_path = tmp_path / "queue.db"
    db1 = QueueDB(db_path)
    alerts = load_alerts(ALERTS_DIR)
    inserted, meta_map = db1.seed_from_alerts(alerts, ALERTS_DIR, now=_t())
    assert inserted == 30
    assert meta_map["IN-1796831248271031_31"].urgency == "Immediate"
    assert meta_map["IN-1797065753009040_40"].urgency == "Future"

    # Re-opening DB must keep all rows and not re-insert duplicates.
    db2 = QueueDB(db_path)
    inserted2, _ = db2.seed_from_alerts(alerts, ALERTS_DIR, now=_t())
    assert inserted2 == 0
    assert len(db2.get_messages()) == 30
    assert read_cap_queue_metadata(ALERTS_DIR / "alert_08.xml").msg_type == "Alert"
    assert "Expires in" in format_expiry_countdown(_t(2).isoformat(), now=_t(0))
    assert "Expired" in format_expiry_countdown(_t(-2).isoformat(), now=_t(0))
