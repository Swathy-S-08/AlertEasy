"""Live RSS poller and historical replay runner for AlertEasy.

Examples:
    python poller.py --interval 300 --region Uttarakhand --max-per-poll 5 --daily-token-budget 100000
    python poller.py --replay data/alerts --delay 10
"""

from __future__ import annotations

try:
    import truststore

    truststore.inject_into_ssl()
except ImportError as exc:
    raise ImportError(
        "The 'truststore' package is required for HTTPS certificate verification "
        "using the OS trust store. Install it with: pip install truststore"
    ) from exc

import argparse
import signal
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from src.alerts import LANGUAGES, validate_draft
from src.config import load_config
from src.etag_cache import DEFAULT_CACHE_DIR, ETagCache, FetchError, TransportFn
from src.fidelity import finalize_message, format_valid_until
from src.live_ingest import (
    build_baseline_drafts_for_live,
    check_districts_present,
    classify_headline_region,
    ensure_full_districts_in_message,
    extract_id_timestamp_utc,
    format_dates_in_words,
    gate_alert,
    get_id_age_hours,
    matches_hazard_filter,
    matches_issuer_suffix,
    matches_xml_region,
    parse_cap_alert_bytes,
    parse_rss_items,
)
from src.llm import DailyLimitError, ask_groq_with_usage
from src.queue_db import DEFAULT_DB_PATH, SEVERITY_RANK, URGENCY_RANK, QueueDB

GenerateFn = Callable[[str], Tuple[str, int]]


@dataclass
class PollSummary:
    new_count: int = 0
    skipped_count: int = 0
    error_count: int = 0
    superseded_count: int = 0
    paused: bool = False
    pause_reason: str = ""
    from_cache: bool = False
    reason_counts: Dict[str, int] = field(default_factory=dict)
    explain_lines: List[str] = field(default_factory=list)


class _BudgetExhausted(RuntimeError):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _generate_drafts(
    parsed,
    *,
    db: QueueDB,
    daily_token_budget: int,
    use_groq: bool,
    llm_fn: Optional[GenerateFn],
    now: datetime,
) -> Tuple[List[str], List[str], bool, str]:
    """Return `(drafts_for_3_languages, draft_sources, paused, pause_reason)`."""
    baseline = build_baseline_drafts_for_live(parsed)
    if not use_groq:
        return baseline, ["template draft (not simplified)"] * len(LANGUAGES), False, ""

    ask = llm_fn or ask_groq_with_usage
    drafts: List[str] = []
    draft_sources: List[str] = []
    districts_line = (
        f"Include EVERY single district name verbatim (no truncation): {', '.join(parsed.district_list)}"
        if parsed.district_list
        else "No districts are named in the source; do NOT invent any place or district name."
    )
    source_note = (
        f"Primary source language is {parsed.primary_language} (no English info block); "
        "English output must be a faithful translation."
        if parsed.english_is_translation
        else ""
    )
    contacts_line = (
        "Must-keep emergency numbers: " + ", ".join(c.number for c in parsed.contacts)
        if parsed.contacts
        else ""
    )

    for lang_idx, language in enumerate(LANGUAGES):
        used = db.get_daily_tokens_used(now=now)
        if used >= daily_token_budget:
            return drafts, draft_sources, True, f"Daily token budget reached ({used}/{daily_token_budget})"

        prompt = (
            f"Rewrite this official disaster alert as a short, simple public message in {language}.\n"
            "Write the entire message in that language (do NOT add English labels like 'Areas:' in Hindi or Malayalam).\n"
            "Write all dates in words (e.g., '11 December 2026'), never as numeric DD.MM.YYYY.\n"
            "Keep the body concise while preserving EVERY instruction, qualifier, risk level, "
            "wind speed, elevation, duration, and date unchanged.\n"
            f"{districts_line}\n"
            f"{contacts_line}\n"
            f"{source_note}\n"
            "Keep numbers other than dates as ASCII digits (0-9). Never add new advice.\n"
            f"Source warning: {parsed.alert.warning_message}\n"
            f"Source instruction: {parsed.alert.instruction}\n"
            f"Fact sheet:\n{parsed.fact_sheet}"
        ).strip()
        try:
            text, tokens = ask(prompt)
        except DailyLimitError as exc:
            return drafts, draft_sources, True, str(exc)

        total_used = db.add_daily_tokens(tokens, now=now)
        text = text.strip()
        if not text:
            text = baseline[lang_idx]
            draft_sources.append("template draft (not simplified)")
        else:
            text = format_dates_in_words(text)
            if parsed.district_list:
                text = ensure_full_districts_in_message(text, parsed.district_list, language=language)
            draft_sources.append("model draft")
        drafts.append(text)

        if total_used >= daily_token_budget:
            return drafts, draft_sources, True, f"Daily token budget reached ({total_used}/{daily_token_budget})"

    return drafts, draft_sources, False, ""


