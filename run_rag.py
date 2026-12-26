"""CLI runner for AlertEasy RAG, agentic RAG, and offline queue fidelity audit."""

import argparse
import csv
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List

from src.agentic_rag import (
    answer_basic_rag,
    diagnose_single_pass,
    rewrite_alert_agentic,
    run_agentic_rag,
)
from src.alerts import LANGUAGES, load_alerts, rewrite_alert
from src.fidelity import (
    check_message_fidelity,
    extract_contacts,
    extract_source_instructions,
)
from src.llm import ask_groq
from src.queue_db import QueueDB
from src.vector_store import AlertVectorStore

ROOT = Path(__file__).resolve().parent


def _load_source_lookup() -> Dict[str, Dict[str, str]]:
    """Build a lookup of alert_id -> {headline, instruction, description} from saved XMLs."""
    lookup: Dict[str, Dict[str, str]] = {}
    for folder in (ROOT / "data" / "alerts", ROOT / "tests" / "fixtures"):
        if not folder.exists():
            continue
        for alert in load_alerts(folder) if list(folder.glob("*.xml")) else []:
            lookup[alert.identifier] = {
                "headline": alert.warning_message,
                "instruction": alert.instruction,
                "description": alert.description,
            }
    return lookup


def run_audit(db_paths: List[Path], *, apply_flags: bool = False, csv_out: Path = ROOT / "audit_report.csv") -> List[Dict[str, object]]:
    """Audit all messages in `db_paths` deterministically without any model call."""
    lookup = _load_source_lookup()
    rows_out: List[Dict[str, object]] = []
    flagged_existing: List[Dict[str, object]] = []

    for db_path in db_paths:
        if not db_path.exists():
            continue
        db = QueueDB(db_path)
        for msg in db.get_messages():
            aid = str(msg["alert_id"])
            src = lookup.get(aid, {})
            headline = str(msg.get("source_headline") or src.get("headline") or "")
            instruction = str(msg.get("source_instruction") or src.get("instruction") or "")
            description = str(src.get("description") or "")

            src_instructions = extract_source_instructions(
                instruction=instruction,
                description=description,
                headline=headline,
            )
            contacts = extract_contacts(
                headline=headline,
                description=description,
                instruction=instruction,
            )
            report = check_message_fidelity(
                draft_text=str(msg["text"]),
                language=str(msg["language"]),
                source_instructions=src_instructions,
                contacts=contacts,
                expires_iso=str(msg.get("expires_at") or ""),
                headline=headline,
            )

            row = {
                "db": db_path.name,
                "id": msg["id"],
                "alert_id": aid,
                "language": msg["language"],
                "version": msg["version"],
                "status": msg["status"],
                "draft_source": msg.get("draft_source", ""),
                "instruction_ok": report.instruction_ok,
                "extra_instruction": ",".join(report.extra_instruction) or "-",
                "contacts_ok": report.contacts_ok,
                "valid_until_ok": report.valid_until_ok,
                "numbers_ok": report.numbers_ok,
                "flags": "; ".join(report.flags) or "-",
                "existing_flag_reason": msg.get("flag_reason") or "-",
            }
            rows_out.append(row)

            if msg["status"] == "flagged":
                flagged_existing.append(row)

            if apply_flags and report.flags and msg["status"] not in ("expired", "superseded"):
                reason_str = "; ".join(report.flags)
                if report.conflict_reason:
                    db.insert_draft if False else None
                with db._connect() as conn:
                    conn.execute(
                        "UPDATE messages SET status = 'flagged', flag_source = 'checker', flag_reason = ? WHERE id = ?",
                        (reason_str, msg["id"]),
                    )
                    db._log_transition(
                        conn,
                        int(msg["id"]),
                        str(msg["status"]),
                        "flagged",
                        "audit",
                        reason_str,
                        db.get_message(int(msg["id"]))["updated_at"],
                    )

    with csv_out.open("w", newline="", encoding="utf-8") as fh:
        fieldnames = [
            "db", "id", "alert_id", "language", "version", "status", "draft_source",
            "instruction_ok", "extra_instruction", "contacts_ok", "valid_until_ok",
            "numbers_ok", "flags", "existing_flag_reason",
        ]
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows_out)

    print(
        f"{'DB':<15} {'Alert ID':<24} {'Lang':<8} {'InstOK':<7} {'ExtraInst':<22} "
        f"{'ContOK':<7} {'ValidOK':<8} {'NumOK':<6} Flags"
    )
    print("-" * 120)
    for r in rows_out:
        print(
            f"{str(r['db']):<15} {str(r['alert_id']):<24} {str(r['language']):<8} "
            f"{str(r['instruction_ok']):<7} {str(r['extra_instruction'])[:21]:<22} "
            f"{str(r['contacts_ok']):<7} {str(r['valid_until_ok']):<8} {str(r['numbers_ok']):<6} {r['flags']}"
        )

    print(f"\nCurrently flagged messages ({len(flagged_existing)}):")
    for f in flagged_existing:
        print(f"  [{f['db']}] {f['alert_id']} ({f['language']} v{f['version']}): {f['existing_flag_reason']}")
    print(f"\nWrote {len(rows_out)} audit rows to {csv_out}")
    return rows_out


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run AlertEasy RAG, agentic RAG, or offline fidelity audit."
    )
    parser.add_argument(
        "question",
        nargs="?",
        default="",
        help="Question to answer from the disaster alerts (unused with --mode rewrite or --audit)",
    )
    parser.add_argument(
        "--mode",
        choices=("basic", "diagnose", "agentic", "rewrite"),
        default="agentic",
    )
    parser.add_argument("--alert", type=int, default=1, help="Alert number (1-10) for --mode rewrite")
    parser.add_argument("--lang", choices=LANGUAGES, default="English", help="Target language for rewrite")
    parser.add_argument("--audit", action="store_true", help="Run offline deterministic fidelity audit on queue DB(s)")
    parser.add_argument("--apply", action="store_true", help="Write audit failures back as flags (with --audit)")
    parser.add_argument("--db", action="append", default=[], help="SQLite DB path(s) for --audit")
    args = parser.parse_args()

    if args.audit:
        if args.db:
            dbs = [Path(p) for p in args.db]
        else:
            dbs = sorted((ROOT / ".alert_easy").glob("*.db"))
        run_audit(dbs, apply_flags=args.apply)
        return

    alerts_dir = ROOT / "data" / "alerts"
    store = AlertVectorStore(persist_directory=str(ROOT / ".alert_easy" / "chroma"))
    store.load_alerts_dir(alerts_dir)

    if args.mode == "rewrite":
        alerts = load_alerts(alerts_dir)
        idx = args.alert - 1
        if not (0 <= idx < len(alerts)):
            raise SystemExit(f"--alert must be between 1 and {len(alerts)}")
        alert = alerts[idx]
        lang_idx = LANGUAGES.index(args.lang)
        ref = rewrite_alert(alert)[1][lang_idx]
        result = rewrite_alert_agentic(
            alert=alert,
            language=args.lang,
            search_with_ids_fn=store.search_with_ids,
            ask_llm_fn=ask_groq,
            reference_draft=ref,
        )
        print(result.answer)
        print(f"Grounded: {result.grounded}; steps used: {result.steps_used}")
        if result.citations:
            print(f"Citations: {', '.join(result.citations)}")
        return

    if not args.question:
        raise SystemExit("Provide a question or use --mode rewrite / --audit.")

    if args.mode == "basic":
        print(answer_basic_rag(args.question, store.search_texts, ask_groq))
        return

    if args.mode == "diagnose":
        diagnostic = diagnose_single_pass(
            args.question,
            lambda query, top_k: [
                (text, score) for text, score, _doc_id in store.search_scored(query, top_k)
            ],
        )
        print(f"Retrieval: {asdict(diagnostic)}")
        if not diagnostic.needs_agent:
            print(answer_basic_rag(args.question, store.search_texts, ask_groq))
            return

    result = run_agentic_rag(args.question, store.search_with_ids, ask_groq)
    print(result.answer)
    print(f"Grounded: {result.grounded}; steps used: {result.steps_used}")
    if result.citations:
        print(f"Citations: {', '.join(result.citations)}")


if __name__ == "__main__":
    main()
