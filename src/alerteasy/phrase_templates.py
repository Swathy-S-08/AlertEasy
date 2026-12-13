from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from src.alerteasy.facts import FactSheet
from src.alerteasy.language_config import LANGUAGE_CATALOG, headline_scope_and_certainty


def approved_glossary_term(term: str, lang: str, fallback: str) -> str:
    """Read editable approved terms so reviewer glossary changes take effect on next run."""
    glossary = Path(__file__).resolve().parents[2] / "data" / "glossary" / "approved_terms.md"
    if glossary.exists():
        for line in glossary.read_text(encoding="utf-8").splitlines():
            if not line.strip().startswith("-") or not line.casefold().lstrip("- ").startswith(term.casefold()):
                continue
            label = {"en": "English", "hi": "Hindi", "ml": "Malayalam"}.get(lang)
            if not label:
                continue
            for part in line.lstrip("- ").split("|")[1:]:
                name, sep, value = part.partition(":")
                if sep and name.strip().casefold() == label.casefold():
                    return value.strip().rstrip(".")
    return fallback


def expiry_phrase(fact: FactSheet, lang: str) -> str:
    raw = fact.fields.get("expires", "")
    if not raw:
        return ""
    stamp = datetime.fromisoformat(raw)
    hour = stamp.hour % 12 or 12
    minute = f"{stamp.minute:02d}"
    if lang == "en":
        return f"until {hour}:{minute} {stamp.strftime('%p')} IST on {stamp.day} {stamp.strftime('%B')}"
    if lang == "hi":
        months = ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
        if stamp.hour < 5 or stamp.hour >= 20:
            part = "रात"
        elif stamp.hour < 12:
            part = "सुबह"
        elif stamp.hour < 17:
            part = "दोपहर"
        else:
            part = "शाम"
        return f"{stamp.day} {months[stamp.month - 1]} को {part} {hour}:{minute} बजे (IST) तक"
    return f"{stamp.day} {stamp.strftime('%B')} {hour}:{minute} IST"


def phrase_templates(fact: FactSheet, lang: str) -> dict[str, str]:
    certainty_key, scope_key = headline_scope_and_certainty(fact.fields.get("headline", ""))
    if certainty_key is None and fact.certainty.casefold() in {"possible", "likely"}:
        certainty_key = fact.certainty.casefold()
    certainty_options = LANGUAGE_CATALOG[lang]["certainty"].get(certainty_key or "", [])
    scope_category = "few places" if scope_key and "few" in scope_key else "isolated places"
    scope_options = LANGUAGE_CATALOG[lang]["scope"].get(scope_category, []) if scope_key else []
    if fact.fields.get("msgType") == "Update":
        update = {"en": "This updates an earlier alert", "hi": "यह पहले जारी अलर्ट का अपडेट है"}.get(lang, "")
    elif fact.fields.get("msgType") == "Cancel":
        update = {"en": "This alert is withdrawn.", "hi": "यह अलर्ट वापस लिया गया है"}.get(lang, "")
    else:
        update = {"en": "This is a new alert.", "hi": "यह नया अलर्ट है"}.get(lang, "")
    expiry = expiry_phrase(fact, lang)
    duration = fact.durations[0] if fact.durations else ""
    duration_match = re.search(r"(?i)(\d+)\s*(hours?|hrs?|minutes?)", duration)
    if duration_match:
        amount, unit = duration_match.groups()
        if lang == "hi":
            unit_hi = "घंटे" if unit.casefold().startswith(("hour", "hr")) else "मिनट"
            duration = f"अगले {amount} {unit_hi}"
        elif lang == "en":
            duration = f"the next {amount} {('hours' if unit.casefold().startswith(('hour', 'hr')) else 'minutes')}"
    if lang == "hi":
        hazard_forms = {
            "Dense Fog": "घना कोहरा छाने की",
            "Heavy Rain": "भारी बारिश होने की",
            "Heavy Snow": "भारी बर्फबारी होने की",
            "Cyclone": "चक्रवात आने की",
            "Avalanche": "हिमस्खलन होने की",
            "Thunder shower": "गरज के साथ बारिश होने की",
            "Thunderstorm with Lightning": "बिजली के साथ गरज-तूफान होने की",
            "Moderate Rain": "मध्यम बारिश होने की",
        }
        hazard_clause = f"{hazard_forms.get(fact.hazard, fact.hazard)} {certainty_options[0]}" if certainty_options else fact.hazard
    else:
        if certainty_options:
            certainty = certainty_options[0]
            if certainty == "may":
                hazard_clause = f"{fact.hazard.casefold()} may"
            elif certainty == "possible":
                hazard_clause = f"{fact.hazard.casefold()} is possible"
            else:
                hazard_clause = f"{fact.hazard.casefold()} is {certainty}"
        else:
            hazard_clause = fact.hazard
    if lang == "hi" and update and expiry:
        sentence2 = f"{update} और यह {expiry} मान्य है।"
    elif lang == "en" and update:
        sentence2 = update.rstrip(".!?।") + "."
    else:
        sentence2 = update.rstrip(".!?।") + ("।" if lang == "hi" and update else "")
    return {
        "certainty": certainty_options[0] if certainty_options else "",
        "scope": scope_options[0] if scope_options else "",
        "hazard_clause": hazard_clause,
        "expiry": expiry,
        "duration": duration,
        "update": update,
        "sentence2": sentence2,
        "watch_level": approved_glossary_term("Watch", lang, {"en": "Watch", "hi": "वाच", "ml": "നിരീക്ഷണം"}.get(lang, "Watch")),
        "alert_level": approved_glossary_term("Alert", lang, {"en": "Alert", "hi": "चेतावनी", "ml": "മുന്നറിയിപ്പ്"}.get(lang, "Alert")),
    }