def ingest_xml_bytes(
    xml_bytes: bytes,
    *,
    db: QueueDB,
    source_file: str,
    allowed_languages: Sequence[str],
    regions: Sequence[str] = (),
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
    check_xml_region: bool = False,
    source_tag: str = "live",
    ignore_expiry: bool = False,
    daily_token_budget: int = 100000,
    use_groq: bool = False,
    llm_fn: Optional[GenerateFn] = None,
    extra_note: str = "",
    now: Optional[datetime] = None,
) -> Tuple[str, int, bool, str]:
    """Gate, parse, supersede, and insert drafts for a single CAP XML payload.

    Returns `(outcome_status, superseded_count, paused, pause_reason)`.
    """
    ref_now = now or _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    parsed = parse_cap_alert_bytes(
        xml_bytes,
        source_file=source_file,
        allowed_languages=allowed_languages,
    )
    alert_id = parsed.alert.identifier or source_file

    if check_xml_region and not matches_xml_region(parsed, regions, region_districts):
        db.mark_alert_seen(alert_id, "region_no_match", now=ref_now)
        return "region_no_match", 0, False, ""

    allowed, skip_reason = gate_alert(
        parsed,
        allowed_languages=allowed_languages,
        now=ref_now,
        ignore_expiry=ignore_expiry,
    )
    if not allowed:
        db.mark_alert_seen(alert_id, skip_reason, now=ref_now)
        return skip_reason, 0, False, ""

    return _insert_parsed_alert(
        parsed,
        db=db,
        source_tag=source_tag,
        daily_token_budget=daily_token_budget,
        use_groq=use_groq,
        llm_fn=llm_fn,
        extra_note=extra_note,
        now=ref_now,
    )


