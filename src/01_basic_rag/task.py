from typing import Callable, List


def chunk_text(text: str, chunk_size: int = 300, overlap: int = 50) -> List[str]:
    """Split `text` into overlapping character windows."""
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk_size")
    chunks: List[str] = []
    step = chunk_size - overlap
    for start in range(0, len(text), step):
        piece = text[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
    return chunks


def answer_basic_rag(
    question: str,
    search_fn: Callable[[str, int], List[str]],
    ask_llm_fn: Callable[[str], str],
    top_k: int = 3,
) -> str:
    """Retrieve top-k chunks and prompt the LLM to answer using only that context."""
    chunks = search_fn(question, top_k)
    context = "\n\n---\n\n".join(chunks) if chunks else "No context found."
    prompt = (
        "Answer the question using ONLY the context below.\n"
        "If the context does not contain the answer, say 'I do not know.'\n\n"
        f"Context:\n{context}\n\n"
        f"Question: {question}\n"
        "Answer:"
    )
    return ask_llm_fn(prompt).strip()
