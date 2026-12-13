from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from src.alerteasy.facts import DISTRICTS, LOCALITIES, FactSheet
from src.alerteasy.language_config import LANGUAGE_CATALOG, digits_to_ascii, headline_scope_and_certainty
from src.alerteasy.phrase_templates import phrase_templates, approved_glossary_term

HAZARD_TRANSLATIONS = {
    "Dense Fog": {"en": ["dense fog"], "hi": ["घना कोहरा"], "ml": ["കനത്ത മൂടൽമഞ്ഞ്"]},
    "Heavy Rain": {"en": ["heavy rain"], "hi": ["भारी बारिश"], "ml": ["കനത്ത മഴ"]},
    "Heavy Snow": {"en": ["heavy snow"], "hi": ["भारी बर्फबारी"], "ml": ["കനത്ത മഞ്ഞുവീഴ്ച"]},
    "Cyclone": {"en": ["cyclone"], "hi": ["चक्रवात"], "ml": ["ചുഴലിക്കാറ്റ്"]},
    "Avalanche": {"en": ["avalanche"], "hi": ["हिमस्खलन"], "ml": ["ഹിമപാത"]},
    "Thunder shower": {"en": ["thunder shower", "thunderstorm"], "hi": ["गरज के साथ बारिश", "आंधी"], "ml": ["ഇടിമിന്നലോടുകൂടിയ മഴ", "ഇടിമിന്നൽ"]},
    "Moderate Rain": {"en": ["moderate rain"], "hi": ["मध्यम बारिश"], "ml": ["മിതമായ മഴ"]},
    "Thunderstorm with Lightning": {"en": ["thunderstorm", "lightning"], "hi": ["आंधी", "बिजली"], "ml": ["ഇടിമിന്നൽ"]},
}
INSTRUCTION_TRANSLATIONS = {
    "Please follow SDMA guidelines.": {"en": ["please follow sdma guidelines"], "hi": ["sdma दिशानिर्देशों का पालन"], "ml": ["sdma മാർഗ്ഗനിർദ്ദേശങ്ങൾ പാലിക്കുക"]},
    "Avoid water sports activities and do not venture into the sea": {"en": ["avoid water sports", "do not venture into the sea"], "hi": ["जल क्रीड़ा न करें", "समुद्र में न जाएँ"], "ml": ["ജലകായിക പ്രവർത്തനങ്ങൾ ഒഴിവാക്കുക", "കടലിലേക്ക് പോകരുത്"]},
    "Restrict movement to only carefully selected safer routes with extreme care": {"en": ["carefully selected safer routes"], "hi": ["सावधानी से चुने गए सुरक्षित मार्गों"], "ml": ["ശ്രദ്ധയോടെ തിരഞ്ഞെടുത്ത സുരക്ഷിത വഴികളിലൂടെ"]},
    "Evacuate from unprotected settlements near the avalanche path": {"en": ["evacuate from unprotected settlements"], "hi": ["असुरक्षित बस्तियों से निकलें"], "ml": ["സുരക്ഷിതമല്ലാത്ത കുടിയേറ്റങ്ങളിൽ നിന്ന് ഒഴിഞ്ഞുപോകുക"]},
    "Unsafe conditions": {"en": ["unsafe conditions"], "hi": ["असुरक्षित स्थितियाँ"], "ml": ["സുരക്ഷിതമല്ലാത്ത സാഹചര്യം"]},
    "Unsafe conditions.": {"en": ["unsafe conditions"], "hi": ["असुरक्षित स्थितियाँ"], "ml": ["സുരക്ഷിതമല്ലാത്ത സാഹചര്യം"]},
}


def _norm(text: str) -> str:
    normalized = digits_to_ascii(text).casefold()
    normalized = re.sub(r"[‐‑‒–—−]\s*", "-", normalized)
    normalized = re.sub(r"\s*-\s*", "-", normalized)
    return re.sub(r"[\s\u00a0\u202f\u200b]+", " ", normalized).strip()


def _has_any(message: str, terms: list[str]) -> bool:
    normalized = _norm(message)
    candidates: list[str] = []
    for term in terms:
        if term:
            candidates.append(term)
            if term.endswith("്"):
                candidates.append(term[:-1])
    return any(_norm(term) in normalized for term in candidates)


