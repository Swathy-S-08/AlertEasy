
from dataclasses import dataclass
import re
from typing import Callable, Dict, List


@dataclass
class CapstoneResult:
    answer: str
    citations: List[str]
    steps_used: int
    grounded: bool


def _extract_valid_citations(text: str, valid_ids: set[str]) -> List[str]:
    # Extract citations in the format [doc_id]
    found_ids = re.findall(r"\[([^\[\]]+)\]", text)

    # Keep only valid IDs and remove duplicates
    citations = []
    for doc_id in found_ids:
        if doc_id in valid_ids and doc_id not in citations:
            citations.append(doc_id)

    return citations


def run_capstone_agent(
    question: str,
    search_with_ids_fn: Callable[[str, int], List[Dict[str, str]]],
    ask_llm_fn: Callable[[str], str],
    max_steps: int = 4,
) -> CapstoneResult:

    evidence: Dict[str, str] = {}

    for step in range(1, max_steps + 1):

        # Format collected evidence
        evidence_text = "\n".join(
            f"[{doc_id}] {content}"
            for doc_id, content in evidence.items()
        )

        # Prepare prompt
        prompt = f"""
You are an evidence-based RAG assistant.

Question: {question}

Retrieved Evidence:
{evidence_text if evidence_text else "No evidence retrieved yet."}

Instructions:
1. Use only the retrieved evidence.
2. If more information is required, respond with:
   SEARCH: your search query
3. If evidence is sufficient, respond with:
   ANSWER: your answer with [doc_id] citations
4. If evidence is insufficient, respond exactly with:
   INSUFFICIENT_CONTEXT

Do not invent document IDs or unsupported facts.
"""

        response = ask_llm_fn(prompt).strip()

        # Handle insufficient context
        if response.upper() == "INSUFFICIENT_CONTEXT":
            return CapstoneResult(
                answer="Insufficient context to answer the question reliably.",
                citations=[],
                steps_used=step,
                grounded=False
            )

        # Handle search request
        if response.startswith("SEARCH:"):
            search_query = response[len("SEARCH:"):].strip()

            if not search_query:
                continue

            documents = search_with_ids_fn(search_query, 5)

            for doc in documents:
                doc_id = doc.get("id")
                content = doc.get("text")

                if doc_id and content:
                    evidence[doc_id] = content

            continue

        # Handle answer
        if response.startswith("ANSWER:"):
            answer = response[len("ANSWER:"):].strip()

            citations = _extract_valid_citations(
                answer,
                set(evidence.keys())
            )

            if citations:
                return CapstoneResult(
                    answer=answer,
                    citations=citations,
                    steps_used=step,
                    grounded=True
                )

            return CapstoneResult(
                answer="Insufficient verified evidence to support the generated answer.",
                citations=[],
                steps_used=step,
                grounded=False
            )

    # Maximum steps exhausted
    return CapstoneResult(
        answer="Unable to generate a grounded answer within the maximum number of steps.",
        citations=[],
        steps_used=max_steps,
        grounded=False
    )
