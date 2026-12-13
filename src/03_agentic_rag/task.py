from typing import Callable, List


def run_agentic_rag(
    question: str,
    search_fn: Callable[[str, int], List[str]],
    ask_llm_fn: Callable[[str], str],
    max_steps: int = 4,
    finalize_if_exhausted: bool = True,
) -> str:
    """Iteratively search docs until enough context is gathered to answer."""
    notes: List[str] = []
    for _step in range(max_steps):
        prompt = (
            f"Question: {question}\n"
            f"Collected notes:\n{chr(10).join(notes) or 'None yet'}\n\n"
            "Reply with either:\n"
            "SEARCH: <short search query>\n"
            "or\n"
            "ANSWER: <clear answer based only on notes>"
        )
        decision = ask_llm_fn(prompt).strip().lstrip("*")
        if decision.startswith("ANSWER:"):
            return decision.removeprefix("ANSWER:").strip()
        if decision.startswith("SEARCH:"):
            query = decision.removeprefix("SEARCH:").strip()
            notes.extend(search_fn(query, 3))

    if not finalize_if_exhausted:
        return "\n".join(notes)

    final_prompt = (
        f"Question: {question}\n"
        f"Collected notes:\n{chr(10).join(notes) or 'None'}\n"
        "Give the best answer possible from the notes, or state what is missing."
    )
    return ask_llm_fn(final_prompt).strip()
