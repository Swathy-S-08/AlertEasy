"""SQLite-backed message queue and audit log for AlertEasy."""

from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from src.alerts import Alert, CAP_NS, LANGUAGES, rewrite_alert, validate_draft

VALID_STATUSES = ("pending", "approved", "flagged", "expired", "superseded")
VALID_FLAG_SOURCES = ("checker", "reviewer", "source_conflict")
REJECTION_REASONS = (
    "wrong place",
    "wrong time/number",
    "hedging changed",
    "instruction missing",
    "unreadable",
    "wrong language",
    "other",
)

SEVERITY_RANK: Dict[str, int] = {
    "extreme": 0,
    "severe": 1,
    "moderate": 2,
    "minor": 3,
    "unknown": 4,
}
URGENCY_RANK: Dict[str, int] = {
    "immediate": 0,
    "expected": 1,
    "future": 2,
    "past": 3,
    "unknown": 4,
}

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / ".alert_easy" / "queue.db"


@dataclass
class CapQueueMetadata:
    alert_id: str
    msg_type: str
    urgency: str
    severity: str
    expires_at: str
    referenced_ids: List[str]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat(timespec="seconds")


def parse_timestamp(value: str) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp into a timezone-aware datetime."""
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_references(references_text: str) -> List[str]:
    """Extract referenced CAP alert identifiers from `<cap:references>`."""
    refs: List[str] = []
    for group in (references_text or "").split():
        parts = [part.strip() for part in group.split(",") if part.strip()]
        if len(parts) >= 2:
            refs.append(parts[1])
        elif parts:
            refs.append(parts[0])
    return refs


def read_cap_queue_metadata(xml_path: Path) -> CapQueueMetadata:
    """Read queue-scheduling metadata (`msgType`, `urgency`, `expires`, `references`) from CAP XML."""
    root = ET.parse(xml_path).getroot()
    infos = root.findall("cap:info", CAP_NS)
    en_info = next(
        (i for i in infos if (i.findtext("cap:language", "", CAP_NS) or "").strip().lower().startswith("en")),
        infos[0] if infos else None,
    )
    severity = (en_info.findtext("cap:severity", "", CAP_NS) or "").strip() if en_info is not None else ""
    urgency = (en_info.findtext("cap:urgency", "", CAP_NS) or "").strip() if en_info is not None else ""
    expires = (en_info.findtext("cap:expires", "", CAP_NS) or "").strip() if en_info is not None else ""
    return CapQueueMetadata(
        alert_id=(root.findtext("cap:identifier", "", CAP_NS) or "").strip(),
        msg_type=(root.findtext("cap:msgType", "", CAP_NS) or "Alert").strip() or "Alert",
        urgency=urgency or "Unknown",
        severity=severity or "Unknown",
        expires_at=expires,
        referenced_ids=_parse_references(root.findtext("cap:references", "", CAP_NS) or ""),
    )


def format_expiry_countdown(expires_at: str, now: Optional[datetime] = None) -> str:
    """Format time remaining until (or elapsed since) `expires_at`."""
    exp_dt = parse_timestamp(expires_at)
    if exp_dt is None:
        return "Unknown expiry"
    ref = now or _utc_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    delta_seconds = int((exp_dt - ref).total_seconds())
    abs_sec = abs(delta_seconds)
    days, rem = divmod(abs_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    span = " ".join(parts)
    return f"Expires in {span}" if delta_seconds > 0 else f"Expired {span} ago"


class QueueDB:
    """SQLite persistence layer for disaster-alert messages and status transitions."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'flagged', 'expired', 'superseded')),
                    flag_source TEXT CHECK(flag_source IS NULL OR flag_source IN ('checker', 'reviewer', 'source_conflict')),
                    flag_reason TEXT,
                    severity TEXT NOT NULL,
                    urgency TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    reviewer TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    msg_type TEXT NOT NULL DEFAULT 'Alert',
                    area TEXT NOT NULL DEFAULT '',
                    hazard TEXT NOT NULL DEFAULT '',
                    source_tag TEXT NOT NULL DEFAULT 'live',
                    fact_sheet TEXT NOT NULL DEFAULT '',
                    draft_source TEXT NOT NULL DEFAULT 'template draft (not simplified)',
                    source_headline TEXT NOT NULL DEFAULT '',
                    source_instruction TEXT NOT NULL DEFAULT '',
                    source_sender TEXT NOT NULL DEFAULT '',
                    UNIQUE(alert_id, language, version)
                );

                CREATE TABLE IF NOT EXISTS status_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    who TEXT NOT NULL,
                    reason TEXT,
                    time TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS seen_alerts (
                    identifier TEXT PRIMARY KEY,
                    first_seen TEXT NOT NULL,
                    status TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS poller_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            for col_name, col_def in (
                ("area", "TEXT NOT NULL DEFAULT ''"),
                ("hazard", "TEXT NOT NULL DEFAULT ''"),
                ("source_tag", "TEXT NOT NULL DEFAULT 'live'"),
                ("fact_sheet", "TEXT NOT NULL DEFAULT ''"),
                ("draft_source", "TEXT NOT NULL DEFAULT 'template draft (not simplified)'"),
                ("source_headline", "TEXT NOT NULL DEFAULT ''"),
                ("source_instruction", "TEXT NOT NULL DEFAULT ''"),
                ("source_sender", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col_name} {col_def}")

    def _log_transition(
        self,
        conn: sqlite3.Connection,
        message_id: int,
        from_status: Optional[str],
        to_status: str,
        who: str,
        reason: str,
        timestamp: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO status_log (message_id, from_status, to_status, who, reason, time)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (message_id, from_status, to_status, who, reason, timestamp),
        )

    def _next_version(self, conn: sqlite3.Connection, alert_id: str, language: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS max_v FROM messages WHERE alert_id = ? AND language = ?",
            (alert_id, language),
        ).fetchone()
        return int(row["max_v"]) + 1

    def _supersede_for_same_alert(
        self,
        conn: sqlite3.Connection,
        alert_id: str,
        language: str,
        new_version: int,
        new_msg_type: str,
        who: str,
        timestamp: str,
    ) -> int:
        if new_msg_type.strip().lower() not in ("update", "cancel"):
            return 0
        rows = conn.execute(
            """
            SELECT id, status FROM messages
            WHERE alert_id = ? AND language = ? AND version < ?
              AND status IN ('pending', 'approved', 'flagged')
            """,
            (alert_id, language, new_version),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE messages SET status = 'superseded', updated_at = ? WHERE id = ?",
                (timestamp, row["id"]),
            )
            self._log_transition(
                conn,
                int(row["id"]),
                row["status"],
                "superseded",
                who,
                f"Superseded by {new_msg_type} v{new_version}",
                timestamp,
            )
        return len(rows)

    def supersede_referenced_alerts(
        self,
        older_alert_ids: Sequence[str],
        newer_alert_id: str,
        new_msg_type: str,
        who: str = "pipeline",
        now: Optional[datetime] = None,
    ) -> int:
        """Mark active messages for referenced older alert IDs as superseded on Update/Cancel."""
        if not older_alert_ids or new_msg_type.strip().lower() not in ("update", "cancel"):
            return 0
        timestamp = _to_iso(now or _utc_now())
        placeholders = ",".join("?" for _ in older_alert_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, status FROM messages
                WHERE alert_id IN ({placeholders})
                  AND alert_id != ?
                  AND status IN ('pending', 'approved', 'flagged')
                """,
                (*older_alert_ids, newer_alert_id),
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE messages SET status = 'superseded', updated_at = ? WHERE id = ?",
                    (timestamp, row["id"]),
                )
                self._log_transition(
                    conn,
                    int(row["id"]),
                    row["status"],
                    "superseded",
                    who,
                    f"Superseded by {new_msg_type} {newer_alert_id}",
                    timestamp,
                )
            return len(rows)

    def supersede_matching_alerts(
        self,
        *,
        area: str,
        hazard: str,
        newer_alert_id: str,
        referenced_ids: Sequence[str] = (),
        new_msg_type: str = "Alert",
        who: str = "poller",
        now: Optional[datetime] = None,
    ) -> int:
        """Mark older pending/approved messages superseded on reference match or matching (area, hazard)."""
        timestamp = _to_iso(now or _utc_now())
        norm_area = (area or "").strip().lower()
        norm_hazard = (hazard or "").strip().lower()
        ref_set = {r.strip() for r in referenced_ids if r and r.strip()}
        superseded = 0

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, alert_id, status, area, hazard FROM messages
                WHERE alert_id != ? AND status IN ('pending', 'approved')
                """,
                (newer_alert_id,),
            ).fetchall()
            for row in rows:
                old_id = str(row["alert_id"])
                row_area = str(row["area"] or "").strip().lower()
                row_hazard = str(row["hazard"] or "").strip().lower()
                reason = ""
                if old_id in ref_set:
                    reason = f"Superseded by {new_msg_type} {newer_alert_id} (reference)"
                elif norm_area and norm_hazard and row_area == norm_area and row_hazard == norm_hazard:
                    reason = f"Superseded by {new_msg_type} {newer_alert_id} (same area and hazard)"
                if not reason:
                    continue
                conn.execute(
                    "UPDATE messages SET status = 'superseded', updated_at = ? WHERE id = ?",
                    (timestamp, row["id"]),
                )
                self._log_transition(
                    conn,
                    int(row["id"]),
                    row["status"],
                    "superseded",
                    who,
                    reason,
                    timestamp,
                )
                superseded += 1
        return superseded

    def is_alert_seen(self, identifier: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_alerts WHERE identifier = ?",
                (identifier.strip(),),
            ).fetchone()
            return row is not None

    def mark_alert_seen(
        self,
        identifier: str,
        status: str,
        now: Optional[datetime] = None,
    ) -> None:
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO seen_alerts (identifier, first_seen, status)
                VALUES (?, ?, ?)
                ON CONFLICT(identifier) DO UPDATE SET status = excluded.status
                """,
                (identifier.strip(), timestamp, status),
            )

    def get_seen_alerts_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM seen_alerts").fetchone()
            return int(row["c"]) if row else 0

    def get_poller_state(self) -> Dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM poller_state").fetchall()
            return {str(row["key"]): str(row["value"]) for row in rows}

    def update_poller_state(self, **kwargs: object) -> None:
        with self._connect() as conn:
            for key, value in kwargs.items():
                conn.execute(
                    """
                    INSERT INTO poller_state (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(key), str(value)),
                )

    def get_daily_tokens_used(self, now: Optional[datetime] = None) -> int:
        today = (now or _utc_now()).date().isoformat()
        state = self.get_poller_state()
        if state.get("daily_tokens_date") != today:
            return 0
        try:
            return int(state.get("daily_tokens_used", "0"))
        except ValueError:
            return 0

    def add_daily_tokens(self, tokens: int, now: Optional[datetime] = None) -> int:
        today = (now or _utc_now()).date().isoformat()
        current = self.get_daily_tokens_used(now=now)
        total = current + max(0, int(tokens))
        self.update_poller_state(daily_tokens_date=today, daily_tokens_used=total)
        return total

    def insert_draft(
        self,
        alert_id: str,
        language: str,
        text: str,
        severity: str,
        urgency: str,
        expires_at: str,
        check_passed: bool = True,
        check_reason: str = "",
        source_conflict_reason: str = "",
        msg_type: str = "Alert",
        version: Optional[int] = None,
        who: str = "pipeline",
        now: Optional[datetime] = None,
        area: str = "",
        hazard: str = "",
        source_tag: str = "live",
        fact_sheet: str = "",
        draft_source: str = "template draft (not simplified)",
        source_headline: str = "",
        source_instruction: str = "",
        source_sender: str = "",
    ) -> int:
        """Insert a new draft as pending (or flagged if checks failed or source conflict exists)."""
        timestamp = _to_iso(now or _utc_now())
        if source_conflict_reason:
            status = "flagged"
            flag_source: Optional[str] = "source_conflict"
            flag_reason: Optional[str] = source_conflict_reason
        elif not check_passed:
            status = "flagged"
            flag_source = "checker"
            flag_reason = check_reason or "Fact check failed"
        else:
            status = "pending"
            flag_source = None
            flag_reason = None

        with self._connect() as conn:
            ver = version if version is not None else self._next_version(conn, alert_id, language)
            cursor = conn.execute(
                """
                INSERT INTO messages (
                    alert_id, language, version, text, status,
                    flag_source, flag_reason, severity, urgency,
                    expires_at, reviewer, created_at, updated_at, msg_type,
                    area, hazard, source_tag, fact_sheet, draft_source,
                    source_headline, source_instruction, source_sender
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert_id,
                    language,
                    ver,
                    text,
                    status,
                    flag_source,
                    flag_reason,
                    severity,
                    urgency,
                    expires_at,
                    timestamp,
                    timestamp,
                    msg_type,
                    area,
                    hazard,
                    source_tag,
                    fact_sheet,
                    draft_source,
                    source_headline,
                    source_instruction,
                    source_sender,
                ),
            )
            message_id = int(cursor.lastrowid)
            self._log_transition(
                conn,
                message_id,
                None,
                status,
                who,
                flag_reason or f"Initial {msg_type} draft v{ver}",
                timestamp,
            )
            self._supersede_for_same_alert(conn, alert_id, language, ver, msg_type, who, timestamp)
            return message_id

    def seed_from_alerts(
        self,
        alerts: Sequence[Alert],
        alerts_dir: Path,
        now: Optional[datetime] = None,
    ) -> Tuple[int, Dict[str, CapQueueMetadata]]:
        """Seed missing initial drafts (version 1) for each alert x language and return CAP metadata map."""
        metadata_map: Dict[str, CapQueueMetadata] = {}
        inserted = 0
        with self._connect() as conn:
            existing = {
                (row["alert_id"], row["language"])
                for row in conn.execute("SELECT DISTINCT alert_id, language FROM messages").fetchall()
            }

        for alert in alerts:
            meta = read_cap_queue_metadata(alerts_dir / alert.source_file)
            metadata_map[alert.identifier] = meta
            _places, drafts = rewrite_alert(alert)
            for lang_idx, language in enumerate(LANGUAGES):
                if (alert.identifier, language) in existing:
                    continue
                draft_text = drafts[lang_idx]
                ok = validate_draft(draft_text, draft_text, lang_idx)
                self.insert_draft(
                    alert_id=alert.identifier,
                    language=language,
                    text=draft_text,
                    severity=meta.severity or alert.severity,
                    urgency=meta.urgency,
                    expires_at=meta.expires_at,
                    check_passed=ok,
                    check_reason="" if ok else "Check language and original numbers.",
                    msg_type=meta.msg_type,
                    version=1,
                    who="pipeline",
                    now=now,
                    area=" · ".join(filter(None, [alert.area_description, alert.places])),
                    hazard=alert.disaster_type,
                    source_tag="historical",
                    source_headline=alert.warning_message,
                    source_instruction=alert.instruction,
                    source_sender=alert.alert_source,
                )
                inserted += 1
            if meta.referenced_ids and meta.msg_type.lower() in ("update", "cancel"):
                self.supersede_referenced_alerts(
                    meta.referenced_ids,
                    alert.identifier,
                    meta.msg_type,
                    who="pipeline",
                    now=now,
                )
        return inserted, metadata_map

    def approve_message(
        self,
        message_id: int,
        reviewer: str,
        note: str = "",
        now: Optional[datetime] = None,
    ) -> None:
        reviewer_clean = reviewer.strip()
        if not reviewer_clean:
            raise ValueError("Reviewer name is required to approve a message.")
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            row = conn.execute("SELECT status, flag_source FROM messages WHERE id = ?", (message_id,)).fetchone()
            if row is None:
                raise ValueError(f"Message {message_id} not found.")
            if row["flag_source"] == "source_conflict":
                raise ValueError("Cannot approve while a source-conflict flag is unresolved.")
            if row["status"] != "pending":
                raise ValueError(f"Only pending messages can be approved (current: {row['status']}).")
            conn.execute(
                """
                UPDATE messages
                SET status = 'approved', reviewer = ?, flag_source = NULL, flag_reason = NULL, updated_at = ?
                WHERE id = ?
                """,
                (reviewer_clean, timestamp, message_id),
            )
            self._log_transition(
                conn,
                message_id,
                row["status"],
                "approved",
                reviewer_clean,
                note.strip() or "Approved",
                timestamp,
            )

    def reject_message(
        self,
        message_id: int,
        reviewer: str,
        reason_category: str,
        note: str = "",
        now: Optional[datetime] = None,
    ) -> None:
        reviewer_clean = reviewer.strip()
        if not reviewer_clean:
            raise ValueError("Reviewer name is required to reject a message.")
        if reason_category not in REJECTION_REASONS:
            raise ValueError(f"Invalid rejection reason: {reason_category}")
        note_clean = note.strip()
        flag_reason = f"{reason_category}: {note_clean}" if note_clean else reason_category
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM messages WHERE id = ?", (message_id,)).fetchone()
            if row is None:
                raise ValueError(f"Message {message_id} not found.")
            if row["status"] not in ("pending", "approved"):
                raise ValueError(f"Cannot reject message in status '{row['status']}'.")
            conn.execute(
                """
                UPDATE messages
                SET status = 'flagged', flag_source = 'reviewer', flag_reason = ?, reviewer = ?, updated_at = ?
                WHERE id = ?
                """,
                (flag_reason, reviewer_clean, timestamp, message_id),
            )
            self._log_transition(
                conn,
                message_id,
                row["status"],
                "flagged",
                reviewer_clean,
                flag_reason,
                timestamp,
            )

    def edit_message(
        self,
        message_id: int,
        new_text: str,
        editor: str,
        check_passed: bool,
        check_reason: str = "",
        now: Optional[datetime] = None,
    ) -> str:
        """Edit message text. Editing an approved message returns it to pending and re-runs fact checks."""
        editor_clean = editor.strip() or "reviewer"
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status, flag_source, flag_reason FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Message {message_id} not found.")
            old_status = row["status"]
            if old_status in ("expired", "superseded"):
                raise ValueError(f"Cannot edit message in status '{old_status}'.")

            if row["flag_source"] == "source_conflict":
                new_status = "pending" if old_status == "approved" else old_status
                new_flag_source: Optional[str] = "source_conflict"
                new_flag_reason: Optional[str] = row["flag_reason"]
                log_reason = "Edited draft (source conflict still unresolved)"
            elif not check_passed:
                new_status = "flagged"
                new_flag_source = "checker"
                new_flag_reason = check_reason or "Check language and original numbers."
                log_reason = f"Edited draft; fact check failed: {new_flag_reason}"
            else:
                new_status = "pending"
                new_flag_source = None
                new_flag_reason = None
                log_reason = (
                    "Approved message edited; returned to pending for re-review"
                    if old_status == "approved"
                    else "Edited draft; fact check passed"
                )

            conn.execute(
                """
                UPDATE messages
                SET text = ?, status = ?, flag_source = ?, flag_reason = ?, reviewer = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_text, new_status, new_flag_source, new_flag_reason, editor_clean, timestamp, message_id),
            )
            self._log_transition(conn, message_id, old_status, new_status, editor_clean, log_reason, timestamp)
            return new_status

    def regenerate_with_feedback(
        self,
        message_id: int,
        new_text: str,
        who: str,
        check_passed: bool,
        check_reason: str = "",
        feedback: str = "",
        now: Optional[datetime] = None,
    ) -> str:
        """Apply regenerated text for a flagged message, re-run checks, and return to pending if checks pass."""
        who_clean = who.strip() or "pipeline"
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT alert_id, language, status, flag_reason FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Message {message_id} not found.")
            if row["status"] != "flagged":
                raise ValueError(f"Only flagged messages can be regenerated here (current: {row['status']}).")

            next_ver = self._next_version(conn, row["alert_id"], row["language"])
            used_feedback = feedback.strip() or (row["flag_reason"] or "")
            if check_passed:
                new_status = "pending"
                new_flag_source: Optional[str] = None
                new_flag_reason: Optional[str] = None
                log_reason = f"Regenerated v{next_ver} with feedback: {used_feedback}".strip()
            else:
                new_status = "flagged"
                new_flag_source = "checker"
                new_flag_reason = check_reason or "Check language and original numbers."
                log_reason = (
                    f"Regenerated v{next_ver} with feedback ({used_feedback}), "
                    f"but fact check failed: {new_flag_reason}"
                )

            conn.execute(
                """
                UPDATE messages
                SET version = ?, text = ?, status = ?, flag_source = ?, flag_reason = ?, draft_source = 'model draft', updated_at = ?
                WHERE id = ?
                """,
                (next_ver, new_text, new_status, new_flag_source, new_flag_reason, timestamp, message_id),
            )
            self._log_transition(conn, message_id, "flagged", new_status, who_clean, log_reason, timestamp)
            return new_status

    def regenerate_new_version(
        self,
        message_id: int,
        new_text: str,
        who: str,
        check_passed: bool,
        check_reason: str = "",
        feedback: str = "",
        tokens_used: int = 0,
        draft_source: str = "model draft",
        now: Optional[datetime] = None,
    ) -> int:
        """Create a new version row (v2, v3...) for the selected language, keeping older versions for history."""
        who_clean = who.strip() or "reviewer"
        timestamp = _to_iso(now or _utc_now())
        with self._connect() as conn:
            old = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            if old is None:
                raise ValueError(f"Message {message_id} not found.")
            if old["status"] in ("expired", "superseded"):
                raise ValueError(f"Cannot regenerate message in status '{old['status']}'.")

            next_ver = self._next_version(conn, str(old["alert_id"]), str(old["language"]))
            new_status = "pending" if check_passed else "flagged"
            flag_source: Optional[str] = None if check_passed else "checker"
            flag_reason: Optional[str] = None if check_passed else (check_reason or "Fact check failed.")

            # Mark previous active version superseded without deleting it.
            conn.execute(
                "UPDATE messages SET status = 'superseded', updated_at = ? WHERE id = ?",
                (timestamp, message_id),
            )
            self._log_transition(
                conn,
                message_id,
                str(old["status"]),
                "superseded",
                who_clean,
                f"Replaced by regenerated v{next_ver}",
                timestamp,
            )

            cursor = conn.execute(
                """
                INSERT INTO messages (
                    alert_id, language, version, text, status,
                    flag_source, flag_reason, severity, urgency,
                    expires_at, reviewer, created_at, updated_at, msg_type,
                    area, hazard, source_tag, fact_sheet, draft_source,
                    source_headline, source_instruction, source_sender
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    old["alert_id"],
                    old["language"],
                    next_ver,
                    new_text,
                    new_status,
                    flag_source,
                    flag_reason,
                    old["severity"],
                    old["urgency"],
                    old["expires_at"],
                    timestamp,
                    timestamp,
                    old["msg_type"],
                    old["area"],
                    old["hazard"],
                    old["source_tag"],
                    old["fact_sheet"],
                    draft_source,
                    old["source_headline"],
                    old["source_instruction"],
                    old["source_sender"],
                ),
            )
            new_id = int(cursor.lastrowid)
            fb_clean = feedback.strip() or "none"
            regen_reason = (
                f"Regenerated {old['language']} v{next_ver} | feedback={fb_clean} | tokens={tokens_used}"
                + (f" | check_failed={flag_reason}" if not check_passed else "")
            )
            self._log_transition(conn, new_id, str(old["status"]), new_status, who_clean, regen_reason, timestamp)
            return new_id

    def get_message_versions(self, alert_id: str, language: str) -> List[Dict[str, object]]:
        """Return all versions for `(alert_id, language)` ordered newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE alert_id = ? AND language = ? ORDER BY version DESC",
                (alert_id, language),
            ).fetchall()
            return [dict(row) for row in rows]

    def expire_overdue_messages(self, now: Optional[datetime] = None) -> int:
        """Move all active messages whose `expires_at` has passed to `expired`."""
        ref = now or _utc_now()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        timestamp = _to_iso(ref)
        expired_count = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, status, expires_at FROM messages
                WHERE status IN ('pending', 'approved', 'flagged')
                  AND source_tag != 'historical'
                """
            ).fetchall()
            for row in rows:
                exp_dt = parse_timestamp(row["expires_at"])
                if exp_dt is not None and exp_dt <= ref:
                    conn.execute(
                        "UPDATE messages SET status = 'expired', updated_at = ? WHERE id = ?",
                        (timestamp, row["id"]),
                    )
                    self._log_transition(
                        conn,
                        int(row["id"]),
                        row["status"],
                        "expired",
                        "system",
                        f"Expired at {row['expires_at']}",
                        timestamp,
                    )
                    expired_count += 1
        return expired_count

    def get_message(self, message_id: int) -> Optional[Dict[str, object]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            return dict(row) if row is not None else None

    def get_messages(self, statuses: Optional[Sequence[str]] = None) -> List[Dict[str, object]]:
        with self._connect() as conn:
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                rows = conn.execute(
                    f"SELECT * FROM messages WHERE status IN ({placeholders}) ORDER BY updated_at DESC, id DESC",
                    tuple(statuses),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM messages ORDER BY id ASC").fetchall()
            return [dict(row) for row in rows]

    def get_pending_messages(self) -> List[Dict[str, object]]:
        """Return pending messages sorted by Cancel first, then severity, urgency, and age."""
        rows = self.get_messages(("pending",))
        return sorted(
            rows,
            key=lambda r: (
                0 if str(r.get("msg_type", "")).strip().lower() == "cancel" else 1,
                SEVERITY_RANK.get(str(r.get("severity", "")).strip().lower(), 5),
                URGENCY_RANK.get(str(r.get("urgency", "")).strip().lower(), 5),
                str(r.get("created_at", "")),
                int(r["id"]),
            ),
        )

    def get_counts(self) -> Dict[str, int]:
        counts = {s: 0 for s in VALID_STATUSES}
        with self._connect() as conn:
            for row in conn.execute("SELECT status, COUNT(*) AS c FROM messages GROUP BY status").fetchall():
                counts[row["status"]] = int(row["c"])
        return counts

    def get_approval_times(self) -> Dict[int, str]:
        """Return `{message_id: latest_approved_timestamp}` derived from `status_log`."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT message_id, MAX(time) AS approved_at
                FROM status_log
                WHERE to_status = 'approved'
                GROUP BY message_id
                """
            ).fetchall()
            return {int(row["message_id"]): str(row["approved_at"]) for row in rows}

    def get_status_log(self, message_id: Optional[int] = None) -> List[Dict[str, object]]:
        with self._connect() as conn:
            if message_id is not None:
                rows = conn.execute(
                    "SELECT * FROM status_log WHERE message_id = ? ORDER BY id ASC",
                    (message_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM status_log ORDER BY id ASC").fetchall()
            return [dict(row) for row in rows]
