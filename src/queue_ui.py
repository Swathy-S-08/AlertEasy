"""Alert-level grouping, default language selection, and single-language regeneration helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from src.alerts import LANGUAGES, Alert, SCRIPT_PATTERNS, rewrite_alert, validate_draft
from src.fidelity import (
    extract_contacts,
    extract_source_instructions,
    finalize_message,
    format_valid_until,
)
from src.live_ingest import (
    check_districts_present,
    ensure_full_districts_in_message,
    format_dates_in_words,
)
from src.llm import DailyLimitError, GroqCallResult, ask_groq_detailed
from src.queue_db import SEVERITY_RANK, URGENCY_RANK, QueueDB, parse_timestamp

DetailedLlmFn = Callable[[str], GroqCallResult]


@dataclass
class AlertGroup:
    alert_id: str
    msg_type: str
    hazard: str
    severity: str
    urgency: str
    area: str
    issuer: str
    expires_at: str
    created_at: str
    fact_sheet: str
    source_headline: str
    source_instruction: str
    source_tag: str
    languages: Dict[str, Dict[str, object]]

    @property
    def approved_count(self) -> int:
        return sum(1 for m in self.languages.values() if m.get("status") == "approved")

    @property
    def total_languages(self) -> int:
        return len(self.languages)

    @property
    def summary_chip(self) -> str:
        return f"{self.approved_count}/{self.total_languages} approved"

    @property
    def approved_languages(self) -> List[str]:
        return [
            lang
            for lang in LANGUAGES
            if lang in self.languages and self.languages[lang].get("status") == "approved"
        ]

    @property
    def has_pending(self) -> bool:
        return any(m.get("status") == "pending" for m in self.languages.values())

    @property
    def has_approved(self) -> bool:
        return any(m.get("status") == "approved" for m in self.languages.values())

    @property
    def has_flagged(self) -> bool:
        return any(m.get("status") == "flagged" for m in self.languages.values())


def _in_view(msg: Dict[str, object], view_mode: str) -> bool:
    is_hist = msg.get("source_tag") == "historical"
    return is_hist if view_mode == "Archive" else not is_hist


def _not_expired(msg: Dict[str, object], now_utc: datetime) -> bool:
    exp_dt = parse_timestamp(str(msg.get("expires_at", "")))
    return exp_dt is None or exp_dt > now_utc


def group_messages_by_alert(
    messages: Sequence[Dict[str, object]],
    *,
    view_mode: str = "Live",
    alert_map: Optional[Dict[str, Alert]] = None,
    now: Optional[datetime] = None,
) -> List[AlertGroup]:
    """Group latest message version per `(alert_id, language)` into one `AlertGroup` per alert."""
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    amap = alert_map or {}

    # Pick latest version per (alert_id, language), excluding expired/superseded if a newer active exists.
    by_alert_lang: Dict[str, Dict[str, Dict[str, object]]] = {}
    for msg in messages:
        if not _in_view(msg, view_mode):
            continue
        aid = str(msg["alert_id"])
        lang = str(msg["language"])
        lang_dict = by_alert_lang.setdefault(aid, {})
        existing = lang_dict.get(lang)
        if existing is None or int(msg["version"]) > int(existing["version"]):
            lang_dict[lang] = msg

    groups: List[AlertGroup] = []
    for aid, lang_map in by_alert_lang.items():
        # In Live view, exclude alerts whose expiry has passed from active grouping if all are expired,
        # and ensure expired messages don't sit in Pending.
        sample = next(iter(lang_map.values()))
        src_alert = amap.get(aid)
        hazard = str(sample.get("hazard") or (src_alert.disaster_type if src_alert else aid))
        area = str(
            sample.get("area")
            or (
                " · ".join(filter(None, [src_alert.area_description, src_alert.places]))
                if src_alert
                else aid
            )
        )
        issuer = str(sample.get("source_sender") or (src_alert.alert_source if src_alert else ""))
        headline = str(sample.get("source_headline") or (src_alert.warning_message if src_alert else ""))
        instruction = str(sample.get("source_instruction") or (src_alert.instruction if src_alert else ""))

        if view_mode == "Live":
            filtered_langs = {
                l: m
                for l, m in lang_map.items()
                if not (m.get("status") == "pending" and not _not_expired(m, now_utc))
            }
            if not filtered_langs:
                continue
            lang_map = filtered_langs

        groups.append(
            AlertGroup(
                alert_id=aid,
                msg_type=str(sample.get("msg_type") or "Alert"),
                hazard=hazard,
                severity=str(sample.get("severity") or "Unknown"),
                urgency=str(sample.get("urgency") or "Unknown"),
                area=area,
                issuer=issuer,
                expires_at=str(sample.get("expires_at") or ""),
                created_at=str(sample.get("created_at") or ""),
                fact_sheet=str(sample.get("fact_sheet") or ""),
                source_headline=headline,
                source_instruction=instruction,
                source_tag=str(sample.get("source_tag") or "live"),
                languages=lang_map,
            )
        )

    groups.sort(
        key=lambda g: (
            0 if g.msg_type.strip().lower() == "cancel" else 1,
            SEVERITY_RANK.get(g.severity.strip().lower(), 5),
            URGENCY_RANK.get(g.urgency.strip().lower(), 5),
            g.created_at,
            g.alert_id,
        )
    )
    return groups


def default_language_for_alert(lang_map: Dict[str, Dict[str, object]]) -> str:
    """Default to the first language in LANGUAGES order that is pending or flagged."""
    ordered = [l for l in LANGUAGES if l in lang_map] + [l for l in lang_map if l not in LANGUAGES]
    for lang in ordered:
        if lang_map[lang].get("status") in ("pending", "flagged"):
            return lang
    return ordered[0] if ordered else LANGUAGES[0]


def build_regenerate_prompt(
    *,
    language: str,
    fact_sheet: str,
    instruction: str,
    previous_draft: str,
    feedback: str,
    districts: Sequence[str] = (),
) -> str:
    districts_line = (
        f"Include EVERY single district name verbatim (no truncation): {', '.join(districts)}"
        if districts
        else "Preserve exact location names if any; do NOT invent any place or district name."
    )
    return (
        f"Regenerate this public disaster alert draft in {language}.\n"
        "Write the entire message in that language (do NOT add English labels like 'Areas:' in Hindi or Malayalam).\n"
        "Write all dates in words (e.g., '11 December 2026'), never as numeric DD.MM.YYYY.\n"
        "Preserve EVERY instruction, qualifier, risk level, wind speed, elevation, duration, and date unchanged.\n"
        f"{districts_line}\n"
        "Keep numbers other than dates as ASCII digits (0-9). Never add new advice.\n"
        f"Fact sheet:\n{fact_sheet}\n\n"
        f"XML instruction:\n{instruction or 'None'}\n\n"
        f"Previous draft:\n{previous_draft}\n\n"
        f"Reviewer feedback:\n{feedback}"
    ).strip()


def regenerate_language_draft(
    *,
    db: QueueDB,
    message_id: int,
    who: str,
    reason_category: str,
    feedback_note: str,
    daily_token_budget: int,
    alert: Optional[Alert] = None,
    llm_fn: Optional[DetailedLlmFn] = None,
    now: Optional[datetime] = None,
) -> Tuple[bool, str, Optional[int]]:
    """Regenerate ONE language draft, run checks, save new version (v2+), and log tokens.

    Returns `(success, status_message, new_message_id)`.
    """
    ref_now = now or datetime.now(timezone.utc)
    msg = db.get_message(message_id)
    if msg is None:
        return False, f"Message {message_id} not found.", None

    used = db.get_daily_tokens_used(now=ref_now)
    if used >= daily_token_budget:
        return False, f"Daily token budget exhausted ({used}/{daily_token_budget}).", None

    language = str(msg["language"])
    lang_idx = LANGUAGES.index(language) if language in LANGUAGES else 0
    combined_feedback = (
        f"{reason_category}: {feedback_note.strip()}" if feedback_note.strip() else reason_category
    )
    districts = [d.strip() for d in str(msg.get("area") or "").split(",") if d.strip()]

    prompt = build_regenerate_prompt(
        language=language,
        fact_sheet=str(msg.get("fact_sheet") or ""),
        instruction=str(msg.get("source_instruction") or (alert.instruction if alert else "")),
        previous_draft=str(msg["text"]),
        feedback=combined_feedback,
        districts=districts,
    )

    caller = llm_fn or ask_groq_detailed
    try:
        res = caller(prompt)
    except DailyLimitError as exc:
        db.update_poller_state(status="paused", pause_reason=str(exc))
        return False, f"Daily limit reached: {exc}", None
    except Exception as exc:
        return False, f"Model call failed ({type(exc).__name__}): {exc}", None

    db.add_daily_tokens(res.total_tokens, now=ref_now)

    if not res.text.strip():
        reason_detail = f"finish_reason={res.finish_reason or 'unknown'}"
        return (
            False,
            f"Model returned empty output after retry ({reason_detail}). Previous draft retained.",
            None,
        )

    new_text = format_dates_in_words(res.text.strip())
    if districts:
        new_text = ensure_full_districts_in_message(new_text, districts, language=language)

    source_inst = str(msg.get("source_instruction") or (alert.instruction if alert else "")).strip()
    source_hl = str(msg.get("source_headline") or (alert.warning_message if alert else "")).strip()
    src_instructions = extract_source_instructions(
        instruction=source_inst,
        description=alert.description if alert else "",
        headline=source_hl,
    )
    contacts = extract_contacts(
        headline=source_hl,
        description=alert.description if alert else "",
        instruction=source_inst,
    )
    ref_text = str(msg["text"])
    if alert is not None:
        ref_text = format_dates_in_words(rewrite_alert(alert)[1][lang_idx])

    new_text, additions, report = finalize_message(
        draft_text=new_text,
        language=language,
        source_instructions=src_instructions,
        contacts=contacts,
        expires_iso=str(msg.get("expires_at") or ""),
        headline=source_hl,
        reference_text=ref_text,
    )

    # Re-run all fact and instruction checks.
    reasons: List[str] = list(report.flags)
    if "no districts named" in str(msg.get("fact_sheet") or "").lower() and "no districts named" not in reasons:
        reasons.append("no districts named")
    if districts:
        d_ok, missing = check_districts_present(new_text, districts)
        if not d_ok:
            reasons.append(f"Missing district(s): {', '.join(missing)}")
    expected_vu = format_valid_until(str(msg.get("expires_at") or ""), language)
    body_for_digit_check = new_text.replace(expected_vu, "").strip() if expected_vu else new_text
    ref_for_digit_check = ref_text.replace(expected_vu, "").strip() if expected_vu else ref_text
    if not validate_draft(body_for_digit_check, ref_for_digit_check, lang_idx) and "missing number" not in " ".join(reasons):
        reasons.append("Check language and original numbers.")

    check_passed = len(reasons) == 0
    fb_with_add = combined_feedback + (f" | code_added={','.join(additions)}" if additions else "")
    new_id = db.regenerate_new_version(
        message_id=message_id,
        new_text=new_text,
        who=who.strip() or "reviewer",
        check_passed=check_passed,
        check_reason="; ".join(reasons),
        feedback=fb_with_add,
        tokens_used=res.total_tokens,
        draft_source="model draft",
        now=ref_now,
    )
    if check_passed:
        return True, f"Saved v{int(msg['version']) + 1} to Pending ({res.total_tokens} tokens).", new_id
    return (
        False,
        f"Saved v{int(msg['version']) + 1} to Flagged ({'; '.join(reasons)}) ({res.total_tokens} tokens).",
        new_id,
    )
