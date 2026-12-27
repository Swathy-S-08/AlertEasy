# AlertEasy

## Overview

AlertEasy is a simulated disaster-alert simplification and human-review tool built around India's NDMA Sachet Common Alerting Protocol (CAP 1.2) alerts. It polls the live Sachet feed (or replays saved CAP XML files), rewrites public warnings into short, simple messages in three languages (**English**, **हिन्दी**, and **മലയാളം**), runs deterministic fidelity checks and fragment repair, and stores every draft and status transition in a local SQLite queue for reviewer approval before simulated delivery.

> **Important notices**
> - **This is not an official alert system.** Alert content belongs to the issuing authorities (see Data and attribution).
> - **Delivery is simulated.** AlertEasy never sends SMS, push notifications, or official emergency messages.
> - **`data/phrasebank.json` and the district spellings in `config.json` have not been verified by native speakers.** All keyword lists, canonical instruction translations, date/time templates, and district variants are marked unverified.
> - **Drafts fall back to rule-based "template drafts" (`template draft (not simplified)`)** when `--no-groq` is passed, when an alert exceeds `--max-per-poll`, when the daily Groq token budget is reached, when a daily-limit `429` occurs, or when the model returns empty output.

---

## Screenshots

### 1. Main view — Live queue & Pending alerts
![AlertEasy main Pending alerts view showing LIVE badge, sidebar counts, auto-refresh controls, and an Avalanche alert card](docs/screenshots/pending_overview.png)
*Main web interface showing the `LIVE` poller status badge, last poll metadata, daily token usage, sidebar alert counts, configurable auto-refresh, and grouped Pending alert cards.*

### 2. Hindi draft & approval flow
![Hindi draft selected in the per-alert language dropdown with template draft badge and Approve popover open](docs/screenshots/hindi_draft.png)
*A Pending alert card with `हिन्दी - pending` selected in the language dropdown, draft provenance badge (`template draft (not simplified)`), and the **Approve** popover requiring a reviewer name and optional note.*

### 3. Malayalam draft & history expanders
![Malayalam draft selected with Version history and Status history expanders](docs/screenshots/malayalam_draft.png)
*A Pending alert card with `മലയാളം - pending` selected, showing per-language **Approve / Edit / Reject / Regenerate** controls alongside **Version history** and **Status history** expanders.*

### 4. Flagged alerts tab
![Flagged alerts tab displaying a checker-flagged avalanche alert with missing instruction reason](docs/screenshots/flagged_alerts.png)
*The **Flagged** tab highlighting checker failures (for example, `missing instruction: evacuate`) so reviewers can inspect, edit, or regenerate the affected language.*

### 5. Expired / Superseded alerts tab
![Expired/Superseded tab with All/Expired/Superseded filter and superseded avalanche cards](docs/screenshots/expired_superseded.png)
*The **Expired/Superseded** tab with `All` / `Expired` / `Superseded` filtering and expandable status transition history for older alert versions.*

### 6. Exported queue JSON
![Exported alert_easy_queue.json file open in an editor showing feed URL and CAP source records](docs/screenshots/exported_queue.png)
*The JSON export downloaded from the sidebar (`Export queue (SQLite)`), containing the feed URL, CAP source records, poller state, messages, and full `status_log` audit history.*

---

## How it works

1. **Fetch & prefilter (`poller.py`, `src/etag_cache.py`, `src/live_ingest.py`)**
   - Uses `truststore.inject_into_ssl()` so HTTPS verification stays enabled using the OS certificate store, sending GET requests only with `User-Agent: AlertEasy-hackathon-prototype/1.0`.
   - Fetches `https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml` through a disk-backed ETag / `Last-Modified` cache (`.alert_easy/etag_cache/`), sending `If-None-Match` / `If-Modified-Since` after the first response and reusing the cached body on `304`.
   - Parses both standard `<rss><item>` XML and Sachet's XSLT-rendered HTML feed (`<dd>/<dt>`).
   - Filters items **before** downloading XML: skips IDs already in `seen_alerts`, skips IDs whose issuer suffix does not match any configured region, skips alerts older than `max_alert_age_hours` (using the 13-digit millisecond timestamp prefix in Sachet IDs), skips headlines that do not match hazard keywords, and classifies region fit as `match`, `ambiguous`, or `no_match`.
   - Ambiguous headlines with no place names (such as `"आपके जनपद"`, `"उक्त जनपदों"`, `"उक्त जिलों"`, `"said districts"`, or `"over in next"`) are downloaded up to `--max-ambiguous-per-poll` and verified against `<cap:sender>` and `<cap:areaDesc>`.
