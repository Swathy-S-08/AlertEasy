"""Basic and agentic RAG pipelines over CAP disaster alerts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, List, Set, Tuple

from src.alerts import Alert, LANGUAGES, validate_draft

SearchTextsFn = Callable[[str, int], List[str]]
ScoredSearchFn = Callable[[str, int], List[Tuple[str, float]]]
SearchWithIdsFn = Callable[[str, int], List[Tuple[str, str]]]
AskLlmFn = Callable[[str], str]

INSUFFICIENT_EVIDENCE = "I do not have enough information in the disaster alerts to answer that."


@dataclass
class RetrievalDiagnostic:
    question: str
    top_score: float
    retrieved_chunks: List[str]
    needs_agent: bool
    reason: str


@dataclass
class AgenticResult:
    answer: str
    grounded: bool
    steps_used: int
    citations: List[str] = field(default_factory=list)
    search_queries: List[str] = field(default_factory=list)


def answer_basic_rag(
    question: str,
    search_fn: SearchTextsFn,
    ask_llm_fn: AskLlmFn,
    top_k: int = 3,
) -> str:
    """Retrieve top-k alert chunks and answer using only that context."""
    chunks = search_fn(question, top_k)
    context = "\n\n---\n\n".join(chunks) if chunks else "No context found."
    prompt = (
        "Answer the question about the official disaster alerts using ONLY the context below.\n"
        "Preserve all instructions, locations, times, and numbers accurately.\n"
        f"If the context does not contain the answer, say '{INSUFFICIENT_EVIDENCE}'\n\n"
        f"Context:\n{context}\n\n"
        f"Question: {question}\n"
        "Answer:"
    )
    return ask_llm_fn(prompt).strip()


def diagnose_single_pass(
    question: str,
    scored_search_fn: ScoredSearchFn,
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


def _base_alert_id(doc_id: str) -> str:
    return doc_id.split("__", 1)[0]


def _format_evidence(hits: List[Tuple[str, str]]) -> str:
    if not hits:
        return "No relevant alerts retrieved yet."
    return "\n\n---\n\n".join(f"[{_base_alert_id(doc_id)}]\n{text}" for text, doc_id in hits)


def run_agentic_rag(
    question: str,
    search_with_ids_fn: SearchWithIdsFn,
    ask_llm_fn: AskLlmFn,
    max_steps: int = 4,
    top_k: int = 3,
) -> AgenticResult:
    """Iterative agentic RAG loop with tool-requested searches and alert citations."""
    seen_ids: Set[str] = set()
    evidence: List[Tuple[str, str]] = []
    queries: List[str] = []

    def retrieve(query: str) -> None:
        queries.append(query)
        for text, doc_id in search_with_ids_fn(query, top_k):
            if doc_id not in seen_ids:
                seen_ids.add(doc_id)
                evidence.append((text, doc_id))

    retrieve(question)
    citations: List[str] = []

    for step in range(1, max_steps + 1):
        prompt = (
            "You are a disaster-alert RAG agent. Use ONLY the retrieved alert evidence below.\n"
            "If you need more alerts or details, reply with a single line:\n"
            "SEARCH: <focused query>\n"
            "When you have enough evidence, reply with:\n"
            "FINAL: <concise grounded answer citing alert IDs in brackets>\n"
            f"If evidence is insufficient after searching, reply: FINAL: {INSUFFICIENT_EVIDENCE}\n\n"
            f"Question: {question}\n\n"
            f"Evidence:\n{_format_evidence(evidence)}\n\n"
            "Response:"
        )
        reply = ask_llm_fn(prompt).strip()
        upper = reply.upper()

        if upper.startswith("SEARCH:"):
            next_query = reply.split(":", 1)[1].strip()
            if next_query and step < max_steps:
                retrieve(next_query)
                continue

        answer = reply.split(":", 1)[1].strip() if upper.startswith("FINAL:") else reply
        all_ids = sorted({_base_alert_id(doc_id) for _text, doc_id in evidence})
        cited = [aid for aid in all_ids if aid in answer]
        citations = cited if cited else all_ids
        grounded = bool(evidence) and INSUFFICIENT_EVIDENCE.lower() not in answer.lower()
        return AgenticResult(
            answer=answer,
            grounded=grounded,
            steps_used=step,
            citations=citations,
            search_queries=queries,
        )

    all_ids = sorted({_base_alert_id(doc_id) for _text, doc_id in evidence})
    return AgenticResult(
        answer=INSUFFICIENT_EVIDENCE,
        grounded=False,
        steps_used=max_steps,
        citations=all_ids,
        search_queries=queries,
    )


def rewrite_alert_agentic(
    alert: Alert,
    language: str,
    search_with_ids_fn: SearchWithIdsFn,
    ask_llm_fn: AskLlmFn,
    reference_draft: str = "",
    reviewer_feedback: str = "",
    max_steps: int = 3,
    top_k: int = 5,
) -> AgenticResult:
    """Retrieve the target alert via RAG, rewrite it simply in `language`, and verify digits/script."""
    lang_idx = LANGUAGES.index(language) if language in LANGUAGES else 0
    queries: List[str] = []
    evidence: List[Tuple[str, str]] = []
    seen_ids: Set[str] = set()

    def retrieve(query: str) -> None:
        queries.append(query)
        for text, doc_id in search_with_ids_fn(query, top_k):
            if doc_id not in seen_ids:
                seen_ids.add(doc_id)
                evidence.append((text, doc_id))

    # Step 1: retrieve by identifier and warning text to ground the exact alert.
    retrieve(f"{alert.identifier} {alert.warning_message}")
    matched = [
        (text, doc_id)
        for text, doc_id in evidence
        if alert.identifier in text or _base_alert_id(doc_id) == alert.identifier
    ]
    if not matched and len(queries) < max_steps:
        retrieve(f"{alert.disaster_type} {alert.area_description} {alert.instruction}")
        matched = [
            (text, doc_id)
            for text, doc_id in evidence
            if alert.identifier in text or _base_alert_id(doc_id) == alert.identifier
        ]

    target_evidence = matched if matched else evidence
    if not target_evidence:
        return AgenticResult(
            answer="",
            grounded=False,
            steps_used=len(queries),
            citations=[],
            search_queries=queries,
        )

    citations = sorted({_base_alert_id(doc_id) for _text, doc_id in target_evidence})
    source_block = _format_evidence(target_evidence)
    digit_source = reference_draft or alert.warning_message
    expected_digits = re.findall(r"\d+", digit_source)

    feedback = (
        f"Address this reviewer feedback from the previous draft: {reviewer_feedback.strip()}"
        if reviewer_feedback.strip()
        else ""
    )
    answer = ""
    steps_used = 0

    for step in range(1, max_steps + 1):
        steps_used = step
        prompt = (
            f"Rewrite this official disaster warning as a short, simple public message in {language}.\n"
            "Return ONLY the rewritten message text.\n"
            "Omit the alert ID and place names because location and validity timestamps are displayed separately.\n"
            "Preserve EVERY instruction (including SDMA guidelines or evacuation steps), qualifier, risk level, "
            "wind speed, elevation, duration, and date unchanged.\n"
            "Keep all numbers as ASCII digits (0-9). Never add new advice.\n"
            f"Required numbers in output: {expected_digits}\n"
            f"{feedback}\n"
            f"Retrieved source alert:\n{source_block}"
        ).strip()
        answer = ask_llm_fn(prompt).strip()
        if not answer:
            feedback = "Previous output was empty. Return the rewritten message."
            continue
        if not reference_draft or validate_draft(answer, reference_draft, lang_idx):
            return AgenticResult(
                answer=answer,
                grounded=bool(matched),
                steps_used=steps_used,
                citations=citations,
                search_queries=queries,
            )
        feedback = (
            f"Previous draft failed verification. Ensure it is written in {language} script "
            f"and contains exactly these ASCII digit tokens: {expected_digits}."
        )

    return AgenticResult(
        answer=answer,
        grounded=bool(matched),
        steps_used=steps_used,
        citations=citations,
        search_queries=queries,
    )
