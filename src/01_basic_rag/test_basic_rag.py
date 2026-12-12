import importlib.util
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.common.vector_store import HandbookVectorStore

_spec = importlib.util.spec_from_file_location(
    "basic_rag_task",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "task.py")),
)
_task = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_task)

answer_basic_rag = _task.answer_basic_rag
chunk_text = _task.chunk_text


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


def test_store_uses_custom_embedding_function():
    def fake_embed_texts(texts):
        return [[1.0, 0.0] if "pto" in text.lower() else [0.0, 1.0] for text in texts]

    store = HandbookVectorStore(embedding_fn=fake_embed_texts)
    store.add_doc("leave_policy_0", "PTO and leave")
    store.add_doc("remote_work_0", "Remote stipend")

    results = store.search_scored("PTO", top_k=1)

    assert results[0][2] == "leave_policy_0"


def _fake_embeddings(texts):
    return [
        [1.0, 0.0] if any(word in text.lower() for word in ("pto", "leave")) else [0.0, 1.0]
        for text in texts
    ]