def _insert_parsed_alert(
    parsed,
    *,
    db: QueueDB,
    source_tag: str = "live",
    daily_token_budget: int = 100000,
    use_groq: bool = False,
    llm_fn: Optional[GenerateFn] = None,
    extra_note: str = "",
    now: Optional[datetime] = None,
) -> Tuple[str, int, bool, str]:
    """Generate drafts, supersede older matching alerts, and insert rows into SQLite."""
    ref_now = now or _utc_now()
    alert_id = parsed.alert.identifier or parsed.alert.source_file

    drafts, draft_sources, paused, pause_reason = _generate_drafts(
        parsed,
        db=db,
        daily_token_budget=daily_token_budget,
        use_groq=use_groq,
        llm_fn=llm_fn,
        now=ref_now,
    )
    if paused and len(drafts) < len(LANGUAGES):
        # Fallback to template drafts so the alert is queued without model draft rather than dropped.
        baseline = build_baseline_drafts_for_live(parsed)
        drafts = baseline
        draft_sources = ["template draft (not simplified)"] * len(LANGUAGES)
        extra_note = (extra_note + "\n" if extra_note else "") + "queued without model draft: budget/cap"

    area_key = (
        ", ".join(parsed.district_list)
        if parsed.district_list
        else parsed.alert.area_description
    )
    hazard_key = parsed.alert.disaster_type
    superseded = db.supersede_matching_alerts(
        area=area_key,
        hazard=hazard_key,
        newer_alert_id=alert_id,
        referenced_ids=parsed.referenced_ids,
        new_msg_type=parsed.msg_type,
        who="replay" if source_tag == "historical" else "poller",
        now=ref_now,
    )

    fact_sheet = parsed.fact_sheet
    if extra_note:
        fact_sheet = f"{fact_sheet}\n{extra_note}" if fact_sheet else extra_note

    baseline = build_baseline_drafts_for_live(parsed)
    for lang_idx, language in enumerate(LANGUAGES):
        raw_text = drafts[lang_idx]
        ref_text = baseline[lang_idx]

        text, additions, report = finalize_message(
            draft_text=raw_text,
            language=language,
            source_instructions=parsed.source_instructions,
            contacts=parsed.contacts,
            expires_iso=parsed.expires_at,
            effective_iso=parsed.effective_at,
            headline=parsed.alert.warning_message,
            reference_text=ref_text,
        )

        reasons: List[str] = list(report.flags)
        if parsed.no_districts_named and "no districts named" not in reasons:
            reasons.append("no districts named")

        if parsed.district_list:
            d_ok, missing = check_districts_present(text, parsed.district_list)
            if not d_ok:
                reasons.append(f"Missing district(s): {', '.join(missing)}")

        expected_vu = format_valid_until(parsed.expires_at, language)
        body_for_digit_check = text.replace(expected_vu, "").strip() if expected_vu else text
        ref_for_digit_check = ref_text.replace(expected_vu, "").strip() if expected_vu else ref_text
        if not validate_draft(body_for_digit_check, ref_for_digit_check, lang_idx) and "missing number" not in " ".join(reasons):
            reasons.append("Check language and original numbers.")

        lang_fact_sheet = fact_sheet
        if additions:
            lang_fact_sheet = (
                f"{lang_fact_sheet}\ncode_added ({language}): {', '.join(additions)}"
                if lang_fact_sheet
                else f"code_added ({language}): {', '.join(additions)}"
            )

        conflict_reason = report.conflict_reason
        non_conflict_reasons = [r for r in reasons if r != conflict_reason]
        check_passed = len(non_conflict_reasons) == 0

        db.insert_draft(
            alert_id=alert_id,
            language=language,
            text=text,
            severity=parsed.alert.severity,
            urgency=parsed.urgency,
            expires_at=parsed.expires_at,
            check_passed=check_passed,
            check_reason="; ".join(non_conflict_reasons),
            source_conflict_reason=conflict_reason,
            msg_type=parsed.msg_type,
            who="replay" if source_tag == "historical" else "poller",
            now=ref_now,
            area=area_key,
            hazard=hazard_key,
            source_tag=source_tag,
            fact_sheet=lang_fact_sheet,
            draft_source=draft_sources[lang_idx],
            source_headline=parsed.alert.warning_message,
            source_instruction=parsed.alert.instruction,
            source_sender=parsed.alert.alert_source,
        )

    db.mark_alert_seen(alert_id, "ingested", now=ref_now)
    if paused:
        db.update_poller_state(
            status="paused",
            pause_reason=pause_reason,
            daily_token_budget=daily_token_budget,
        )
    return "ingested", superseded, paused, pause_reason


def _map_gate_reason(outcome: str) -> str:
    if outcome == "ingested":
        return "queued"
    if outcome == "skipped_expired":
        return "expired"
    if outcome.startswith("skipped_language"):
        return "language_not_allowed"
    if outcome.startswith("skipped_status"):
        return "status_not_actual"
    return outcome


