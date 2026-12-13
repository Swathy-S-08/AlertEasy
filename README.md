# AlertEasy

AlertEasy drafts short English, Hindi, and Malayalam versions of CAP alerts, checks the extracted facts, and places drafts in a human review queue. It never sends messages; an approval only writes to a simulated outbox.

## Setup

Use Python 3.10 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Add `GROQ_API_KEY` to `.env` when ready. `GROQ_MODEL` and `EMBEDDING_MODEL` are configuration values. The default embedding model is multilingual `BAAI/bge-m3`. Never commit `.env`.

## Data and generation

Local CAP files in `data/alerts/` are the default inputs. Approved names and terminology are in `data/glossary/`. The parser selects the English info block by its language tag, retains Hindi as a cross-check, preserves raw CAP fields, and flags identified source conflicts. LGD codes are mapped only when present in the checked lookup table.

```powershell
python run_rag.py --rebuild-index
python run_rag.py --alert alert_03.xml
python run_rag.py --demo
```

The standard run blocks expired alerts. `--demo` permits historical alerts for demonstration and retains the historical flag. Each result is written to `outputs/alert_XX.json`; generation is a separate plain-text call per language. Generation failures are recorded per language, with prompt/reply/finish metadata in `outputs/debug/`. The verifier checks required facts, combines each generated Hindi/Malayalam back-translation with its reading-level rating in one structured response, retries up to three times, and records optional area/onset/severity/urgency findings without failing on them. Empty messages receive no back-translation or readability score. Readability scores include Flesch measures for English and sentence/long-word proxies for Hindi and Malayalam.

Optional live fetching is explicitly opt-in, requires `--alert`, sends no ETag on the first request, caches XML and ETag, sends `If-None-Match` thereafter, uses cache on 304, and replaces cache on 200:

```powershell
python run_rag.py --alert alert_01.xml --live
```

The CAP identifier parser accepts the observed `IN-<numeric-id>_<suffix>` format and passes the numeric portion to the Sachet endpoint. Local-file mode makes no network request.

## Human review

```powershell
streamlit run app.py
```

Reviewers see original CAP fields, facts, messages, checks, scores, and conflict flags. They can approve, edit, or reject. The reviewer's name, decision, message edits, comment, and timestamp are appended to `review_audit.jsonl`. Only approval writes to `simulated_outbox/`; that folder is a demo artifact, not a delivery connector.

## Evaluation

The evaluation page includes fact-match status, retries, readability scores, review decisions, and a bilingual reviewer form for 1–5 accuracy/readability ratings and comments. Export the machine evaluation table with:

```powershell
python evaluate.py --format json
python evaluate.py --format csv
```

## Demo and tests

```powershell
python demo.py
pytest
```

The offline demo injects a changed number, omitted district, and altered time; the checker catches each before showing the corrected draft. Parser/checker unit tests cover the supplied edge cases. These tests do not make Groq calls.

## Source interpretation

The CAP guide supplies field definitions and CAP time-offset interpretation. The product-specific handling of source conflicts, English-primary selection, exact district retention, prohibited invented advice, historic-alert gating, language requirements, and reviewer workflow comes from the project requirements. The agency integration guide's ETag behavior is implemented only in the optional live-fetch module; local files remain the demo default.
# AlertEasy
