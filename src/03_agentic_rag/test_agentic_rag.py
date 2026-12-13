import importlib.util
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

_spec = importlib.util.spec_from_file_location(
    "agentic_rag_task",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py")),
)
_task = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_task)

run_agentic_rag = _task.run_agentic_rag


def test_agentic_rag_multi_hop_question():
    responses = iter([
        "SEARCH: PTO days",
        "SEARCH: remote stipend",
        "ANSWER: Employees receive 20 PTO days and a $1,200 remote-work stipend.",
    ])
    answer = run_agentic_rag(
        "How many PTO days do employees get and what is the annual remote work stipend?",
        _fake_search,
        lambda _prompt: next(responses),
        max_steps=4,
    )
    assert "20" in answer
    assert "1,200" in answer


def _fake_search(query, _top_k):
    if "remote" in query.lower() or "stipend" in query.lower():
        return ["Remote-eligible employees receive a $1,200 annual stipend."]
    return ["Full-time employees receive 20 PTO days per year."]
