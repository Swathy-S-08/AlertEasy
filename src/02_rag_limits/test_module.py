import importlib.util
import os

_TASK_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py"))
_SPEC = importlib.util.spec_from_file_location("mod_02_rag_limits_task", _TASK_PATH)
_TASK = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_TASK)
RetrievalDiagnostic = _TASK.RetrievalDiagnostic
diagnose_single_pass = _TASK.diagnose_single_pass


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
