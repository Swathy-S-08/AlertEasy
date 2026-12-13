# Instructor Repo: RAG and Agentic RAG

This reference implementation uses real sentence-transformer embeddings, a ChromaDB vector store, and the Groq chat API. It does not include an offline LLM or lexical-hash retrieval path.

## Setup

Use Python 3.10 or newer, then install the dependencies:

```powershell
python -m pip install -r requirements.txt
$env:GROQ_API_KEY = "your-groq-api-key"
```

The embedding model downloads on first use. Groq requests use `llama-3.1-8b-instant` by default.

## Run

Run commands from this directory. The handbook is chunked, embedded, and indexed in a persistent Chroma collection under `.chroma/`.

```powershell
python run_rag.py --mode basic "How many PTO days do employees get?"
python run_rag.py --mode diagnose "What is the PTO policy and remote stipend?"
python run_rag.py --mode agentic "What is the PTO policy and remote stipend?"
python run_rag.py --mode capstone "What is the PTO policy and remote stipend?"
```

`basic` demonstrates one retrieval-and-generation pass. `diagnose` checks retrieval confidence and routes difficult questions to the agent loop. `agentic` lets the LLM request additional searches. `capstone` adds source citations and an insufficient-evidence response.

The task functions also accept search and LLM callbacks, so the RAG stages can be studied independently. Tests provide fake callbacks at those boundaries and do not call Groq.
