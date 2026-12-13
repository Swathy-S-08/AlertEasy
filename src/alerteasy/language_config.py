from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import dotenv

dotenv.load_dotenv(Path(__file__).resolve().parents[2] / ".env")


LANGUAGE_CATALOG: dict[str, dict[str, Any]] = {
    "en": {
        "name": "English", "digits": "0123456789", "readability": "flesch",
        "certainty": {"very likely": ["very likely"], "likely": ["likely", "very likely"], "possible": ["may", "possible", "possibly"]},
        "scope": {"few places": ["at a few places"], "isolated places": ["at isolated places"]},
        "sentence_guidance": "Use: '{level}: {hazard} is {certainty} {scope} in {places} in the next {duration}, until {expiry}.' Put the alert level first and use 'until', not 'expiring'.",
    },
    "hi": {
        "name": "Hindi", "digits": "०१२३४५६७८९", "readability": "sentence_proxy",
        "certainty": {"very likely": ["बहुत अधिक संभावना है", "होने की बहुत अधिक संभावना"], "likely": ["संभावना है", "संभव है"], "possible": ["संभावना है", "हो सकता है"]},
        "scope": {"few places": ["कुछ स्थानों पर", "कुछ जगहों पर"], "isolated places": ["छिटपुट स्थानों पर", "अलग-अलग स्थानों पर"]},
        "sentence_guidance": "Write exactly 3 short sentences. Sentence 1: alert level, districts, scope, duration, hazard and certainty; do not put expiry here. Sentence 2: copy the supplied update-and-expiry sentence exactly. Sentence 3: the instruction.",
    },
    "ml": {
        "name": "Malayalam", "digits": "൦൧൨൩൪൫൬൭൮൯", "readability": "sentence_proxy",
        "certainty": {"very likely": ["വളരെ സാധ്യത"], "likely": ["സാധ്യത"], "possible": ["ആകാം", "സാധ്യമാണ്"]},
        "scope": {"few places": ["ചില സ്ഥലങ്ങളിൽ"], "isolated places": ["ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ"]},
        "sentence_guidance": "Use normal Malayalam word order and finish the first sentence with the expiry phrase.",
    },
}


def target_languages() -> list[str]:
    raw = os.environ.get("TARGET_LANGUAGES", "en,hi")
    selected = [part.strip() for part in raw.split(",") if part.strip()]
    unknown = [lang for lang in selected if lang not in LANGUAGE_CATALOG]
    if unknown:
        raise ValueError(f"No language configuration for: {', '.join(unknown)}")
    if not selected:
        raise ValueError("TARGET_LANGUAGES must contain at least one language code")
    return selected


def digits_to_ascii(text: str) -> str:
    return text.translate(str.maketrans("०१२३४५६७८९൦൧൨൩൪൫൬൭൮൯", "01234567890123456789"))


def headline_scope_and_certainty(headline: str) -> tuple[str | None, str | None]:
    body = re.sub(r"^\s*\(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}\s*\)\s*", "", headline)
    certainty = next((phrase for phrase in ("very likely", "likely", "possible") if re.search(rf"\b{re.escape(phrase)}\b", body, re.I)), None)
    scope = next((phrase for phrase in ("at a few places", "at isolated places", "at a few isolated places") if phrase in body.casefold()), None)
    return certainty, scope
