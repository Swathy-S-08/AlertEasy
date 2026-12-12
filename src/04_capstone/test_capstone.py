import importlib.util
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

_spec = importlib.util.spec_from_file_location(
    "capstone_task",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py")),
)
_task = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_task)

CapstoneResult = _task.CapstoneResult
run_capstone_agent = _task.run_capstone_agent


def test_capstone_cited_answer():
    responses = iter([
        "SEARCH: PTO",
        "SEARCH: remote stipend",
        "ANSWER: Employees receive 20 PTO days [leave_policy_0] and a $1,200 stipend [remote_work_0]. [invented_source]",
    ])
    res = run_capstone_agent(
        "What is the PTO policy and the remote stipend?",
        _fake_search_with_ids,
        lambda _prompt: next(responses),
        max_steps=4,
    )
    assert isinstance(res, CapstoneResult)
    assert res.grounded is True
    assert res.citations == ["leave_policy_0", "remote_work_0"]
    assert res.steps_used >= 1


def test_capstone_insufficient_context_refusal():
    res = run_capstone_agent(
        "What is the policy for Mars moon base gravity boots?",
        _fake_search_with_ids,
        lambda _prompt: "INSUFFICIENT_CONTEXT",
        max_steps=3,
    )
    assert res.grounded is False
    assert res.citations == []


def _fake_search_with_ids(query, _top_k):
    if "remote" in query.lower() or "stipend" in query.lower():
        return [{"id": "remote_work_0", "text": "Remote workers receive a $1,200 stipend."}]
    return [{"id": "leave_policy_0", "text": "Full-time employees receive 20 PTO days."}]
