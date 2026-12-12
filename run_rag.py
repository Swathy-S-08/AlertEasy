from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from src.alerteasy.facts import parse_alert, save_json
from src.alerteasy.pipeline import translate_and_verify
from src.alerteasy.language_config import target_languages
from src.common.helper import DEFAULT_MODEL, GroqCallError, ask_groq
from src.common.vector_store import HandbookVectorStore

ROOT = Path(__file__).resolve().parent


def build_store(reset: bool = False) -> HandbookVectorStore:
    persist = ROOT / ".chroma"
    if reset and persist.exists():
        shutil.rmtree(persist)
    store = HandbookVectorStore(persist_directory=str(persist), collection_name="alerteasy_glossary_v2")
    store.load_glossary_dir(str(ROOT / "data" / "glossary"))
    return store


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate and verify short CAP alert messages for human review.")
    parser.add_argument("--alert", help="CAP XML file name, for example alert_01.xml; default processes all local alerts")
    parser.add_argument("--demo", action="store_true", help="Allow historical alerts for demonstration only")
    parser.add_argument("--skip-alert", action="append", default=[], help="Skip a local alert filename; may be repeated")
    parser.add_argument("--live", action="store_true", help="Fetch this identifier from Sachet using ETag caching")
    parser.add_argument("--rebuild-index", action="store_true", help="Delete and rebuild the glossary Chroma index")
    parser.add_argument("--max-calls", type=int, default=5, help="Maximum Groq calls for this run (default: 5)")
    parser.add_argument("--backtranslate", action="store_true", help="Run one cached back-translation check per generated language")
    args = parser.parse_args()
    store = build_store(reset=args.rebuild_index)
    if args.max_calls < 1:
        parser.error("--max-calls must be at least 1")
    call_state = {"calls": 0, "tokens": 0, "quota_stop": None}
    token_log = ROOT / "outputs" / "debug" / "token_usage.jsonl"
    token_log.parent.mkdir(parents=True, exist_ok=True)

    def metered_groq(prompt: str):
        if call_state["quota_stop"]:
            raise GroqCallError(f"Groq model {DEFAULT_MODEL} stopped after {call_state['quota_stop']}", terminal=True, limit_type="daily token limit (TPD)")
        if call_state["calls"] >= args.max_calls:
            raise GroqCallError(f"Groq model {DEFAULT_MODEL}: --max-calls={args.max_calls} reached.", terminal=True)
        call_state["calls"] += 1
        try:
            response = ask_groq(prompt)
            usage = response.usage or {}
            used = int(usage.get("total_tokens", 0) or 0)
            call_state["tokens"] += used
            retries = len(response.api_errors)
            call_state["calls"] += retries
            entry = {"model": DEFAULT_MODEL, "call": call_state["calls"], "request_attempts": retries + 1, "tokens": used, "running_total_tokens": call_state["tokens"], "usage": usage, "error": None}
            token_log.open("a", encoding="utf-8").write(json.dumps(entry, ensure_ascii=False) + "\n")
            return response
        except Exception as exc:
            usage = getattr(exc, "usage", None) or {}
            errors = getattr(exc, "api_errors", [])
            call_state["calls"] += max(0, len(errors) - 1)
            used = int(usage.get("total_tokens", 0) or 0)
            call_state["tokens"] += used
            entry = {"model": DEFAULT_MODEL, "call": call_state["calls"], "request_attempts": max(1, len(errors)), "tokens": used, "running_total_tokens": call_state["tokens"], "usage": usage, "error": str(exc)}
            token_log.open("a", encoding="utf-8").write(json.dumps(entry, ensure_ascii=False) + "\n")
            if getattr(exc, "limit_type", None) == "daily token limit (TPD)":
                call_state["quota_stop"] = str(exc)
            raise
    files = [ROOT / "data" / "alerts" / args.alert] if args.alert else sorted((ROOT / "data" / "alerts").glob("*.xml"))
    if args.skip_alert and not args.alert:
        skipped = set(args.skip_alert)
        files = [path for path in files if path.name not in skipped]
    if args.live:
        if not args.alert:
            parser.error("--live requires --alert so live fetching is never the default")
        from src.alerteasy.live_fetch import fetch_xml
        local_fact = parse_alert(files[0], demo_mode=True)
        files = [fetch_xml(local_fact.fields["identifier"], ROOT / ".cache" / "live_alerts")]
    out_dir = ROOT / "outputs"
    out_dir.mkdir(exist_ok=True)
    for path in files:
        if not path.exists():
            raise FileNotFoundError(path)
        fact = parse_alert(path, now=datetime.now(timezone.utc), demo_mode=args.demo)
        blocked = fact.fields["status"] != "Actual" or ("Historical alert" in " ".join(fact.flags) and not args.demo)
        if blocked:
            blocked_error = "Historical or non-Actual alert is blocked outside demo mode."
            langs = target_languages()
            generated = {"messages": {lang: "" for lang in langs}, "generation": {lang: {"generation_failed": True, "error": blocked_error, "attempts": 0} for lang in langs}, "check_results": {"needs_human_attention": True, "generation_errors": {"eligibility": blocked_error}}, "scores": {}}
        else:
            try:
                generated = translate_and_verify(fact, store.search_texts, metered_groq, max_retries=1, search_with_ids_fn=store.search_with_ids, do_backtranslate=args.backtranslate)
            except Exception as exc:
                failure = f"{type(exc).__name__}: {exc}"
                langs = target_languages()
                generated = {"messages": {lang: "" for lang in langs}, "generation": {lang: {"generation_failed": True, "error": failure, "attempts": 0} for lang in langs}, "check_results": {"needs_human_attention": True, "generation_errors": {"generation": failure}}, "scores": {}}
                fact.flags.append(f"Message generation unavailable: {type(exc).__name__}. Configure GROQ_API_KEY and rerun.")
        review_status = "blocked" if blocked else "pending_review"
        if generated["check_results"].get("needs_human_attention"):
            review_status = "needs_human_attention"
        target = out_dir / f"{path.stem}.json"
        save_json(fact, generated["messages"], generated["check_results"], generated["scores"], review_status, target, generated.get("generation"))
        print(json.dumps({"alert": path.name, "output": str(target.relative_to(ROOT)), "review_status": review_status, "flags": fact.flags, "model": DEFAULT_MODEL, "model_calls": call_state["calls"], "tokens_used": call_state["tokens"], "generation_errors": generated["check_results"].get("generation_errors", {})}, ensure_ascii=False))


if __name__ == "__main__":
    main()
