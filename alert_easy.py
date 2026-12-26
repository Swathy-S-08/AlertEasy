"""alert_easy • Run with: python -m streamlit run alert_easy.py"""

from __future__ import annotations

import html
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

import streamlit as st

from src.alerts import (
    LANGUAGES,
    Alert,
    alert_to_dict,
    load_alerts,
    rewrite_alert,
    validate_draft,
)
from src.config import load_config
from src.queue_db import (
    DEFAULT_DB_PATH,
    REJECTION_REASONS,
    QueueDB,
    format_expiry_countdown,
    parse_timestamp,
)

st.set_page_config(page_title="alert_easy", layout="wide")
CONFIG = load_config()
FEED_URL = CONFIG["rss_url"]
ALERTS_DIR = Path(__file__).resolve().parent / "data" / "alerts"

SEVERITY_COLORS: Dict[str, str] = {
    "extreme": "#b91c1c",
    "severe": "#ea580c",
    "moderate": "#d97706",
    "minor": "#2563eb",
}


@st.cache_data
def get_alerts() -> List[Alert]:
    return load_alerts(ALERTS_DIR)


@st.cache_resource
def get_db() -> QueueDB:
    return QueueDB(DEFAULT_DB_PATH)


@st.cache_resource
def build_index():
    from src.vector_store import AlertVectorStore

    folder = Path(__file__).resolve().parent / ".alert_easy"
    store = AlertVectorStore(persist_directory=str(folder / "chroma"))
    store.load_alerts_dir(ALERTS_DIR)
    return store


def regenerate_draft(alert: Alert, language: str, reference_draft: str, feedback: str) -> str:
    from src.agentic_rag import rewrite_alert_agentic
    from src.llm import ask_groq

    store = build_index()
    result = rewrite_alert_agentic(
        alert=alert,
        language=language,
        search_with_ids_fn=store.search_with_ids,
        ask_llm_fn=ask_groq,
        reference_draft=reference_draft,
        reviewer_feedback=feedback,
    )
    return result.answer.strip()


def _draft_source_badge(draft_source: object) -> str:
    label = str(draft_source or "template draft (not simplified)")
    color = "#0f766e" if label == "model draft" else "#6b7280"
    return (
        f"<span style='background:{color};color:#fff;padding:1px 7px;"
        f"border-radius:8px;font-size:0.75em;font-weight:600;'>{html.escape(label)}</span>"
    )