def poll_once(
    *,
    db: QueueDB,
    cache: ETagCache,
    rss_url: str,
    user_agent: str,
    regions: Sequence[str],
    hazard_keywords: Sequence[str],
    allowed_languages: Sequence[str],
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
    region_suffixes: Optional[Dict[str, str]] = None,
    max_per_poll: int = 5,
    max_ambiguous_per_poll: int = 10,
    max_alert_age_hours: float = 48.0,
    daily_token_budget: int = 100000,
    timeout: int = 20,
    use_groq: bool = True,
    explain: bool = False,
    transport: Optional[TransportFn] = None,
    llm_fn: Optional[GenerateFn] = None,
    now: Optional[datetime] = None,
) -> PollSummary:
    """Execute one RSS poll cycle using ETag caching, filtering, gating, and budget guards."""
    ref_now = now or _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    local_now = ref_now.astimezone()
    print(
        f"[poller] Current time: {ref_now.isoformat(timespec='seconds')} "
        f"(local: {local_now.isoformat(timespec='seconds')})"
    )

    summary = PollSummary()
    counts: Counter[str] = Counter()

    def record(ident: str, decision: str, reason: str, title: str, age_hours: Optional[float] = None) -> None:
        counts[reason] += 1
        snippet = " ".join((title or "").split())[:85]
        age_str = f"age={age_hours:.1f}h" if age_hours is not None else "age=n/a"
        line = f"[explain] {ident or '-'} | {decision} | {reason} | {age_str} | {snippet}"
        summary.explain_lines.append(line)
        if explain:
            print(line)

    # Check budget before starting a live LLM poll.
    if use_groq and db.get_daily_tokens_used(now=ref_now) >= daily_token_budget:
        reason = f"Daily token budget reached ({db.get_daily_tokens_used(now=ref_now)}/{daily_token_budget})"
        summary.paused = True
        summary.pause_reason = reason
        db.update_poller_state(
            status="paused",
            pause_reason=reason,
            last_poll_at=ref_now.isoformat(timespec="seconds"),
            last_new_count=0,
            last_skipped_count=0,
            daily_token_budget=daily_token_budget,
        )
        return summary

    rss_result = cache.fetch(
        rss_url,
        user_agent=user_agent,
        timeout=timeout,
        transport=transport,
    )
    summary.from_cache = rss_result.from_cache
    if rss_result.from_cache and not explain:
        db.update_poller_state(
            status="live",
            pause_reason="",
            last_poll_at=ref_now.isoformat(timespec="seconds"),
            last_new_count=0,
            last_skipped_count=0,
            daily_token_budget=daily_token_budget,
        )
        return summary

    items = parse_rss_items(rss_result.body)
    ambiguous_downloads = 0
    candidates = []

    for item in items:
        age_hours = get_id_age_hours(item.identifier, ref_now) if item.identifier else None

        if not item.identifier:
            summary.skipped_count += 1
            record("-", "skip", "missing_identifier", item.title, age_hours)
            continue

        if db.is_alert_seen(item.identifier):
            summary.skipped_count += 1
            record(item.identifier, "skip", "seen", item.title, age_hours)
            continue

        # 5b: Skip items whose ID suffix does not match any configured region BEFORE downloading.
        if not matches_issuer_suffix(item.identifier, regions, region_suffixes):
            summary.skipped_count += 1
            record(item.identifier, "skip", "suffix_no_match", item.title, age_hours)
            continue

        # 5d: Skip items older than max_alert_age_hours before downloading.
        if max_alert_age_hours > 0 and age_hours is not None and age_hours > max_alert_age_hours:
            db.mark_alert_seen(item.identifier, "expired", now=ref_now)
            summary.skipped_count += 1
            record(item.identifier, "skip", "expired", item.title, age_hours)
            continue

        if not matches_hazard_filter(item.title, hazard_keywords):
            db.mark_alert_seen(item.identifier, "hazard_no_match", now=ref_now)
            summary.skipped_count += 1
            record(item.identifier, "skip", "hazard_no_match", item.title, age_hours)
            continue

        region_class = classify_headline_region(item.title, regions, region_districts)
        if region_class == "no_match":
            db.mark_alert_seen(item.identifier, "region_no_match", now=ref_now)
            summary.skipped_count += 1
            record(item.identifier, "skip", "region_no_match", item.title, age_hours)
            continue

        if region_class == "ambiguous":
            if ambiguous_downloads >= max_ambiguous_per_poll:
                summary.skipped_count += 1
                record(item.identifier, "skip", "over_max_per_poll", item.title, age_hours)
                continue
            ambiguous_downloads += 1

        try:
            xml_result = cache.fetch(
                item.link,
                user_agent=user_agent,
                timeout=timeout,
                transport=transport,
            )
        except FetchError as exc:
            print(f"[poller] XML fetch failed for {item.identifier}: {exc}")
            summary.error_count += 1
            record(item.identifier, "error", "fetch_error", item.title, age_hours)
            continue

        parsed = parse_cap_alert_bytes(
            xml_result.body,
            source_file=f"{item.identifier}.xml",
            allowed_languages=allowed_languages,
        )
        alert_id = parsed.alert.identifier or item.identifier
        if regions and not matches_xml_region(parsed, regions, region_districts):
            db.mark_alert_seen(alert_id, "region_no_match", now=ref_now)
            summary.skipped_count += 1
            record(item.identifier, "skip", "region_no_match", item.title, age_hours)
            continue

        allowed, skip_reason = gate_alert(
            parsed,
            allowed_languages=allowed_languages,
            now=ref_now,
            ignore_expiry=False,
        )
        if not allowed:
            db.mark_alert_seen(alert_id, skip_reason, now=ref_now)
            summary.skipped_count += 1
            record(item.identifier, "skip", _map_gate_reason(skip_reason), item.title, age_hours)
            continue

        ts_dt = extract_id_timestamp_utc(item.identifier)
        ts_val = ts_dt.timestamp() if ts_dt is not None else 0.0
        candidates.append((item, parsed, age_hours, ts_val))

    # Sort qualifying alerts: Cancel first, then severity (Extreme first), urgency, newest first.
    candidates.sort(
        key=lambda c: (
            0 if c[1].msg_type.strip().lower() == "cancel" else 1,
            SEVERITY_RANK.get(c[1].alert.severity.strip().lower(), 5),
            URGENCY_RANK.get(c[1].urgency.strip().lower(), 5),
            -c[3],
        )
    )

    budget_exhausted = False
    for idx, (item, parsed, age_hours, _ts) in enumerate(candidates):
        over_cap = idx >= max_per_poll
        can_use_model = use_groq and not over_cap and not budget_exhausted
        if can_use_model and db.get_daily_tokens_used(now=ref_now) >= daily_token_budget:
            budget_exhausted = True
            can_use_model = False

        extra_note = "" if can_use_model or not use_groq else "queued without model draft: budget/cap"
        outcome, superseded, paused, pause_reason = _insert_parsed_alert(
            parsed,
            db=db,
            source_tag="live",
            daily_token_budget=daily_token_budget,
            use_groq=can_use_model,
            llm_fn=llm_fn,
            extra_note=extra_note,
            now=ref_now,
        )
        summary.superseded_count += superseded
        summary.new_count += 1

        if paused:
            budget_exhausted = True
            summary.paused = True
            summary.pause_reason = pause_reason

        if extra_note:
            record(item.identifier, "queue", "queued_template", item.title, age_hours)
        else:
            record(item.identifier, "queue", "queued", item.title, age_hours)

    summary.reason_counts = dict(counts)
    if explain:
        print("[explain] Summary counts by reason:")
        for key in sorted(summary.reason_counts):
            print(f"  {key}: {summary.reason_counts[key]}")

    status = "paused" if summary.paused else "live"
    db.update_poller_state(
        status=status,
        pause_reason=summary.pause_reason,
        last_poll_at=ref_now.isoformat(timespec="seconds"),
        last_new_count=summary.new_count,
        last_skipped_count=summary.skipped_count,
        daily_token_budget=daily_token_budget,
    )
    return summary