2. **Gate & parse (`src/live_ingest.py`, `src/fidelity.py`)**
   - Keeps only alerts with `<cap:status>Actual</cap:status>`, allowed source languages (`en`, `hi`), and a future `<cap:expires>` (timezone-aware comparison, skipped in `--replay` mode).
   - If an English `<cap:info>` block is missing, falls back to Hindi (or the first allowed block) and notes in the fact sheet that English output is a translation.
   - Extracts verbatim `source_instructions` from `<cap:instruction>` plus imperative sentences from `<cap:description>` and `<cap:headline>`, and extracts `contacts` (`112`, `1070`, `1077`, `1078`, `1800-...`, 10-digit numbers).
3. **Draft, finalize & check (`poller.py`, `src/llm.py`, `src/fidelity.py`)**
   - Qualifying alerts are prioritized: `Cancel` first, then severity (`Extreme` first), urgency, and newest ID timestamp.
   - Up to `--max-per-poll` alerts within `daily_token_budget` call Groq (`openai/gpt-oss-20b` by default via `GROQ_MODEL`, with one retry at `max_completion_tokens=2048` and `reasoning_effort="low"` on empty output). Remaining items are queued with rule-based template drafts and noted `queued without model draft: budget/cap`.
   - `finalize_message()` deterministically appends missing verified fragments (known instruction translations from `data/phrasebank.json`, contact numbers, and an IST `valid-until` sentence formatted in words per language) and records what code added in the fact sheet.
   - Checks validate instruction categories (missing, extra, or unknown -> `needs manual instruction translation`), contact numbers, exact `valid-until`, core numbers, empty district lists (`no districts named`), full long district lists (no truncation, no English `Areas:` prefix in Hindi/Malayalam), and duration-vs-expiry conflicts (`source_conflict`).
4. **Persist & review (`src/queue_db.py`, `src/queue_ui.py`, `alert_easy.py`)**
   - Persists rows in `.alert_easy/queue.db` across four tables: `messages` (unique on `(alert_id, language, version)`), `status_log`, `seen_alerts`, and `poller_state`.
   - Newer `Update` or `Cancel` alerts (or matching `(area, hazard)` / `<cap:references>`) supersede older active rows. `Cancel` alerts sort to the top of Pending.
   - `alert_easy.py` groups messages into one card per `alert_id` with a persistent per-alert language dropdown and **Approve / Edit / Reject / Regenerate** controls acting on the selected language only.
5. **RAG & offline audit (`run_rag.py`, `src/vector_store.py`, `src/agentic_rag.py`)**
   - `AlertVectorStore` indexes `data/alerts/*.xml` into ChromaDB using `all-MiniLM-L6-v2` embeddings.
   - `run_rag.py` runs `basic`, `diagnose`, `agentic`, and `rewrite` RAG modes, plus `--audit` / `--apply` for offline deterministic checking of queue databases without calling Groq.

---

## Features

- **Multi-region live polling & replay** (`poller.py`): live Sachet feed polling with ETag/`Last-Modified` caching, backoff on network errors, `--once`, `--explain` (with per-reason counts including `suffix_no_match`, `region_no_match`, `hazard_no_match`, `expired`, `language_not_allowed`, `status_not_actual`, `over_max_per_poll`, `seen`, `queued`, `queued_template`), and `--replay` for historical XML files.
- **SQLite queue & full audit trail** (`src/queue_db.py`): statuses `pending`, `approved`, `flagged`, `expired`, `superseded`; flag sources `checker`, `reviewer`, `source_conflict`; every transition logged in `status_log`.
- **One card per alert UI** (`alert_easy.py`): Live / Archive switch (default Live), configurable auto-refresh (default 60s), `LIVE` vs `NOT POLLING (last poll <age> ago)` vs `PAUSED` badge, alert-level tab and sidebar counts, `"X/Y approved"` chip, per-alert language dropdown remembered across refreshes, version history, and JSON export.
- **Per-language reviewer workflow**:
  - **Approve** (disabled while a `source_conflict` flag is unresolved).
  - **Edit** (returns approved messages to `pending` and re-runs checks).
  - **Reject** (requires a reason from: `wrong place`, `wrong time/number`, `hedging changed`, `instruction missing`, `unreadable`, `wrong language`, `other`, plus optional note).
  - **Regenerate** (re-runs the model for the selected language only with fact sheet, XML instruction, previous draft, and reviewer feedback; saves `v2`, `v3`, ...; logs tokens and feedback; disabled when daily token budget is exhausted).
