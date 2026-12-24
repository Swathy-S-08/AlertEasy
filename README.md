# AlertEasy

Official disaster alerts are often technical and available in only one language. AlertEasy loads 10 CAP 1.2 XML public alerts, rewrites them into short, simple messages in three languages (**English**, **हिन्दी**, **മലയാളം**) while preserving instructions, locations, times, and numbers, and routes every message through human reviewer approval before simulated delivery.

## Project Structure

- `alert_easy.py` — Streamlit reviewer UI (unchanged layout) with bilingual verification, clarity ratings, approval gating, simulated sending, and session export.
- `run_rag.py` — CLI for querying and rewriting alerts with basic RAG, retrieval diagnostics, and the agentic RAG loop.
- `data/alerts/` — 10 official NDMA Sachet CAP 1.2 XML disaster alerts (`alert_01.xml`–`alert_10.xml`).
- `src/alerts.py` — CAP XML parser, alert document formatter, baseline trilingual rewriter, and digit/script validator.
- `src/vector_store.py` — ChromaDB vector store with sentence-transformer embeddings (`all-MiniLM-L6-v2`) over `data/alerts/`.
- `src/llm.py` — Groq chat API helper (`llama-3.1-8b-instant` by default).
- `src/agentic_rag.py` — Single-pass RAG, retrieval diagnostics, iterative agentic RAG loop with citations, and grounded alert rewriting with retry verification.
- `tests/test_alerteasy.py` — Offline pytest tests covering CAP parsing, drafts, vector retrieval, diagnostics, and agentic RAG.

## Setup

Use Python 3.10 or newer:

```powershell
python -m pip install -r requirements.txt
```

Set `GROQ_API_KEY` in `.env` (see `.env.example`) to enable live Groq generation.

## Run

Launch the reviewer UI:

```powershell
python -m streamlit run alert_easy.py
```

Run the CLI agentic RAG pipeline:

```powershell
python run_rag.py --mode basic "Which districts have a dense fog alert?"
python run_rag.py --mode diagnose "What are the cyclone and avalanche instructions?"
python run_rag.py --mode agentic "What are the cyclone and avalanche instructions?"
python run_rag.py --mode rewrite --alert 10 --lang हिन्दी
```

Run tests:

```powershell
python -m pytest
```
