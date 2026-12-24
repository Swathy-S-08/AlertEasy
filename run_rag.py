"""CLI runner for AlertEasy RAG and agentic RAG over data/alerts/."""

import argparse
from dataclasses import asdict
from pathlib import Path

from src.agentic_rag import (
    answer_basic_rag,
    diagnose_single_pass,
    rewrite_alert_agentic,
    run_agentic_rag,
)
from src.alerts import LANGUAGES, load_alerts, rewrite_alert
from src.llm import ask_groq
from src.vector_store import AlertVectorStore

ROOT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run AlertEasy RAG and agentic RAG over CAP disaster alerts."
    )
    parser.add_argument(
        "question",
        nargs="?",
        default="",
        help="Question to answer from the disaster alerts (unused with --mode rewrite)",
    )
    parser.add_argument(
        "--mode",
        choices=("basic", "diagnose", "agentic", "rewrite"),
        default="agentic",
    )
    parser.add_argument("--alert", type=int, default=1, help="Alert number (1-10) for --mode rewrite")
    parser.add_argument("--lang", choices=LANGUAGES, default="English", help="Target language for rewrite")
    args = parser.parse_args()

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
        raise SystemExit("Provide a question or use --mode rewrite.")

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