- **Deterministic fidelity engine & repair** (`src/fidelity.py`, `data/phrasebank.json`): instruction source-of-truth extraction, category-based missing/extra checks, contact extraction (`112`, `1070`, `1077`, `1078`, `1800-...`, 10-digit numbers), IST `valid-until` formatting, duration-vs-expiry conflict flags, and `finalize_message()` repair.
- **Offline queue audit** (`run_rag.py --audit`): checks existing DB rows without calling Groq and writes `audit_report.csv` (`--apply` writes audit failures as checker flags).
- **Agentic RAG CLI** (`run_rag.py`): `basic`, `diagnose`, `agentic`, and `rewrite` modes over `data/alerts/`.
- **Offline test suite** (`tests/`): 39 pytest tests covering CAP parsing, RAG loops, queue DB transitions, multi-region prefiltering, grouping, regeneration, and fidelity checks with no network or Groq calls.

---

## Setup and run commands

Requires Python 3.10+. Run from the repository root (`AlertEasy/`):

### Install dependencies
```powershell
python -m pip install -r requirements.txt
```
*(Or using the existing virtual environment: `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`)*

### Configure Groq API key (optional for `--no-groq`, `--replay`, `--audit`, and tests)
Copy `.env.example` to `.env` and set:
```env
GROQ_API_KEY=your-groq-api-key
```
Optional: set `GROQ_MODEL` to override the default `openai/gpt-oss-20b`.

### Launch the Streamlit reviewer UI
```powershell
.\.venv\Scripts\python.exe -m streamlit run alert_easy.py
```

### Run tests (offline, no network or Groq)
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

### Replay saved alerts (historical mode, ignores expiry)
```powershell
.\.venv\Scripts\python.exe poller.py --replay data/alerts --delay 0 --db .alert_easy/replay_demo.db
```
*(Use `--delay 10` to space out ingestion like a live stream.)*

### Run the live poller
Single cycle with per-item explanation (using template drafts / no Groq):
```powershell
.\.venv\Scripts\python.exe poller.py --once --explain --no-groq --db .alert_easy/live_explain.db
```
Continuous live polling across all configured regions (with Groq):
```powershell
.\.venv\Scripts\python.exe poller.py --interval 300 --region "Ladakh,Jammu and Kashmir,Himachal Pradesh,Punjab,Uttarakhand" --max-per-poll 5 --daily-token-budget 100000
```

### Run the offline fidelity audit
```powershell
.\.venv\Scripts\python.exe run_rag.py --audit
```
*(Add `--db path\to\queue.db` to audit a specific DB, or `--apply` to write failures back as flags.)*

### Inspect RAG / CLI help
```powershell
.\.venv\Scripts\python.exe run_rag.py --help
```
Live RAG CLI examples (requires `GROQ_API_KEY` and first-run download of `all-MiniLM-L6-v2`):
```powershell
.\.venv\Scripts\python.exe run_rag.py --mode agentic "What are the cyclone and avalanche instructions?"
.\.venv\Scripts\python.exe run_rag.py --mode rewrite --alert 10 --lang हिन्दी
```

---

## Configuration

All live polling and UI refresh settings live in `config.json` (loaded with defaults by `src/config.py`):

| Key | Default | Purpose |
| --- | --- | --- |
| `rss_url` | `https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml` | NDMA Sachet feed URL |
| `user_agent` | `AlertEasy-hackathon-prototype/1.0` | HTTP `User-Agent` header for GET requests |
| `regions` | `["Ladakh", "Jammu and Kashmir", "Himachal Pradesh", "Punjab", "Uttarakhand"]` | Default regions polled when `--region` is omitted |
| `region_config` | Uttarakhand (`009`), Ladakh (`040`), Jammu and Kashmir (`011`), Himachal Pradesh (`014`), Punjab (`036`) | Per-region `issuer_suffix` and English/Devanagari/(Gurmukhi for Punjab) district lists (`_status: "unverified"` for J&K, HP, Punjab) |
| `hazard_keywords` | English + Hindi weather/hazard terms including `fire`, `forest fire`, `जंगल की आग`, `वनाग्नि` | Pre-download headline filter |
| `allowed_languages` | `["en", "hi"]` | Allowed source CAP `<cap:language>` codes |
| `poll_interval_seconds` | `300` | Live polling interval (also controls the `2x` `LIVE` badge threshold) |
| `app_refresh_seconds` | `60` | Default Streamlit auto-refresh interval |
| `max_per_poll` | `5` | Max qualifying alerts sent to Groq per poll (extras queue as `template draft`) |
| `max_ambiguous_per_poll` | `10` | Max XML downloads for no-place-name headlines per poll |
| `max_alert_age_hours` | `48` | Pre-download age cap based on the 13-digit millisecond ID timestamp |
| `daily_token_budget` | `100000` | Daily LLM token limit before pausing/falling back to template drafts |
| `http_timeout_seconds` | `20` | HTTP request timeout |
| `backoff_base_seconds` / `backoff_max_seconds` | `5` / `300` | Exponential backoff range on network errors |

