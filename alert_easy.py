"""alert_easy • Run with: python -m streamlit run alert_easy.py"""

from __future__ import annotations

import html
import json
import os
import threading
import time as _time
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
from src.queue_ui import (
    AlertGroup,
    default_language_for_alert,
    group_messages_by_alert,
    regenerate_language_draft,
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
def get_poll_lock() -> threading.Lock:
    return threading.Lock()


def _load_streamlit_secrets_into_env() -> None:
    """Expose GROQ_API_KEY / GROQ_MODEL from Streamlit Cloud secrets to os.environ if unset."""
    try:
        for key in ("GROQ_API_KEY", "GROQ_MODEL"):
            if not os.getenv(key) and key in st.secrets:
                val = str(st.secrets[key]).strip()
                if val:
                    os.environ[key] = val
    except Exception:
        # No secrets.toml configured locally; continue cleanly with .env / template fallback.
        pass


def _is_poll_stale(poller_state: Dict[str, str], interval_seconds: int) -> bool:
    last_dt = parse_timestamp(poller_state.get("last_poll_at", ""))
    if last_dt is None:
        return True
    age_sec = (datetime.now(timezone.utc) - last_dt).total_seconds()
    return age_sec >= max(30, interval_seconds)


def _run_in_app_poll(db: QueueDB, *, force: bool = False) -> str:
    """Run one Sachet live poll inside the Streamlit process (safe for Streamlit Community Cloud)."""
    lock = get_poll_lock()
    if not lock.acquire(blocking=False):
        return "Poll already in progress."
    try:
        poller_state = db.get_poller_state()
        interval = int(CONFIG["poll_interval_seconds"])
        if not force and not _is_poll_stale(poller_state, interval):
            return ""

        from poller import poll_once
        from src.etag_cache import DEFAULT_CACHE_DIR, ETagCache, FetchError

        cache = ETagCache(DEFAULT_CACHE_DIR)
        has_groq = bool(os.getenv("GROQ_API_KEY"))
        # Fall back cleanly to template drafts when no key is set or daily budget is exhausted.
        use_groq = has_groq and db.get_daily_tokens_used() < int(CONFIG["daily_token_budget"])
        try:
            summary = poll_once(
                db=db,
                cache=cache,
                rss_url=CONFIG["rss_url"],
                user_agent=CONFIG["user_agent"],
                regions=CONFIG["regions"],
                hazard_keywords=CONFIG["hazard_keywords"],
                allowed_languages=CONFIG["allowed_languages"],
                region_districts=CONFIG.get("region_districts"),
                region_suffixes=CONFIG.get("region_suffixes"),
                max_per_poll=int(CONFIG["max_per_poll"]),
                max_ambiguous_per_poll=int(CONFIG.get("max_ambiguous_per_poll", 10)),
                max_alert_age_hours=float(CONFIG.get("max_alert_age_hours", 48)),
                daily_token_budget=int(CONFIG["daily_token_budget"]),
                timeout=int(CONFIG["http_timeout_seconds"]),
                use_groq=use_groq,
                explain=False,
            )
            mode = "Groq" if use_groq else "template drafts"
            return (
                f"Polled live feed ({mode}): {summary.new_count} new, "
                f"{summary.skipped_count} skipped, {summary.superseded_count} superseded."
            )
        except FetchError as exc:
            db.update_poller_state(
                status="paused",
                pause_reason=f"Live poll error: {exc}",
                last_poll_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            return f"Live poll failed: {exc}"
        except Exception as exc:
            db.update_poller_state(
                status="paused",
                pause_reason=f"Live poll error ({type(exc).__name__}): {exc}",
                last_poll_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            return f"Live poll error ({type(exc).__name__}): {exc}"
    finally:
        lock.release()


def _severity_badge(severity: str) -> str:
    color = SEVERITY_COLORS.get(severity.strip().lower(), "#4b5563")
    label = html.escape(severity or "Unknown")
    return (
        f"<span style='background:{color};color:#fff;padding:2px 8px;"
        f"border-radius:10px;font-size:0.8em;font-weight:600;'>{label}</span>"
    )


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


def _render_status_log(db: QueueDB, message_id: int) -> None:
    entries = db.get_status_log(message_id)
    if not entries:
        return
    with st.expander(f"Status history ({len(entries)})", expanded=False):
        for entry in entries:
            frm = entry["from_status"] or "—"
            reason = f" · {entry['reason']}" if entry["reason"] else ""
            st.caption(f"{entry['time']}  |  {frm} → {entry['to_status']}  |  {entry['who']}{reason}")


def _render_version_history(db: QueueDB, alert_id: str, language: str) -> None:
    versions = db.get_message_versions(alert_id, language)
    if len(versions) <= 1:
        return
    with st.expander(f"Version history ({len(versions)} versions)", expanded=False):
        for v in versions:
            st.caption(
                f"v{v['version']} · {v['status']} · {v.get('draft_source', '')} · {v['updated_at']}"
            )
            st.text(str(v["text"]))


def _select_language_for_card(tab_name: str, group: AlertGroup) -> str:
    """Render per-alert language dropdown and persist selection across auto-refresh."""
    ordered = [l for l in LANGUAGES if l in group.languages] + [
        l for l in group.languages if l not in LANGUAGES
    ]
    state_key = f"selected_lang_{tab_name}_{group.alert_id}"
    default_lang = default_language_for_alert(group.languages)
    if state_key not in st.session_state or st.session_state[state_key] not in ordered:
        st.session_state[state_key] = default_lang

    return st.selectbox(
        "Language",
        ordered,
        key=state_key,
        format_func=lambda lang: f"{lang} - {group.languages[lang]['status']}",
    )


def _render_alert_header(group: AlertGroup) -> None:
    """Render the single shared header for an alert card."""
    is_cancel = group.msg_type.strip().lower() == "cancel"
    prefix = "CANCEL · " if is_cancel else ""
    hist_badge = (
        " · <span style='background:#1d4ed8;color:#fff;padding:1px 6px;"
        "border-radius:8px;font-size:0.75em;'>historical</span>"
        if group.source_tag == "historical"
        else ""
    )
    chip = (
        f"<span style='background:#334155;color:#fff;padding:2px 8px;"
        f"border-radius:10px;font-size:0.78em;font-weight:600;'>{html.escape(group.summary_chip)}</span>"
    )
    h_left, h_right = st.columns([3, 1])
    with h_left:
        st.markdown(
            f"**{prefix}{html.escape(group.hazard)}** · {_severity_badge(group.severity)} · "
            f"`{group.urgency}` · {chip}{hist_badge}",
            unsafe_allow_html=True,
        )
        st.caption(
            f"ID: {group.alert_id}  •  Region/Districts: {group.area or '—'}  •  "
            f"Issuer: {group.issuer or '—'}"
        )
    with h_right:
        st.caption(format_expiry_countdown(group.expires_at))
        st.caption(f"Expires: {group.expires_at or '—'}")

    if group.source_headline:
        st.markdown(f"**Original headline:** {group.source_headline}")
    if group.source_instruction:
        st.info(f"**Original instruction:** {group.source_instruction}")
    if group.fact_sheet:
        with st.expander("Fact sheet", expanded=False):
            st.text(group.fact_sheet)


def _render_language_actions(
    *,
    db: QueueDB,
    tab_name: str,
    group: AlertGroup,
    lang: str,
    msg: Dict[str, object],
    alert_obj: Alert | None,
    budget_exhausted: bool,
    daily_token_budget: int,
    tokens_used: int,
    approval_times: Dict[int, str],
) -> None:
    """Render message text, provenance, flags, and Approve/Edit/Reject/Regenerate for ONE language."""
    mid = int(msg["id"])
    status = str(msg["status"])
    has_conflict = msg.get("flag_source") == "source_conflict"
    feedback_key = f"regen_feedback_{tab_name}_{mid}"

    st.markdown(
        f"**{lang}** (`v{msg['version']}` · `{status}`) · {_draft_source_badge(msg.get('draft_source'))}",
        unsafe_allow_html=True,
    )
    if msg.get("flag_reason"):
        st.error(f"Check/Review flag ({msg.get('flag_source') or 'unknown'}): {msg['flag_reason']}")
    elif status == "approved":
        st.success(
            f"Approved by {msg.get('reviewer') or '—'} at {approval_times.get(mid, msg['updated_at'])}"
        )

    st.write(msg["text"])
    if feedback_key in st.session_state and st.session_state[feedback_key]:
        msg_info = st.session_state.pop(feedback_key)
        st.info(msg_info)

    if status in ("expired", "superseded"):
        _render_version_history(db, group.alert_id, lang)
        _render_status_log(db, mid)
        return

    c_app, c_edit, c_rej, c_reg = st.columns(4)

    with c_app.popover(
        "Approve",
        disabled=(status != "pending" or has_conflict),
        use_container_width=True,
    ):
        with st.form(f"app_{tab_name}_{mid}", clear_on_submit=True):
            reviewer = st.text_input("Reviewer name", key=f"app_who_{tab_name}_{mid}")
            note = st.text_input("Optional note", key=f"app_note_{tab_name}_{mid}")
            if st.form_submit_button("Confirm approve", type="primary", disabled=has_conflict):
                if not reviewer.strip():
                    st.error("Enter reviewer name.")
                else:
                    db.approve_message(mid, reviewer, note)
                    st.rerun()

    with c_edit.popover("Edit", use_container_width=True):
        with st.form(f"edit_{tab_name}_{mid}"):
            editor = st.text_input("Editor name", key=f"edit_who_{tab_name}_{mid}")
            new_text = st.text_area("Draft text", value=str(msg["text"]), key=f"edit_txt_{tab_name}_{mid}", height=120)
            if st.form_submit_button("Save edit"):
                if not editor.strip():
                    st.error("Enter editor name.")
                else:
                    if alert_obj is not None:
                        lang_idx = LANGUAGES.index(lang) if lang in LANGUAGES else 0
                        ref_draft = rewrite_alert(alert_obj)[1][lang_idx]
                        ok = validate_draft(new_text, ref_draft, lang_idx)
                    else:
                        ok = bool(new_text.strip())
                    reason = "" if ok else "Check language and original numbers."
                    db.edit_message(mid, new_text, editor, ok, reason)
                    st.rerun()

    with c_rej.popover("Reject", use_container_width=True):
        with st.form(f"rej_{tab_name}_{mid}", clear_on_submit=True):
            reviewer = st.text_input("Reviewer name", key=f"rej_who_{tab_name}_{mid}")
            reason = st.selectbox("Reason", REJECTION_REASONS, key=f"rej_rsn_{tab_name}_{mid}")
            note = st.text_input("Optional note", key=f"rej_note_{tab_name}_{mid}")
            if st.form_submit_button("Confirm reject"):
                if not reviewer.strip():
                    st.error("Enter reviewer name.")
                else:
                    db.reject_message(mid, reviewer, reason, note)
                    st.rerun()

    with c_reg.popover(
        "Regenerate",
        disabled=budget_exhausted,
        use_container_width=True,
    ):
        if budget_exhausted:
            st.warning(f"Daily token budget exhausted ({tokens_used}/{daily_token_budget}).")
        else:
            with st.form(f"reg_{tab_name}_{mid}", clear_on_submit=True):
                who = st.text_input("Reviewer name", key=f"reg_who_{tab_name}_{mid}")
                reason_cat = st.selectbox("Reason", REJECTION_REASONS, key=f"reg_rsn_{tab_name}_{mid}")
                fb_note = st.text_input("What is wrong (optional feedback)", key=f"reg_fb_{tab_name}_{mid}")
                if st.form_submit_button("Run Regenerate", type="primary"):
                    ok, info_msg, _new_id = regenerate_language_draft(
                        db=db,
                        message_id=mid,
                        who=who or "reviewer",
                        reason_category=reason_cat,
                        feedback_note=fb_note,
                        daily_token_budget=daily_token_budget,
                        alert=alert_obj,
                    )
                    st.session_state[feedback_key] = info_msg
                    st.rerun()

    if budget_exhausted:
        st.caption(f"Regenerate disabled: daily token budget exhausted ({tokens_used}/{daily_token_budget}).")

    _render_version_history(db, group.alert_id, lang)
    _render_status_log(db, mid)


# Expose Streamlit Cloud secrets (if configured) to os.environ.
_load_streamlit_secrets_into_env()

# Load alert definitions, initialize SQLite queue, and reconcile expiry on every page load.
alerts = get_alerts()
alert_map: Dict[str, Alert] = {a.identifier: a for a in alerts}
db = get_db()

# Ensure Archive view always has the 10 historical CAP XML alerts tagged source_tag='historical'.
has_historical = any(m.get("source_tag") == "historical" for m in db.get_messages())
if not has_historical:
    db.seed_from_alerts(alerts, ALERTS_DIR)

# Auto-poll Sachet when last_poll_at is missing or stale (ideal for Streamlit Community Cloud).
poll_notice = _run_in_app_poll(db, force=False)

expired_now = db.expire_overdue_messages()
poller_state = db.get_poller_state()
tokens_used = db.get_daily_tokens_used()
token_budget = int(poller_state.get("daily_token_budget", CONFIG["daily_token_budget"]))
budget_exhausted = tokens_used >= token_budget

view_mode = st.sidebar.radio("Queue view", ["Live", "Archive"], horizontal=True, index=0, key="queue_view_mode")
all_messages = db.get_messages()
groups = group_messages_by_alert(all_messages, view_mode=view_mode, alert_map=alert_map)

pending_alerts = [g for g in groups if g.has_pending]
approved_alerts = [g for g in groups if g.has_approved]
flagged_alerts = [g for g in groups if g.has_flagged]
archived_msgs = [
    m
    for m in db.get_messages(("expired", "superseded"))
    if (m.get("source_tag") == "historical") == (view_mode == "Archive")
]
archived_alert_ids = {str(m["alert_id"]) for m in archived_msgs}
approval_times = db.get_approval_times()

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
    if st.button("Poll live feed now", use_container_width=True, key="manual_poll_btn"):
        with st.spinner("Polling NDMA Sachet feed..."):
            st.session_state["_last_poll_notice"] = _run_in_app_poll(db, force=True)
        st.rerun()
    st.metric("Pending alerts", len(pending_alerts))
    st.metric("Approved alerts", len(approved_alerts))
    st.metric("Flagged alerts", len(flagged_alerts))
    st.metric("Expired / Superseded", len(archived_alert_ids))
    st.link_button("Open Sachet", "https://sachet.ndma.gov.in/")
    st.download_button(
        "Export queue (SQLite)",
        json.dumps(
            {
                "feed": FEED_URL,
                "sources": [alert_to_dict(x) for x in alerts],
                "poller_state": poller_state,
                "messages": all_messages,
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
manual_notice = st.session_state.pop("_last_poll_notice", "")
if manual_notice:
    st.info(manual_notice)
elif poll_notice:
    st.info(poll_notice)
if expired_now:
    st.info(f"Moved {expired_now} overdue message(s) to Expired on page load.")

tab_pending, tab_approved, tab_flagged, tab_archived = st.tabs(
    [
        f"Pending ({len(pending_alerts)})",
        f"Approved ({len(approved_alerts)})",
        f"Flagged ({len(flagged_alerts)})",
        f"Expired/Superseded ({len(archived_alert_ids)})",
    ]
)

with tab_pending:
    st.subheader(f"Pending alerts ({len(pending_alerts)})")
    st.caption("Sorted by Cancel first, then severity, urgency, and age.")
    if not pending_alerts:
        st.info("No pending alerts in this view.")

    for group in pending_alerts:
        with st.container(border=True):
            _render_alert_header(group)
            lang = _select_language_for_card("pending", group)
            _render_language_actions(
                db=db,
                tab_name="pending",
                group=group,
                lang=lang,
                msg=group.languages[lang],
                alert_obj=alert_map.get(group.alert_id),
                budget_exhausted=budget_exhausted,
                daily_token_budget=token_budget,
                tokens_used=tokens_used,
                approval_times=approval_times,
            )

with tab_approved:
    st.warning("Simulated - not an official alert system")
    st.subheader(f"Approved alerts ({len(approved_alerts)})")

    if approved_alerts:
        f1, f2, f3 = st.columns(3)
        lang_filter = f1.multiselect("Approved language", LANGUAGES, default=LANGUAGES, key="app_lang_filter")
        sev_options = sorted({g.severity for g in approved_alerts})
        sev_filter = f2.multiselect("Severity", sev_options, default=sev_options, key="app_sev_filter")
        districts = sorted({g.area for g in approved_alerts})
        dist_filter = f3.multiselect("District / area", districts, default=districts, key="app_dist_filter")

        filtered_approved = [
            g
            for g in approved_alerts
            if any(l in lang_filter for l in g.approved_languages)
            and g.severity in sev_filter
            and g.area in dist_filter
        ]
        if not filtered_approved:
            st.info("No approved alerts match the selected filters.")

        for group in filtered_approved:
            with st.container(border=True):
                _render_alert_header(group)
                st.caption(f"Approved languages: {', '.join(group.approved_languages)}")
                lang = _select_language_for_card("approved", group)
                _render_language_actions(
                    db=db,
                    tab_name="approved",
                    group=group,
                    lang=lang,
                    msg=group.languages[lang],
                    alert_obj=alert_map.get(group.alert_id),
                    budget_exhausted=budget_exhausted,
                    daily_token_budget=token_budget,
                    tokens_used=tokens_used,
                    approval_times=approval_times,
                )
    else:
        st.info("No approved alerts in this view.")

with tab_flagged:
    st.subheader(f"Flagged alerts ({len(flagged_alerts)})")
    if not flagged_alerts:
        st.info("No flagged alerts in this view.")

    for group in flagged_alerts:
        with st.container(border=True):
            _render_alert_header(group)
            lang = _select_language_for_card("flagged", group)
            _render_language_actions(
                db=db,
                tab_name="flagged",
                group=group,
                lang=lang,
                msg=group.languages[lang],
                alert_obj=alert_map.get(group.alert_id),
                budget_exhausted=budget_exhausted,
                daily_token_budget=token_budget,
                tokens_used=tokens_used,
                approval_times=approval_times,
            )

with tab_archived:
    st.subheader(f"Expired/Superseded ({len(archived_alert_ids)} alerts)")
    view = st.radio("Filter", ["All", "Expired", "Superseded"], horizontal=True, key="arch_filter")
    filtered_arch = [
        m
        for m in archived_msgs
        if view == "All" or str(m["status"]).lower() == view.lower()
    ]
    if not filtered_arch:
        st.info("No expired or superseded messages matching this filter.")

    for msg in filtered_arch:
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
                f"{msg['alert_id']}  •  {msg.get('area') or '—'}  •  "
                f"Expires: {msg['expires_at']}  •  Updated: {msg['updated_at']}"
            )
            st.write(msg["text"])
            _render_status_log(db, mid)