def replay_dir(
    replay_path: str | Path,
    *,
    db: QueueDB,
    allowed_languages: Sequence[str],
    delay_seconds: float = 10.0,
    daily_token_budget: int = 100000,
    use_groq: bool = False,
    llm_fn: Optional[GenerateFn] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> PollSummary:
    """Replay saved CAP XML files as if live, ignoring expiry and labeling them 'historical'."""
    directory = Path(replay_path)
    xml_files = sorted(directory.glob("*.xml"))
    if not xml_files:
        raise FileNotFoundError(f"No XML files found in {directory}")

    summary = PollSummary()
    db.update_poller_state(
        status="replay",
        pause_reason="",
        daily_token_budget=daily_token_budget,
    )

    for idx, xml_file in enumerate(xml_files):
        now = _utc_now()
        xml_bytes = xml_file.read_bytes()
        parsed_preview = parse_cap_alert_bytes(
            xml_bytes,
            source_file=xml_file.name,
            allowed_languages=allowed_languages,
        )
        ident = parsed_preview.alert.identifier or xml_file.stem
        if db.is_alert_seen(ident):
            print(f"[replay] ({idx + 1}/{len(xml_files)}) SKIP seen {ident} ({xml_file.name})")
            summary.skipped_count += 1
            continue

        outcome, superseded, paused, pause_reason = ingest_xml_bytes(
            xml_bytes,
            db=db,
            source_file=xml_file.name,
            allowed_languages=allowed_languages,
            source_tag="historical",
            ignore_expiry=True,
            daily_token_budget=daily_token_budget,
            use_groq=use_groq,
            llm_fn=llm_fn,
            now=now,
        )
        summary.superseded_count += superseded
        if outcome == "ingested":
            summary.new_count += 1
            print(
                f"[replay] ({idx + 1}/{len(xml_files)}) INGESTED historical {ident} "
                f"({parsed_preview.alert.disaster_type}, superseded={superseded})"
            )
        elif outcome == "paused":
            summary.paused = True
            summary.pause_reason = pause_reason
            print(f"[replay] PAUSED: {pause_reason}")
            break
        else:
            summary.skipped_count += 1
            print(f"[replay] ({idx + 1}/{len(xml_files)}) SKIPPED {ident}: {outcome}")

        db.update_poller_state(
            status="paused" if summary.paused else "replay",
            pause_reason=summary.pause_reason,
            last_poll_at=now.isoformat(timespec="seconds"),
            last_new_count=summary.new_count,
            last_skipped_count=summary.skipped_count,
            daily_token_budget=daily_token_budget,
        )
        if paused:
            summary.paused = True
            summary.pause_reason = pause_reason
            print(f"[replay] PAUSED: {pause_reason}")
            break
        if delay_seconds > 0 and idx < len(xml_files) - 1:
            sleep_fn(delay_seconds)

    if not summary.paused:
        db.update_poller_state(
            status="replay",
            pause_reason="",
            last_poll_at=_utc_now().isoformat(timespec="seconds"),
            last_new_count=summary.new_count,
            last_skipped_count=summary.skipped_count,
            daily_token_budget=daily_token_budget,
        )
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    cfg = load_config()
    parser = argparse.ArgumentParser(description="AlertEasy live RSS poller and historical replay runner.")
    parser.add_argument("--interval", type=int, default=int(cfg["poll_interval_seconds"]), help="Poll interval in seconds.")
    parser.add_argument("--region", type=str, default=",".join(cfg["regions"]), help="Comma-separated region filter.")
    parser.add_argument("--max-per-poll", type=int, default=int(cfg["max_per_poll"]), help="Max new alerts per poll.")
    parser.add_argument("--max-ambiguous-per-poll", type=int, default=int(cfg.get("max_ambiguous_per_poll", 10)), help="Max XML downloads for no-place-name headlines per poll.")
    parser.add_argument("--max-alert-age-hours", type=float, default=float(cfg.get("max_alert_age_hours", 48)), help="Skip alerts older than N hours (by ID timestamp) before downloading.")
    parser.add_argument("--daily-token-budget", type=int, default=int(cfg["daily_token_budget"]), help="Daily LLM token budget.")
    parser.add_argument("--replay", type=str, default="", help="Replay saved CAP XML files from directory.")
    parser.add_argument("--delay", type=float, default=10.0, help="Delay in seconds between replayed alerts.")
    parser.add_argument("--once", action="store_true", help="Run a single live poll cycle and exit.")
    parser.add_argument("--explain", action="store_true", help="Print per-item decision, reason, and summary counts.")
    parser.add_argument("--no-groq", action="store_true", help="Use baseline rewriter instead of live Groq API.")
    parser.add_argument("--use-groq", action="store_true", help="Use Groq LLM during --replay mode.")
    parser.add_argument("--db", type=str, default=str(DEFAULT_DB_PATH), help="Path to SQLite queue database.")
    args = parser.parse_args(argv)

    db = QueueDB(args.db)
    allowed_languages = cfg["allowed_languages"]

    if args.replay:
        summary = replay_dir(
            args.replay,
            db=db,
            allowed_languages=allowed_languages,
            delay_seconds=args.delay,
            daily_token_budget=args.daily_token_budget,
            use_groq=bool(args.use_groq and not args.no_groq),
        )
        print(
            f"[replay] Done. new={summary.new_count}, skipped={summary.skipped_count}, "
            f"superseded={summary.superseded_count}, paused={summary.paused}"
        )
        return 0

    regions = [r.strip() for r in args.region.split(",") if r.strip()]
    cache = ETagCache(DEFAULT_CACHE_DIR)
    stop = {"flag": False}

    def _handle_signal(_sig, _frame):
        stop["flag"] = True

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    backoff = int(cfg["backoff_base_seconds"])
    backoff_max = int(cfg["backoff_max_seconds"])
    use_groq = not args.no_groq

    while not stop["flag"]:
        try:
            summary = poll_once(
                db=db,
                cache=cache,
                rss_url=cfg["rss_url"],
                user_agent=cfg["user_agent"],
                regions=regions,
                hazard_keywords=cfg["hazard_keywords"],
                allowed_languages=allowed_languages,
                region_districts=cfg.get("region_districts"),
                region_suffixes=cfg.get("region_suffixes"),
                max_per_poll=args.max_per_poll,
                max_ambiguous_per_poll=args.max_ambiguous_per_poll,
                max_alert_age_hours=args.max_alert_age_hours,
                daily_token_budget=args.daily_token_budget,
                timeout=int(cfg["http_timeout_seconds"]),
                use_groq=use_groq,
                explain=args.explain,
            )
            backoff = int(cfg["backoff_base_seconds"])
            print(
                f"[poller] cache={summary.from_cache} new={summary.new_count} "
                f"skipped={summary.skipped_count} superseded={summary.superseded_count} "
                f"errors={summary.error_count} paused={summary.paused}"
            )
            if summary.paused:
                print(f"[poller] Stopping cleanly: {summary.pause_reason}")
                return 0
        except FetchError as exc:
            print(f"[poller] Network error: {exc}. Backing off for {backoff}s.")
            db.update_poller_state(
                status="paused",
                pause_reason=f"Network backoff ({backoff}s): {exc}",
                last_poll_at=_utc_now().isoformat(timespec="seconds"),
            )
            if args.once:
                return 1
            time.sleep(backoff)
            backoff = min(backoff * 2, backoff_max)
            continue

        if args.once:
            break
        for _ in range(max(1, args.interval)):
            if stop["flag"]:
                break
            time.sleep(1)

    return 0


if __name__ == "__main__":
    sys.exit(main())