---

## Data and attribution

- Alert data comes from the public **NDMA Sachet** CAP feed ((India's National Disaster Management Authority CAP Public Website: https://sachet.ndma.gov.in/). Each alert is issued by the authority named in its `<sender>` field (for example IMD or a State Disaster Management Authority). **All alert content belongs to those issuing authorities. This project does not own it and claims no rights to it.**
- AlertEasy is an **unofficial, non-commercial student/hackathon prototype**. It is not affiliated with, endorsed by, or operated by NDMA, IMD, C-DOT, or any state authority.
- Simplified and translated messages produced by this tool are **machine-assisted drafts, not official alerts**. Always follow official instructions from the issuing authorities. Do not rely on this project in a real emergency.
- No license or terms of use for the feed were found or verified when this project was built; check the Sachet website for current terms. If an issuing authority wants any included alert file removed, please open an issue and it will be deleted.
- `data/alerts/alert_01.xml`–`alert_10.xml` are archived CAP 1.2 snapshots from December 2026, used for offline replay, RAG indexing, and tests. `tests/fixtures/` contains cached alerts used for fidelity tests:
  - `kargil_avalanche_1798276479918040.xml` (`IN-1798276479918040_40`)
  - `leh_avalanche_1798276480274040.xml` (`IN-1798276480274040_40`)
  - `punjab_hail_1798285254844036.xml` (`IN-1798285254844036_36`)
- Live fetching follows the guidance in the Sachet agency integration guide: plain GET requests, ETag / Last-Modified caching, an identifying User-Agent, and a modest polling interval.
- `data/phrasebank.json` contains draft, **unverified** keyword lists and translations written for this project.

## Limitations

- **Unverified language resources:** `data/phrasebank.json` (instruction keywords, translations, month names, `valid-until` templates) and the district spellings in `config.json` (including J&K, HP, and Punjab marked `"_status": "unverified"`) have **not** been verified by native speakers.
- **Simulated delivery only:** Approval updates SQLite; no real broadcast channels (SMS, WhatsApp, email, or siren/cell-broadcast APIs) are connected.
- **Template fallback on model limits:** When `--no-groq` is set, when the daily Groq token budget is exhausted, when Groq returns a daily-limit `429`, when an alert is beyond `--max-per-poll`, or when the model returns empty output after retry, AlertEasy falls back to rule-based **template drafts (`template draft (not simplified)`)**.
- **Category-based instruction checks are heuristic:** Substring keyword matching cannot catch subtle semantic paraphrases, negation flips, or hedging nuances without human bilingual review. Unknown instruction sentences cannot be auto-translated and are flagged `needs manual instruction translation`.
- **Groq model reasoning retries:** Reasoning models such as `openai/gpt-oss-20b` may occasionally return empty content with `finish_reason=length`; the retry mitigates this but increases token usage and latency.
- **Archived fixture dates:** The 10 alerts in `data/alerts/` expire in December 2026, so they appear in **Live** only during replay (`source_tag='historical'` under the **Archive** view) or before expiry.
- **No authentication or multi-user locking:** Reviewer names are free-text inputs; SQLite is intended for single-node prototype use.

---

## Future work

- Native-speaker verification and sign-off for `data/phrasebank.json` (Hindi and Malayalam) and the district spelling lists in `config.json`.
- Real multi-channel delivery adapters behind reviewer approval (SMS/WhatsApp/push) once authorized for public use.
- Semantic/hedging verification for non-English drafts beyond keyword matching.
- Reviewer authentication and role-based approval controls.
- Support for additional Indian languages and region suffix codes.

---

## License

The **source code** is licensed under the [MIT License](LICENSE). Copyright (c) 2026 Swathy S. The MIT License does **not** cover the alert data in `data/alerts/` and `tests/fixtures/`, which remains the property of the issuing authorities.
