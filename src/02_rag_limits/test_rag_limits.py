import importlib.util
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

_spec = importlib.util.spec_from_file_location(
    "rag_limits_task",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py")),
)
_task = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_task)

RetrievalDiagnostic = _task.RetrievalDiagnostic
diagnose_single_pass = _task.diagnose_single_pass


def test_no_results_flagged():
    diag = diagnose_single_pass("Unknown topic?", lambda q, k: [], min_score=0.7)
    assert isinstance(diag, RetrievalDiagnostic)
    assert diag.needs_agent is True
    assert diag.reason == "no_results"


def test_low_similarity_flagged():
    diag = diagnose_single_pass("What is PTO?", lambda q, k: [("Some doc", 0.35)], min_score=0.7)
    assert diag.needs_agent is True
    assert diag.reason == "low_similarity"


def test_multi_hop_flagged():
    diag = diagnose_single_pass(
        "What is the PTO policy and what is the remote stipend?",
        lambda q, k: [("Doc 1", 0.90)],
        min_score=0.7,
    )
    assert diag.needs_agent is True
    assert diag.reason == "multi_hop"


def test_single_pass_ok():
    diag = diagnose_single_pass(
        "What is the PTO policy?",
        lambda q, k: [("20 PTO days", 0.88)],
        min_score=0.7,
    )
    assert diag.needs_agent is False
    assert diag.reason == "single_pass_ok"
