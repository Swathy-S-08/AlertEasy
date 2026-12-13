import argparse
import importlib.util
from dataclasses import asdict
from pathlib import Path

from src.common.helper import ask_groq
from src.common.vector_store import HandbookVectorStore


ROOT = Path(__file__).resolve().parent


def _load_task(directory: str):
    task_path = ROOT / "src" / directory / "task.py"
    spec = importlib.util.spec_from_file_location(f"{directory.replace('/', '_')}_task", task_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load task module: {task_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description="Run handbook RAG and agentic RAG examples.")
    parser.add_argument("question", help="Question to answer from the employee handbook")
    parser.add_argument(
        "--mode",
        choices=("basic", "diagnose", "agentic", "capstone"),
        default="basic",
    )
    args = parser.parse_args()

    store = HandbookVectorStore(persist_directory=str(ROOT / ".chroma"))
    store.load_handbook_dir(str(ROOT / "data" / "handbook"))

    if args.mode == "basic":
        task = _load_task("01_basic_rag")
        print(task.answer_basic_rag(args.question, store.search_texts, ask_groq))
        return

    if args.mode == "diagnose":
        limits_task = _load_task("02_rag_limits")
        diagnostic = limits_task.diagnose_single_pass(
            args.question,
            lambda query, top_k: [
                (text, score)
                for text, score, _doc_id in store.search_scored(query, top_k)
            ],
        )
        print(f"Retrieval: {asdict(diagnostic)}")
        if not diagnostic.needs_agent:
            basic_task = _load_task("01_basic_rag")
            print(basic_task.answer_basic_rag(args.question, store.search_texts, ask_groq))
            return
        args.mode = "agentic"

    if args.mode == "agentic":
        task = _load_task("03_agentic_rag")
        print(task.run_agentic_rag(args.question, store.search_texts, ask_groq))
        return

    task = _load_task("04_capstone")
    result = task.run_capstone_agent(args.question, store.search_with_ids, ask_groq)
    print(result.answer)
    print(f"Grounded: {result.grounded}; steps used: {result.steps_used}")
    if result.citations:
        print(f"Citations: {', '.join(result.citations)}")


if __name__ == "__main__":
    main()