from dataclasses import dataclass
from typing import Callable, List, Tuple


@dataclass
class RetrievalDiagnostic:
    question: str
    top_score: float
    retrieved_chunks: List[str]
    needs_agent: bool
    reason: str


def diagnose_single_pass(
    question: str,
    scored_search_fn: Callable[[str, int], List[Tuple[str, float]]],
    min_score: float = 0.72,
    top_k: int = 3,
) -> RetrievalDiagnostic:
    """Inspect single-pass retrieval results and flag queries that need an agent loop."""
    results = scored_search_fn(question, top_k)
    if not results:
        return RetrievalDiagnostic(
            question=question,
            top_score=0.0,
            retrieved_chunks=[],
            needs_agent=True,
            reason="no_results",
        )

    chunks = [text for text, _score in results]
    top_score = max(score for _text, score in results)

    if top_score < min_score:
        return RetrievalDiagnostic(
            question=question,
            top_score=top_score,
            retrieved_chunks=chunks,
            needs_agent=True,
            reason="low_similarity",
        )

    if (" and " in question.lower()) or (question.count("?") > 1):
        return RetrievalDiagnostic(
            question=question,
            top_score=top_score,
            retrieved_chunks=chunks,
            needs_agent=True,
            reason="multi_hop",
        )

    return RetrievalDiagnostic(
        question=question,
        top_score=top_score,
        retrieved_chunks=chunks,
        needs_agent=False,
        reason="single_pass_ok",
    )