def _format_age(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, s = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {mins}m"
    if mins:
        return f"{mins}m {s}s"
    return f"{s}s"


def _compute_poller_badge(poller_state: Dict[str, str], poll_interval_seconds: int) -> tuple[str, str]:
    """Return `(badge_label, hex_color)` enforcing LIVE only when last poll < 2x interval."""
    raw_status = poller_state.get("status", "idle").lower()
    if raw_status == "paused":
        return "PAUSED", "#b91c1c"
    last_poll_raw = poller_state.get("last_poll_at", "").strip()
    last_dt = parse_timestamp(last_poll_raw)
    if last_dt is None:
        return "NOT POLLING (never polled)", "#b91c1c"
    age_sec = (datetime.now(timezone.utc) - last_dt).total_seconds()
    if raw_status == "live" and age_sec <= (2 * poll_interval_seconds):
        return "LIVE", "#15803d"
    return f"NOT POLLING (last poll {_format_age(age_sec)} ago)", "#b91c1c"


def _severity_badge(severity: str) -> str:
    color = SEVERITY_COLORS.get(severity.strip().lower(), "#4b5563")
    label = html.escape(severity or "Unknown")
    return (
        f"<span style='background:{color};color:#fff;padding:2px 8px;"
        f"border-radius:10px;font-size:0.8em;font-weight:600;'>{label}</span>"
    )


def _render_status_log(db: QueueDB, message_id: int) -> None:
    entries = db.get_status_log(message_id)
    if not entries:
        return
    with st.expander(f"Status history ({len(entries)})", expanded=False):
        for entry in entries:
            frm = entry["from_status"] or "—"
            reason = f" · {entry['reason']}" if entry["reason"] else ""
            st.caption(f"{entry['time']}  |  {frm} → {entry['to_status']}  |  {entry['who']}{reason}")


def _reference_for(alert: Alert, language: str) -> tuple[int, str]:
    lang_idx = LANGUAGES.index(language) if language in LANGUAGES else 0
    return lang_idx, rewrite_alert(alert)[1][lang_idx]


def _location_text(alert: Alert | None, msg: Dict[str, object]) -> str:
    if alert is None:
        return str(msg["alert_id"])
    return " · ".join(filter(None, [alert.area_description, alert.places])) or str(msg["alert_id"])


# Load alert definitions, initialize SQLite queue, and reconcile expiry on every page load.
alerts = get_alerts()
alert_map: Dict[str, Alert] = {a.identifier: a for a in alerts}
db = get_db()
if not db.get_messages() and db.get_seen_alerts_count() == 0:
    db.seed_from_alerts(alerts, ALERTS_DIR)
expired_now = db.expire_overdue_messages()
poller_state = db.get_poller_state()
tokens_used = db.get_daily_tokens_used()
token_budget = int(poller_state.get("daily_token_budget", CONFIG["daily_token_budget"]))

view_mode = st.sidebar.radio("Queue view", ["Live", "Archive"], horizontal=True, index=0, key="queue_view_mode")
now_utc = datetime.now(timezone.utc)


def _in_view(msg: Dict[str, object]) -> bool:
    is_hist = msg.get("source_tag") == "historical"
    return is_hist if view_mode == "Archive" else not is_hist


def _not_expired(msg: Dict[str, object]) -> bool:
    exp_dt = parse_timestamp(str(msg.get("expires_at", "")))
    return exp_dt is None or exp_dt > now_utc


all_pending = [m for m in db.get_pending_messages() if _in_view(m)]
if view_mode == "Live":
    pending_msgs = [m for m in all_pending if _not_expired(m)]
else:
    pending_msgs = all_pending
approved_msgs = [m for m in db.get_messages(("approved",)) if _in_view(m)]
flagged_msgs = [m for m in db.get_messages(("flagged",)) if _in_view(m)]
archived_msgs = [m for m in db.get_messages(("expired", "superseded")) if _in_view(m)]
approval_times = db.get_approval_times()

counts = {
    "pending": len(pending_msgs),
    "approved": len(approved_msgs),
    "flagged": len(flagged_msgs),
    "expired_superseded": len(archived_msgs),
}

with st.sidebar:
    st.title("alert_easy")
    st.caption("NDMA Sachet • Live & Archived CAP XML alerts")
    refresh_seconds = st.number_input(
        "Auto-refresh (seconds)",
        min_value=10,
        max_value=600,
        value=int(CONFIG["app_refresh_seconds"]),
        step=10,
        key="auto_refresh_sec",
    )
    auto_refresh = st.checkbox("Enable auto-refresh", value=True, key="auto_refresh_on")
    st.metric("Pending", counts["pending"])
    st.metric("Approved", counts["approved"])
    st.metric("Flagged", counts["flagged"])
    st.metric("Expired / Superseded", counts["expired_superseded"])
    st.link_button("Open Sachet", "https://sachet.ndma.gov.in/")
    st.download_button(
        "Export queue (SQLite)",
        json.dumps(
            {
                "feed": FEED_URL,
                "sources": [alert_to_dict(x) for x in alerts],
                "poller_state": poller_state,
                "messages": db.get_messages(),
                "status_log": db.get_status_log(),
            },
            ensure_ascii=False,
            indent=2,
        ).encode(),
        "alert_easy_queue.json",
    )
    st.caption(f"Persisted in SQLite: {DEFAULT_DB_PATH.name}")

# Periodic full-app auto-refresh using Streamlit's native fragment timer.
if auto_refresh:
    import time as _time

    _last_tick_key = "_ae_last_auto_refresh"

    @st.fragment(run_every=int(refresh_seconds))
    def _auto_refresh_tick():
        now_ts = _time.monotonic()
        prev = st.session_state.get(_last_tick_key)
        st.session_state[_last_tick_key] = now_ts
        if prev is not None and (now_ts - prev) >= max(5, int(refresh_seconds) - 1):
            st.rerun(scope="app")

    _auto_refresh_tick()

p_status = poller_state.get("status", "idle").lower()
status_label, s_col = _compute_poller_badge(poller_state, int(CONFIG["poll_interval_seconds"]))
last_poll = poller_state.get("last_poll_at", "Never")
last_new = poller_state.get("last_new_count", "0")
last_skipped = poller_state.get("last_skipped_count", "0")
pause_reason = poller_state.get("pause_reason", "")

st.caption(f"{view_mode.upper()} QUEUE   /   SIMULATED DELIVERY")
st.title("alert_easy · Message Queue")
st.markdown(
    f"<span style='background:{s_col};color:#fff;padding:3px 10px;border-radius:10px;"
    f"font-size:0.85em;font-weight:700;'>{html.escape(status_label)}</span> &nbsp; "
    f"Last poll: <b>{html.escape(last_poll)}</b> &nbsp;•&nbsp; "
    f"New: <b>{html.escape(last_new)}</b> &nbsp;•&nbsp; "
    f"Skipped: <b>{html.escape(last_skipped)}</b> &nbsp;•&nbsp; "
    f"Daily tokens: <b>{tokens_used} / {token_budget}</b>",
    unsafe_allow_html=True,
)
if p_status == "paused" and pause_reason:
    st.warning(f"Poller paused: {pause_reason}")
if expired_now:
    st.info(f"Moved {expired_now} overdue message(s) to Expired on page load.")

tab_pending, tab_approved, tab_flagged, tab_archived = st.tabs(
    [
        f"Pending ({counts['pending']})",
        f"Approved ({counts['approved']})",
        f"Flagged ({counts['flagged']})",
        f"Expired/Superseded ({counts['expired_superseded']})",
    ]
)

with tab_pending:
    st.subheader(f"Pending ({len(pending_msgs)})")
    st.caption("Sorted by Cancel first, then severity, urgency, and age.")
    if not pending_msgs:
        st.info("No pending messages right now. (Archived alerts whose expires_at has passed move to Expired/Superseded.)")

    for msg in pending_msgs:
        mid = int(msg["id"])
        alert = alert_map.get(str(msg["alert_id"]))
        is_cancel = str(msg.get("msg_type", "")).strip().lower() == "cancel"
        has_conflict = msg.get("flag_source") == "source_conflict"
        location = _location_text(alert, msg)

        with st.container(border=True):
            head_left, head_right = st.columns([3, 1])
            with head_left:
                prefix = "CANCEL · " if is_cancel else ""
                hist_badge = (
                    " · <span style='background:#1d4ed8;color:#fff;padding:1px 6px;"
                    "border-radius:8px;font-size:0.75em;'>historical</span>"
                    if msg.get("source_tag") == "historical"
                    else ""
                )
                event_label = alert.disaster_type if alert else msg.get("hazard") or msg["alert_id"]
                st.markdown(
                    f"**{prefix}{html.escape(str(event_label))}** · {_severity_badge(str(msg['severity']))} · "
                    f"`{msg['urgency']}` · `{msg['language']}` · `v{msg['version']}` · "
                    f"{_draft_source_badge(msg.get('draft_source'))}{hist_badge}",
                    unsafe_allow_html=True,
                )
                st.caption(f"{msg['alert_id']}  •  {location}")
            with head_right:
                st.caption(format_expiry_countdown(str(msg["expires_at"])))
                st.caption(f"Created: {msg['created_at']}")

            if has_conflict:
                st.warning(
                    f"Source conflict unresolved: {msg.get('flag_reason') or 'Conflict detected'}. "
                    "Approve is disabled until resolved."
                )
            if msg.get("fact_sheet"):
                with st.expander("Fact sheet", expanded=False):
                    st.text(str(msg["fact_sheet"]))

            left, right = st.columns([1, 1.3], gap="large")
            with left:
                if alert is not None:
                    st.caption(f"{alert.alert_source} • Official warning")
                    st.write(alert.warning_message)
                    notes = " ".join(filter(None, [alert.description, alert.instruction]))
                    if notes:
                        st.info(notes)
                st.caption(f"Expires at: {msg['expires_at']}")
            with right:
                st.write(msg["text"])
                a_col, e_col, r_col = st.columns(3)

                with a_col.popover("Approve", disabled=has_conflict, use_container_width=True):
                    with st.form(f"approve_form_{mid}", clear_on_submit=True):
                        reviewer = st.text_input("Reviewer name", key=f"app_who_{mid}")
                        note = st.text_input("Optional note", key=f"app_note_{mid}")
                        if st.form_submit_button("Confirm approve", type="primary", disabled=has_conflict):
                            if not reviewer.strip():
                                st.error("Enter reviewer name.")
                            else:
                                db.approve_message(mid, reviewer, note)
                                st.rerun()

                with e_col.popover("Edit", use_container_width=True):
                    with st.form(f"edit_form_{mid}"):
                        editor = st.text_input("Editor name", key=f"edit_who_{mid}")
                        new_text = st.text_area("Draft text", value=str(msg["text"]), key=f"edit_txt_{mid}", height=120)
                        if st.form_submit_button("Save edit"):
                            if not editor.strip():
                                st.error("Enter editor name.")
                            else:
                                if alert is not None:
                                    lang_idx, ref_draft = _reference_for(alert, str(msg["language"]))
                                    ok = validate_draft(new_text, ref_draft, lang_idx)
                                else:
                                    ok = bool(new_text.strip())
                                reason = "" if ok else "Check language and original numbers."
                                db.edit_message(mid, new_text, editor, ok, reason)
                                st.rerun()

                with r_col.popover("Reject", use_container_width=True):
                    with st.form(f"reject_form_{mid}", clear_on_submit=True):
                        reviewer = st.text_input("Reviewer name", key=f"rej_who_{mid}")
                        reason = st.selectbox("Reason", REJECTION_REASONS, key=f"rej_reason_{mid}")
                        note = st.text_input("Optional note", key=f"rej_note_{mid}")
                        if st.form_submit_button("Confirm reject"):
                            if not reviewer.strip():
                                st.error("Enter reviewer name.")
                            else:
                                db.reject_message(mid, reviewer, reason, note)
                                st.rerun()

                _render_status_log(db, mid)

with tab_approved:
    st.warning("Simulated - not an official alert system")
    st.subheader(f"Approved ({len(approved_msgs)})")

    if approved_msgs:
        f1, f2, f3 = st.columns(3)
        lang_filter = f1.multiselect("Language", LANGUAGES, default=LANGUAGES, key="app_lang_filter")
        sev_options = sorted({str(m["severity"]) for m in approved_msgs})
        sev_filter = f2.multiselect("Severity", sev_options, default=sev_options, key="app_sev_filter")
        districts = sorted(
            {
                alert_map[str(m["alert_id"])].area_description
                if str(m["alert_id"]) in alert_map
                else str(m["alert_id"])
                for m in approved_msgs
            }
        )
        dist_filter = f3.multiselect("District / area", districts, default=districts, key="app_dist_filter")

        grouped: Dict[str, Dict[str, Dict[str, object]]] = defaultdict(dict)
        for m in approved_msgs:
            aid = str(m["alert_id"])
            area = alert_map[aid].area_description if aid in alert_map else aid
            if (
                str(m["language"]) in lang_filter
                and str(m["severity"]) in sev_filter
                and area in dist_filter
            ):
                grouped[aid][str(m["language"])] = m

        if not grouped:
            st.info("No approved messages match the selected filters.")

        for aid, lang_map in grouped.items():
            alert = alert_map.get(aid)
            sample = next(iter(lang_map.values()))
            sev = str(sample["severity"])
            urg = str(sample["urgency"])
            event_label = alert.disaster_type if alert else aid
            district = _location_text(alert, sample)
            countdown = format_expiry_countdown(str(sample["expires_at"]))

            with st.container(border=True):
                st.markdown(
                    f"### {html.escape(str(event_label))} &nbsp; {_severity_badge(sev)}",
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"District: {district}  •  Level: {sev} / {urg}  •  {countdown}  •  ID: {aid}"
                )
                card_langs = [lang for lang in LANGUAGES if lang in lang_map] + [
                    lang for lang in lang_map if lang not in LANGUAGES
                ]
                lang_tabs = st.tabs(card_langs)
                for tab, lang in zip(lang_tabs, card_langs):
                    msg = lang_map[lang]
                    mid = int(msg["id"])
                    approved_at = approval_times.get(mid, str(msg["updated_at"]))
                    with tab:
                        st.markdown(_draft_source_badge(msg.get("draft_source")), unsafe_allow_html=True)
                        st.write(msg["text"])
                        st.caption(
                            f"Approver: {msg['reviewer'] or '—'}  •  Approved: {approved_at}  •  "
                            f"{format_expiry_countdown(str(msg['expires_at']))}"
                        )
                        with st.expander("Edit approved message (returns to Pending)"):
                            with st.form(f"edit_approved_{mid}"):
                                editor = st.text_input("Editor name", key=f"ea_who_{mid}")
                                edited_text = st.text_area(
                                    "Message text",
                                    value=str(msg["text"]),
                                    key=f"ea_txt_{mid}",
                                    height=110,
                                )
                                if st.form_submit_button("Save edit & re-check"):
                                    if not editor.strip():
                                        st.error("Enter editor name.")
                                    else:
                                        if alert is not None:
                                            lang_idx, ref_draft = _reference_for(alert, lang)
                                            ok = validate_draft(edited_text, ref_draft, lang_idx)
                                        else:
                                            ok = bool(edited_text.strip())
                                        reason = "" if ok else "Check language and original numbers."
                                        db.edit_message(mid, edited_text, editor, ok, reason)
                                        st.rerun()
                        _render_status_log(db, mid)
    else:
        st.info("No approved messages yet.")

with tab_flagged:
    st.subheader(f"Flagged ({len(flagged_msgs)})")
    if not flagged_msgs:
        st.info("No flagged messages.")

    for msg in flagged_msgs:
        mid = int(msg["id"])
        alert = alert_map.get(str(msg["alert_id"]))
        with st.container(border=True):
            hist_badge = (
                " · <span style='background:#1d4ed8;color:#fff;padding:1px 6px;"
                "border-radius:8px;font-size:0.75em;'>historical</span>"
                if msg.get("source_tag") == "historical"
                else ""
            )
            st.markdown(
                f"**{html.escape(str(alert.disaster_type if alert else msg.get('hazard') or msg['alert_id']))}** · "
                f"{_severity_badge(str(msg['severity']))} · `{msg['urgency']}` · "
                f"`{msg['language']}` · `v{msg['version']}` · "
                f"{_draft_source_badge(msg.get('draft_source'))}{hist_badge}",
                unsafe_allow_html=True,
            )
            st.caption(f"{msg['alert_id']}  •  {_location_text(alert, msg)}  •  {format_expiry_countdown(str(msg['expires_at']))}")
            st.error(
                f"Flag source: {msg.get('flag_source') or 'unknown'}  |  "
                f"Reason: {msg.get('flag_reason') or 'No reason recorded'}"
            )
            if msg.get("fact_sheet"):
                with st.expander("Fact sheet", expanded=False):
                    st.text(str(msg["fact_sheet"]))
            if alert is not None:
                with st.expander("Official warning"):
                    st.write(alert.warning_message)
                    if alert.instruction:
                        st.info(alert.instruction)
            st.write(msg["text"])

            extra_feedback = st.text_input(
                "Additional feedback for regeneration (optional)",
                key=f"regen_fb_{mid}",
                placeholder="Defaults to the flag reason above",
            )
            if st.button("Regenerate with feedback", key=f"regen_btn_{mid}", type="primary"):
                if alert is None:
                    st.warning("Source alert XML not found for regeneration.")
                else:
                    feedback = extra_feedback.strip() or str(msg.get("flag_reason") or "")
                    lang = str(msg["language"])
                    lang_idx, ref_draft = _reference_for(alert, lang)
                    try:
                        new_text = regenerate_draft(alert, lang, ref_draft, feedback)
                        if not new_text:
                            raise ValueError("Empty generation")
                        ok = validate_draft(new_text, ref_draft, lang_idx)
                        check_reason = "" if ok else "Check language and original numbers."
                        new_status = db.regenerate_with_feedback(
                            mid,
                            new_text,
                            who="agentic_rag",
                            check_passed=ok,
                            check_reason=check_reason,
                            feedback=feedback,
                        )
                        if new_status == "pending":
                            st.success("Regenerated draft passed fact checks and returned to Pending.")
                        else:
                            st.warning("Regenerated draft failed fact checks and stayed in Flagged.")
                        st.rerun()
                    except Exception as exc:
                        st.warning(
                            f"{type(exc).__name__} • Check dependencies and GROQ_API_KEY. Message kept in Flagged."
                        )
            _render_status_log(db, mid)

with tab_archived:
    st.subheader(f"Expired/Superseded ({len(archived_msgs)})")
    view = st.radio("Filter", ["All", "Expired", "Superseded"], horizontal=True, key="arch_filter")
    filtered = [
        m
        for m in archived_msgs
        if view == "All" or str(m["status"]).lower() == view.lower()
    ]
    if not filtered:
        st.info("No expired or superseded messages matching this filter.")

    for msg in filtered:
        mid = int(msg["id"])
        alert = alert_map.get(str(msg["alert_id"]))
        with st.container(border=True):
            hist_badge = (
                " · <span style='background:#1d4ed8;color:#fff;padding:1px 6px;"
                "border-radius:8px;font-size:0.75em;'>historical</span>"
                if msg.get("source_tag") == "historical"
                else ""
            )
            st.markdown(
                f"**{str(msg['status']).upper()}** · "
                f"{html.escape(str(alert.disaster_type if alert else msg.get('hazard') or msg['alert_id']))} · "
                f"{_severity_badge(str(msg['severity']))} · `{msg['language']}` · `v{msg['version']}` · "
                f"{_draft_source_badge(msg.get('draft_source'))}{hist_badge}",
                unsafe_allow_html=True,
            )
            st.caption(
                f"{msg['alert_id']}  •  {_location_text(alert, msg)}  •  "
                f"Expires: {msg['expires_at']}  •  Updated: {msg['updated_at']}"
            )
            st.write(msg["text"])
            _render_status_log(db, mid)
