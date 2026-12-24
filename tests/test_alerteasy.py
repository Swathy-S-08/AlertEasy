import re
from pathlib import Path

from src.agentic_rag import (
    INSUFFICIENT_EVIDENCE,
    RetrievalDiagnostic,
    answer_basic_rag,
    diagnose_single_pass,
    rewrite_alert_agentic,
    run_agentic_rag,
)
from src.alerts import (
    LANGUAGES,
    format_alert_document,
    load_alerts,
    rewrite_alert,
    validate_draft,
)
from src.vector_store import AlertVectorStore, chunk_text

ALERTS_DIR = Path(__file__).resolve().parent.parent / "data" / "alerts"


def _fake_embeddings(texts):
    keywords = ("avalanche", "cyclone", "fog", "snow", "rain", "thunderstorm", "lightning")
    return [[1.0 if kw in t.lower() else 0.0 for kw in keywords] for t in texts]


def test_load_all_ten_cap_alerts():
    alerts = load_alerts(ALERTS_DIR)
    assert len(alerts) == 10
    assert [a.source_file for a in alerts] == [f"alert_{i:02d}.xml" for i in range(1, 11)]

    # alert_03 and alert_06 list HI before en-IN; parser must still select English primary fields.
    assert alerts[2].disaster_type == "Heavy Rain"
    assert alerts[2].warning_message.startswith("(2026/12/12 21:01) Watch:")
    assert alerts[2].hindi_headline
    assert alerts[5].disaster_type == "Moderate Rain"
    assert alerts[5].severity == "Severe"
    assert alerts[5].warning_message.startswith("(2026/12/12 20:19) Alert:")

    # Explicit instructions must be preserved.
    assert "do not venture into the sea" in alerts[7].warning_message.lower()
    assert "Evacuate from unprotected settlements" in alerts[9].instruction


def test_rewrite_alert_preserves_digits_scripts_and_instructions():
    alerts = load_alerts(ALERTS_DIR)
    for alert in alerts:
        _places, drafts = rewrite_alert(alert)
        assert len(drafts) == 3
        en_digits = sorted(re.findall(r"\d+", drafts[0]))
        for lang_idx, draft in enumerate(drafts):
            assert validate_draft(draft, drafts[lang_idx], lang_idx)
            assert sorted(re.findall(r"\d+", draft)) == en_digits

    # Check key safety instructions remain in English baseline drafts.
    assert "do not enter the sea" in rewrite_alert(alerts[7])[1][0].lower()
    assert "evacuate" in rewrite_alert(alerts[9])[1][0].lower()
    assert "sdma" in rewrite_alert(alerts[0])[1][0].lower()


def test_chunk_text_overlap_and_non_empty():
    sample = "A" * 250 + " " + "B" * 250
    chunks = chunk_text(sample, chunk_size=200, overlap=40)
    assert len(chunks) >= 2
    assert all(0 < len(c) <= 200 for c in chunks)


def test_vector_store_loads_and_searches_alerts():
    store = AlertVectorStore(collection_name="test_alerts", embedding_fn=_fake_embeddings)
    count = store.load_alerts_dir(ALERTS_DIR)
    assert count >= 10

    hits = store.search_scored("avalanche Leh Ladakh 4200 meters", top_k=1)
    assert hits
    assert hits[0][2].startswith("IN-1797065753009040_40")


def test_basic_rag_uses_context():
    store = AlertVectorStore(collection_name="test_basic", embedding_fn=_fake_embeddings)
    store.load_alerts_dir(ALERTS_DIR)
    answer = answer_basic_rag(
        "What is the cyclone wind speed?",
        store.search_texts,
        lambda prompt: "40-50 kmph gusting to 60 kmph" if "KAANI" in prompt else INSUFFICIENT_EVIDENCE,
        top_k=2,
    )
    assert "40-50" in answer


def test_diagnose_single_pass_cases():
    empty = diagnose_single_pass("Unknown?", lambda q, k: [], min_score=0.7)
    assert isinstance(empty, RetrievalDiagnostic)
    assert empty.needs_agent is True and empty.reason == "no_results"

    low = diagnose_single_pass("Fog?", lambda q, k: [("doc", 0.3)], min_score=0.7)
    assert low.needs_agent is True and low.reason == "low_similarity"

    multi = diagnose_single_pass(
        "What is the cyclone alert and what is the avalanche alert?",
        lambda q, k: [("doc", 0.9)],
        min_score=0.7,
    )
    assert multi.needs_agent is True and multi.reason == "multi_hop"

    ok = diagnose_single_pass("Avalanche alert?", lambda q, k: [("doc", 0.9)], min_score=0.7)
    assert ok.needs_agent is False and ok.reason == "single_pass_ok"


def test_agentic_rag_loops_and_cites():
    calls = {"search": 0, "llm": 0}

    def fake_search(query, top_k):
        calls["search"] += 1
        if calls["search"] == 1:
            return [("Cyclone KAANI 40-50 kmph.", "IN-1796831248271031_31__0")]
        return [("Avalanche above 4200 meters in Leh Ladakh.", "IN-1797065753009040_40__0")]

    def fake_llm(prompt):
        calls["llm"] += 1
        if calls["llm"] == 1:
            return "SEARCH: avalanche Leh Ladakh"
        assert "IN-1797065753009040_40" in prompt
        return "FINAL: Cyclone KAANI [IN-1796831248271031_31] and avalanche above 4200 m [IN-1797065753009040_40]."

    result = run_agentic_rag(
        "Summarize the cyclone and avalanche alerts.",
        fake_search,
        fake_llm,
        max_steps=3,
    )
    assert result.grounded is True
    assert result.steps_used == 2
    assert calls["search"] == 2
    assert result.citations == ["IN-1796831248271031_31", "IN-1797065753009040_40"]


def test_rewrite_alert_agentic_retries_until_valid():
    alert = load_alerts(ALERTS_DIR)[9]  # Avalanche 4200m / 24h
    ref = rewrite_alert(alert)[1][0]
    doc = format_alert_document(alert)
    attempts = {"n": 0}

    def fake_search(query, top_k):
        return [(doc, f"{alert.identifier}__0")]

    def fake_llm(prompt):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return "Avalanche warning. Evacuate unprotected settlements."
        return ref

    result = rewrite_alert_agentic(
        alert=alert,
        language=LANGUAGES[0],
        search_with_ids_fn=fake_search,
        ask_llm_fn=fake_llm,
        reference_draft=ref,
        max_steps=3,
    )
    assert result.grounded is True
    assert result.steps_used == 2
    assert result.citations == [alert.identifier]
    assert validate_draft(result.answer, ref, 0)
