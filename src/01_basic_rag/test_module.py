import importlib.util
import os

_TASK_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py"))
_SPEC = importlib.util.spec_from_file_location("mod_01_basic_rag_task", _TASK_PATH)
_TASK = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_TASK)
from src.common.vector_store import HandbookVectorStore

answer_basic_rag = _TASK.answer_basic_rag
chunk_text = _TASK.chunk_text


def test_chunk_text_overlap_and_non_empty():
    sample = "A" * 250 + " " + "B" * 250
    chunks = chunk_text(sample, chunk_size=200, overlap=40)
    assert len(chunks) >= 2
    assert all(len(c) <= 200 for c in chunks)
    assert all(len(c) > 0 for c in chunks)


def test_answer_basic_rag_uses_context():
    store = HandbookVectorStore(embedding_fn=_fake_embeddings)
    store.add_doc("leave_policy_0", "Full-time employees receive 20 PTO days per year.")
    answer = answer_basic_rag(
        "How many PTO days do employees get?",
        store.search_texts,
        lambda _prompt: "Full-time employees receive 20 PTO days per year.",
        top_k=2,
    )
    assert "20" in answer


def _fake_embeddings(texts):
    return [
        [1.0, 0.0] if any(word in text.lower() for word in ("pto", "leave")) else [0.0, 1.0]
        for text in texts
    ]
