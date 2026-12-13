from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

from src.alerteasy.checks import check_facts
from src.alerteasy.facts import parse_alert
from src.alerteasy.language_config import LANGUAGE_CATALOG, target_languages

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs"
AUDIT = ROOT / "review_audit.jsonl"
OUTBOX = ROOT / "simulated_outbox"

st.set_page_config(page_title="AlertEasy Reviewer", layout="wide")
st.title("AlertEasy · human review")
st.caption("Drafts are not sent. Only approved messages enter the simulated outbox.")
LANGS = target_languages()
items = []
for path in sorted(OUT.glob("alert_*.json")):
    item = json.loads(path.read_text(encoding="utf-8"))
    fact = item["fact_sheet"]
    rank = {"Extreme": 4, "Severe": 3, "Moderate": 2, "Minor": 1}.get(fact["severity"], 0)
    urgency = {"Immediate": 3, "Expected": 2, "Future": 1}.get(fact["urgency"], 0)
    items.append((bool(item.get("flags") or item.get("check_results", {}).get("needs_human_attention")), -rank, -urgency, path, item))
items.sort(key=lambda x: (not x[0], x[1], x[2], x[3].name))
if not items:
    st.info("No drafts found. Run python run_rag.py first.")
else:
    choice = st.selectbox("Alert queue", [x[3].name for x in items])
    _, _, _, path, item = next(x for x in items if x[3].name == choice)
    fact = item["fact_sheet"]
    st.subheader(f"{path.stem} · {fact['severity']} · {fact['urgency']}")
    st.write("Review status:", item["review_status"])
    if item.get("generation"):
        st.json(item["generation"])
    st.warning("\n".join(item.get("flags", [])) or "No conflict flags")
    with st.expander("Original CAP fields", expanded=True):
        st.json(fact["fields"])
        st.write("Extracted facts", {k: fact[k] for k in ("hazard", "alert_level", "districts", "numbers", "times_ist", "durations", "instructions")})
    edited = {}
    cols = st.columns(len(LANGS))
    for col, lang in zip(cols, LANGS):
        label = LANGUAGE_CATALOG[lang]["name"]
        edited[lang] = col.text_area(label, item.get("messages", {}).get(lang, ""), height=170, key=f"{path.stem}_{lang}")
        lang_check = item.get("check_results", {}).get("facts", {}).get(lang, {})
        col.write(lang_check)
        if lang_check.get("word_count_warning"):
            col.warning(f"Word count is {lang_check['word_count']} (guideline: {lang_check['word_limit']}); this is a warning, not a fact-check failure.")
        col.write(item.get("scores", {}).get(lang, {}))
    reviewer = st.text_input("Reviewer name")
    comment = st.text_area("Reviewer comment / edit note")
    c1, c2, c3 = st.columns(3)
    if c1.button("Approve"):
        if not reviewer.strip():
            st.error("Enter the reviewer name first.")
        elif fact["fields"].get("status") != "Actual" or item.get("review_status") == "blocked":
            st.error("This alert is blocked. Historical alerts require a demo run; non-Actual alerts cannot be approved.")
        elif any((str(flag).casefold().startswith("conflict:") or "cross-check says" in str(flag).casefold() or "cross-check omits" in str(flag).casefold()) for flag in item.get("flags", [])) and not comment.strip():
            st.error("Add a reviewer note addressing the unresolved conflict before approval.")
        elif any(not text.strip() for text in edited.values()):
            st.error("Every configured language needs a message before approval.")
        else:
            checks = check_facts(edited, parse_alert(ROOT / "data" / "alerts" / fact["source_file"], demo_mode=True))
            if not all(result["passed"] and result.get("under_40_words", True) for result in checks.values()):
                st.error(f"Approval blocked until all fact checks pass: {checks}")
            else:
                machine = item.setdefault("machine_draft", dict(item.get("messages", {})))
                item["reviewer_edit"] = dict(edited)
                item["approved_text"] = dict(edited)
                item["messages"], item["review_status"] = edited, "approved"
                item["reviewer_checks"] = checks
                if any((str(flag).casefold().startswith("conflict:") or "cross-check says" in str(flag).casefold() or "cross-check omits" in str(flag).casefold()) for flag in item.get("flags", [])):
                    item["conflict_review_note"] = comment.strip()
                path.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
                OUTBOX.mkdir(exist_ok=True)
                (OUTBOX / path.name).write_text(json.dumps({"alert": fact["source_file"], "messages": edited}, ensure_ascii=False, indent=2), encoding="utf-8")
                entry = {"reviewer": reviewer.strip(), "decision": "approve", "machine_draft": machine, "reviewer_edit": edited, "approved_text": edited, "comment": comment, "timestamp_utc": datetime.now(timezone.utc).isoformat(), "alert": path.stem}
                with AUDIT.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                st.success("Approved and added to the simulated outbox.")
    if c2.button("Save edits"):
        if not reviewer.strip():
            st.error("Enter the reviewer name first.")
        else:
            item.setdefault("machine_draft", dict(item.get("messages", {})))
            item["reviewer_edit"] = dict(edited)
            item["messages"] = edited
            item["check_results"]["facts"] = check_facts(edited, parse_alert(ROOT / "data" / "alerts" / fact["source_file"], demo_mode=True))
            item["review_status"] = "pending_review"
            path.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
            with AUDIT.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"reviewer": reviewer, "decision": "edit", "machine_draft": item["machine_draft"], "reviewer_edit": edited, "approved_text": None, "comment": comment, "timestamp_utc": datetime.now(timezone.utc).isoformat(), "alert": path.stem}, ensure_ascii=False) + "\n")
            st.success("Edits saved to the draft.")
    if c3.button("Reject"):
        if not reviewer.strip():
            st.error("Enter the reviewer name first.")
        else:
            item["review_status"] = "rejected"
            path.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
            with AUDIT.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"reviewer": reviewer, "decision": "reject", "machine_draft": item.get("machine_draft", item.get("messages", {})), "reviewer_edit": edited, "approved_text": None, "comment": comment, "timestamp_utc": datetime.now(timezone.utc).isoformat(), "alert": path.stem}, ensure_ascii=False) + "\n")
            st.success("Draft rejected.")