def _sentences(message: str) -> list[str]:
    """Split sentence endings without treating dotted dates as punctuation."""
    protected = re.sub(r"(?<=\d)\.(?=\d)", "<DATE_DOT>", message.strip())
    parts = [part.strip() for part in re.split(r"[.!?।]+", protected) if part.strip()]
    return [part.replace("<DATE_DOT>", ".") for part in parts]


def _headline_body(fact: FactSheet) -> str:
    return re.sub(r"^\s*\(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}\s*\)\s*", "", fact.fields.get("headline", ""))


def _expiry_parts(fact: FactSheet) -> tuple[list[str], str]:
    raw = fact.fields.get("expires", "")
    if not raw:
        return [], ""
    stamp = datetime.fromisoformat(raw)
    full_month = stamp.strftime("%B")
    short_month = stamp.strftime("%b")
    hi_months = ["जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
    ml_months = ["ജനുവരി", "ഫെബ്രുവരി", "മാർച്ച്", "ഏപ്രിൽ", "മേയ്", "ജൂൺ", "ജൂലൈ", "ഓഗസ്റ്റ്", "സെപ്റ്റംബർ", "ഒക്ടോബർ", "നവംബർ", "ഡിസംബർ"]
    date_terms = [f"{stamp.day} {full_month}", f"{stamp.day} {full_month} {stamp.year}", f"{stamp.day:02d} {short_month} {stamp.year}", f"{stamp.day:02d}/{stamp.month:02d}/{stamp.year}", f"{stamp.day:02d}.{stamp.month:02d}.{stamp.year}", f"{stamp.day} {hi_months[stamp.month - 1]}", f"{stamp.day} {hi_months[stamp.month - 1]} {stamp.year}", f"{stamp.day} {ml_months[stamp.month - 1]}", f"{stamp.day} {ml_months[stamp.month - 1]} {stamp.year}"]
    hour = stamp.hour % 12 or 12
    clock = [f"{stamp.hour:02d}:{stamp.minute:02d}", f"{hour}:{stamp.minute:02d} {stamp.strftime('%p')}", f"{hour:02d}:{stamp.minute:02d} {stamp.strftime('%p')}"]
    return date_terms, "|".join(clock)


def _clock_candidates(fact: FactSheet, lang: str) -> list[str]:
    raw = fact.fields.get("expires", "")
    if not raw:
        return []
    stamp = datetime.fromisoformat(raw)
    hour = stamp.hour % 12 or 12
    candidates = [stamp.strftime("%H:%M"), f"{hour}:{stamp.minute:02d}", f"{hour:02d}:{stamp.minute:02d}"]
    if lang == "en":
        candidates.extend([f"{hour}:{stamp.minute:02d} {stamp.strftime('%p')}", f"{hour:02d}:{stamp.minute:02d} {stamp.strftime('%p')}"])
    elif lang == "hi":
        candidates.extend([f"रात {hour}:{stamp.minute:02d}", f"सुबह {hour}:{stamp.minute:02d}", f"दोपहर {hour}:{stamp.minute:02d}"])
    return candidates


def _quantity_terms(fact: FactSheet) -> list[str]:
    body = " ".join((_headline_body(fact), fact.fields.get("description", ""), fact.fields.get("instruction", "")))
    dates = re.findall(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b", body)
    body = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b", " ", body)
    numeric = re.findall(r"(?<!\w)\d+(?:[-–]\d+)?(?:\s*(?:kmph|km/h|meters?|meter|hours?|hrs?|minutes?))?", body, re.I)
    return list(dict.fromkeys(dates + [x.strip() for x in numeric if x.strip()]))


def _quantity_missing(message: str, token: str, lang: str) -> bool:
    date_match = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", token)
    if date_match:
        day, month, year = map(int, date_match.groups())
        try:
            stamp = datetime(year, month, day)
        except ValueError:
            return True
        hi_months = ["जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
        ml_months = ["ജനുവരി", "ഫെബ്രുവരി", "മാർച്ച്", "ഏപ്രിൽ", "മേയ്", "ജൂൺ", "ജൂലൈ", "ഓഗസ്റ്റ്", "സെപ്റ്റംബർ", "ഒക്ടോബർ", "നവംബർ", "ഡിസംബർ"]
        date_terms = [f"{day} {stamp.strftime('%B %Y')}", f"{day:02d} {stamp.strftime('%b %Y')}", f"{day:02d}/{month:02d}/{year}", f"{day:02d}.{month:02d}.{year}", f"{day} {hi_months[month - 1]} {year}", f"{day} {ml_months[month - 1]} {year}"]
        return not _has_any(message, date_terms)
    number = re.search(r"\d+(?:[-–]\d+)?", token)
    if number and not _has_any(message, [number.group(0)]):
        return True
    if re.search(r"kmph|km/h", token, re.I):
        unit_terms = {"en": ["kmph", "km/h", "km per hour"], "hi": ["kmph", "km/h", "किमी/घंटा", "किलोमीटर प्रति घंटा"], "ml": ["kmph", "km/h", "കിമീ/മണിക്കൂർ", "കിലോമീറ്റർ വേഗത"]}[lang]
        return not _has_any(message, unit_terms)
    if re.search(r"meters?|meter", token, re.I):
        unit_terms = {"en": ["meter", "meters", "metre", "metres"], "hi": ["मीटर"], "ml": ["മീറ്റർ"]}[lang]
        return not _has_any(message, unit_terms)
    return False


def _duration_missing(message: str, duration: str, lang: str) -> bool:
    match = re.search(r"(\d+)\s*(hours?|hrs?|minutes?)", duration, re.I)
    if not match:
        return not _has_any(message, [duration])
    number, unit = match.groups()
    unit_terms = {
        "hours?": {"en": ["hour", "hours"], "hi": ["घंटा", "घंटे", "घंटों"], "ml": ["മണിക്കൂ", "മണിക്കൂർ", "മണിക്കൂറുകൾ"]},
        "hrs?": {"en": ["hour", "hours"], "hi": ["घंटा", "घंटे", "घंटों"], "ml": ["മണിക്കൂ", "മണിക്കൂർ", "മണിക്കൂറുകൾ"]},
        "minutes?": {"en": ["minute", "minutes"], "hi": ["मिनट"], "ml": ["മിനിറ്റ്"]},
    }
    group = "minutes?" if unit.casefold().startswith("min") else ("hrs?" if unit.casefold().startswith("hr") else "hours?")
    return not _has_any(message, [number]) or not _has_any(message, unit_terms[group][lang])


def _exact_source_phrases(fact: FactSheet) -> list[str]:
    headline = fact.fields.get("headline", "")
    exact: list[str] = []
    if "KAANI" in headline:
        exact.append("KAANI")
    for phrase in ("40-50 gusting to 60 kmph", "3500 meter and above", "4200 meters", "medium danger level"):
        if phrase.casefold() in headline.casefold():
            exact.append(phrase)
    if "Unsafe conditions" in fact.fields.get("description", ""):
        exact.append("Unsafe conditions")
    issuer = "IMD-Lakshadweep Disaster Management Authority"
    if issuer in headline:
        exact.append(issuer)
    return exact


def _level_terms(fact: FactSheet, lang: str) -> list[str]:
    if fact.alert_level == "Watch":
        return [approved_glossary_term("Watch", lang, {"en": "Watch", "hi": "वाच", "ml": "നിരീക്ഷണം"}.get(lang, "Watch"))]
    if fact.alert_level == "Alert":
        return [approved_glossary_term("Alert", lang, {"en": "Alert", "hi": "चेतावनी", "ml": "മുന്നറിയിപ്പ്"}.get(lang, "Alert"))]
    return []


def check_message(message: str, fact: FactSheet, lang: str, *, backtranslation: bool = False) -> dict[str, Any]:
    if not message.strip():
        return {"passed": False, "missing": [], "generation_failed": True, "reason": "No message was generated."}

    missing: list[str] = []
    hazard_terms = HAZARD_TRANSLATIONS.get(fact.hazard, {}).get(lang, [fact.hazard])
    if not _has_any(message, hazard_terms):
        missing.append(f"hazard:{fact.hazard}")

    for district in fact.districts:
        approved = [district, DISTRICTS.get(district, {}).get(lang, district)]
        if not _has_any(message, approved):
            missing.append(f"district:{district}")

    for token in _quantity_terms(fact):
        if _quantity_missing(message, token, lang):
            missing.append(f"number:{token}")

    for phrase in _exact_source_phrases(fact):
        if phrase == "KAANI":
            present = "KAANI" in message
        else:
            present = _has_any(message, [phrase])
        if not present:
            missing.append(f"exact source phrase:{phrase}")
    issuer = "IMD-Lakshadweep Disaster Management Authority"
    if issuer in fact.fields.get("headline", ""):
        sentence_parts = _sentences(message)
        first_sentence = sentence_parts[0] if sentence_parts else ""
        if not first_sentence.endswith(issuer):
            missing.append("issuer name must be preserved at the end of sentence 1")

    for duration in fact.durations:
        if _duration_missing(message, duration, lang):
            missing.append(f"duration:{duration}")

    date_terms, expiry_clock = _expiry_parts(fact)
    if not expiry_clock:
        missing.append("expiry time unavailable in source")
    else:
        if not _has_any(message, date_terms):
            missing.append("expiry date")
        if not any(_has_any(message, [candidate]) for candidate in _clock_candidates(fact, lang)):
            missing.append("expiry clock time")
        if not re.search(r"\bIST\b", message, re.I):
            missing.append("expiry timezone:IST")

    if fact.alert_level and not _has_any(message, _level_terms(fact, lang)):
        missing.append(f"alert-level:{fact.alert_level}")

    for instruction in fact.instructions:
        approved = INSTRUCTION_TRANSLATIONS.get(instruction, {}).get(lang, [instruction] if lang == "en" else [])
        if not all(_has_any(message, [term]) for term in approved):
            missing.append(f"instruction:{instruction[:45]}")

    if fact.certainty in {"Possible", "Likely"}:
        hedge_terms = {"en": ["may", "likely", "possible", "possibly", "probably"], "hi": ["संभावना", "संभव", "हो सकता"], "ml": ["സാധ്യത", "ആകാം", "സാധ്യമാണ്"]}[lang]
        if not _has_any(message, hedge_terms):
            missing.append("certainty hedge")
        if lang == "en" and re.search(r"\bwill\b", message, re.I):
            missing.append("certainty changed to will")

    templates = phrase_templates(fact, lang)
    source_certainty, source_scope = headline_scope_and_certainty(fact.fields.get("headline", ""))
    if templates["certainty"] and not _has_any(message, [templates["certainty"]]):
        missing.append(f"certainty wording:{source_certainty}")
    if templates["hazard_clause"] and not _has_any(message, [templates["hazard_clause"]]):
        missing.append("hazard-certainty wording template")
    if templates["scope"] and not _has_any(message, [templates["scope"]]):
        missing.append(f"scope wording:{source_scope}")
    if templates["duration"] and not _has_any(message, [templates["duration"]]):
        missing.append(f"duration wording:{templates['duration']}")
    if templates["expiry"] and not _has_any(message, [templates["expiry"]]):
        missing.append("expiry wording template")

    msg_type = fact.fields.get("msgType")
    type_terms = {
        "Alert": {"en": ["alert"], "hi": ["अलर्ट", "चेतावनी"], "ml": ["അലർട്ട്", "മുന്നറിയിപ്പ്"]},
        "Cancel": {"en": ["withdrawn", "cancelled", "canceled"], "hi": ["रद्द", "वापस"], "ml": ["റദ്ദാക്കി", "പിൻവലിച്ചു"]},
    }
    if msg_type == "Update":
        if lang == "en":
            update_ok = _has_any(message, ["update"]) and _has_any(message, ["earlier", "previous"])
        elif lang == "hi":
            update_ok = _has_any(message, ["अपडेट", "अद्यतन"]) and _has_any(message, ["पहले", "पिछले", "पूर्व"])
        else:
            update_ok = _has_any(message, ["അപ്ഡേറ്റ്", "പുതുക്കിയ", "പുതുക്കൽ"]) and _has_any(message, ["മുമ്പത്തെ", "മുൻ"])
        if not update_ok:
            missing.append("message type:Update to earlier alert")
        if templates["update"] and not _has_any(message, [templates["update"]]):
            missing.append("update wording template")
    elif msg_type in type_terms and not _has_any(message, type_terms[msg_type][lang]):
        missing.append(f"message type:{msg_type}")

    optional_missing: list[str] = []
    for place in fact.places:
        if place in fact.districts:
            continue
        approved = [place, LOCALITIES.get(place, {}).get(lang, place)]
        if not _has_any(message, approved):
            optional_missing.append(f"areaDesc locality:{place}")
    onset_raw = fact.fields.get("onset", "")
    if onset_raw:
        onset = datetime.fromisoformat(onset_raw)
        if not _has_any(message, [onset.strftime("%H:%M")]):
            optional_missing.append("onset time")
    if fact.severity.casefold() not in _norm(message):
        optional_missing.append(f"literal severity:{fact.severity}")
    if fact.urgency.casefold() not in _norm(message):
        optional_missing.append(f"literal urgency:{fact.urgency}")

    word_count = len(message.split())
    word_limit = 50 if lang == "hi" else 45
    word_warning = word_count > word_limit
    sentences = _sentences(message)
    sentence_count = len(sentences)
    sentence_style = sentence_count == 3 and ";" not in message
    if not sentence_style:
        missing.append("style: use exactly 3 complete sentences, not a keyword list")
    if sentence_count == 3:
        expiry_sentence = 1 if lang == "en" or backtranslation else 2
        if not backtranslation and templates["expiry"] and not _has_any(sentences[expiry_sentence - 1], [templates["expiry"]]):
            missing.append(f"style: expiry phrase must be in sentence {expiry_sentence}")
        if msg_type == "Update" and templates["update"] and not _has_any(sentences[1], [templates["update"].rstrip(".!?।")]):
            missing.append("style: update phrase must be in sentence 2")
        instruction_terms = [term for instruction in fact.instructions for term in INSTRUCTION_TRANSLATIONS.get(instruction, {}).get(lang, [])]
        if instruction_terms and not all(_has_any(sentences[2], [term]) for term in instruction_terms):
            missing.append("style: official instruction must be in sentence 3")
        if lang == "hi" and not backtranslation and _has_any(sentences[0], [templates["expiry"]]):
            missing.append("style: Hindi expiry must not be in sentence 1")
        if not backtranslation:
            first = sentences[0]
            if fact.alert_level and not _has_any(first, _level_terms(fact, lang)):
                missing.append("style: alert level must be in sentence 1")
            if not _has_any(first, hazard_terms):
                missing.append("style: hazard must be in sentence 1")
            if templates["certainty"] and not _has_any(first, [templates["certainty"]]):
                missing.append("style: certainty phrase must be in sentence 1")
            if templates["hazard_clause"] and not _has_any(first, [templates["hazard_clause"]]):
                missing.append("style: hazard-certainty phrase must be in sentence 1")
            if templates["scope"] and not _has_any(first, [templates["scope"]]):
                missing.append("style: scope phrase must be in sentence 1")
            if templates["duration"] and not _has_any(first, [templates["duration"]]):
                missing.append("style: duration phrase must be in sentence 1")
            for district in fact.districts:
                if not _has_any(first, [district, DISTRICTS.get(district, {}).get(lang, district)]):
                    missing.append(f"style: district {district} must be in sentence 1")
            for duration in fact.durations:
                if _duration_missing(first, duration, lang):
                    missing.append(f"style: duration {duration} must be in sentence 1")
    return {"passed": not missing and sentence_style, "missing": missing, "optional_missing": optional_missing, "word_count": word_count, "word_limit": word_limit, "word_count_warning": word_warning, "under_45_words": not word_warning, "sentence_count": sentence_count, "sentence_style": sentence_style}


def check_facts(messages: dict[str, str], fact: FactSheet) -> dict[str, Any]:
    return {lang: check_message(message, fact, lang) for lang, message in messages.items() if lang in LANGUAGE_CATALOG and message and message.strip()}


def check_backtranslation(backtranslated: str, fact: FactSheet) -> dict[str, Any]:
    return check_message(backtranslated, fact, "en", backtranslation=True)
