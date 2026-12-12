from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st
from src.alerteasy.language_config import LANGUAGE_CATALOG, target_languages

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs"
SCORES = ROOT / "bilingual_review_scores.csv"
LANGS = target_languages()

st.title("Bilingual evaluation")
st.caption("Internal fact-check results are shown alongside human accuracy and readability ratings.")
for path in sorted(OUT.glob("alert_*.json")):
    item = json.loads(path.read_text(encoding="utf-8"))
    checks = item.get("check_results", {})
    st.subheader(path.stem)
    st.dataframe([{"language": LANGUAGE_CATALOG[lang]["name"], "fact_match": checks.get("facts", {}).get(lang, {}).get("passed"), "readability": item.get("scores", {}).get(lang), "verifier_retries": item.get("retries"), "review_decision": item.get("review_status")} for lang in LANGS], use_container_width=True)
    with st.form(f"score_{path.stem}"):
        reviewer = st.text_input("Bilingual reviewer", key=f"name_{path.stem}")
        ratings = {lang: (st.slider(f"{LANGUAGE_CATALOG[lang]['name']} accuracy (1-5)", 1, 5, 3, key=f"acc_{lang}_{path.stem}"), st.slider(f"{LANGUAGE_CATALOG[lang]['name']} readability (1-5)", 1, 5, 3, key=f"read_{lang}_{path.stem}")) for lang in LANGS}
        comment = st.text_area("Comments", key=f"comment_{path.stem}")
        if st.form_submit_button("Save scores"):
            if not reviewer.strip():
                st.error("Enter the reviewer name.")
            else:
                exists = SCORES.exists()
                with SCORES.open("a", newline="", encoding="utf-8-sig") as stream:
                    fields = ["alert", "reviewer", "language", "accuracy_1_5", "readability_1_5", "comment", "timestamp_utc"]
                    writer = csv.DictWriter(stream, fieldnames=fields)
                    if not exists:
                        writer.writeheader()
                    for lang, (accuracy, readability) in ratings.items():
                        writer.writerow({"alert": path.stem, "reviewer": reviewer, "language": lang, "accuracy_1_5": accuracy, "readability_1_5": readability, "comment": comment, "timestamp_utc": datetime.now(timezone.utc).isoformat()})
                st.success("Scores recorded.")
