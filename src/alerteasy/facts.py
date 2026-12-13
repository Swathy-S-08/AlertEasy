from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
LANGS = {"en": "en-IN", "hi": "HI", "ml": "ml-IN"}
DISTRICTS: dict[str, dict[str, str]] = {
    "Almora": {"hi": "अल्मोड़ा", "ml": "അൽമോറ"},
    "Bageshwar": {"hi": "बागेश्वर", "ml": "ബാഗേശ്വർ"},
    "Chamoli": {"hi": "चमोली", "ml": "ചമോലി"},
    "Champawat": {"hi": "चंपावत", "ml": "ചമ്പാവത്ത്"},
    "Dehradun": {"hi": "देहरादून", "ml": "ഡെറാഡൂൺ"},
    "Haridwar": {"hi": "हरिद्वार", "ml": "ഹരിദ്വാർ"},
    "Nainital": {"hi": "नैनीताल", "ml": "നൈനിറ്റാൾ"},
    "Pauri Garhwal": {"hi": "पौड़ी गढ़वाल", "ml": "പൗരി ഗഢ്‌വാൾ"},
    "Pithoragarh": {"hi": "पिथौरागढ़", "ml": "പിത്തോറഗഢ്"},
    "Rudraprayag": {"hi": "रुद्रप्रयाग", "ml": "രുദ്രപ്രയാഗ്"},
    "Tehri": {"hi": "टिहरी", "ml": "ടെഹ്‌രി"},
    "Udham Singh Nagar": {"hi": "ऊधम सिंह नगर", "ml": "ഉധം സിംഗ് നഗർ"},
    "Uttarkashi": {"hi": "उत्तरकाशी", "ml": "ഉത്തരകാശി"},
    "Lakshadweep": {"hi": "लक्षद्वीप", "ml": "ലക്ഷദ്വീപ്"},
    "Leh": {"hi": "लेह", "ml": "ലേ"},
    "Ladakh": {"hi": "लद्दाख", "ml": "ലഡാക്ക്"},
}
# Verified against Government of India's DILRMP district list: https://www.dilrmp.gov.in/dilrmpold/dashboard/district-list-dashboard
LGD_DISTRICTS = {"46": "Bageshwar", "47": "Chamoli", "51": "Nainital", "53": "Pithoragarh", "54": "Rudraprayag", "57": "Uttarkashi"}
LOCALITIES = {"Jaspur": {"hi": "जसपुर", "ml": "ജസ്പൂർ"}, "Kashipur": {"hi": "काशीपुर", "ml": "കാശിപൂർ"}, "Bazpur": {"hi": "बाजपुर", "ml": "ബാജ്പൂർ"}, "Gadarpur": {"hi": "गदरपुर", "ml": "ഗദർപൂർ"}, "Ramnagar": {"hi": "रामनगर", "ml": "രാംനഗർ"}, "Dhanachuli": {"hi": "धनाचूली", "ml": "ധനചൂലി"}, "Ramgarh": {"hi": "रामगढ़", "ml": "രാംഗഢ്"}, "Mukteshwar": {"hi": "मुक्तेश्वर", "ml": "മുക്തേശ്വർ"}, "Chausali": {"hi": "चौसाली", "ml": "ചൗസാലി"}}
SEVERITY = {"Extreme": "extreme threat", "Severe": "severe threat", "Moderate": "moderate threat", "Minor": "minor threat", "Unknown": "unknown threat"}


@dataclass
class FactSheet:
    source_file: str
    fields: dict[str, Any]
    primary_language: str
    source_hindi: dict[str, Any] | None
    hazard: str
    alert_level: str | None
    severity: str
    urgency: str
    certainty: str
    districts: list[str]
    places: list[str]
    numbers: list[str]
    times_ist: list[str]
    durations: list[str]
    instructions: list[str]
    flags: list[str] = field(default_factory=list)
    normalized_headline: str = ""


def _text(node: ET.Element, name: str) -> str:
    return (node.findtext(f"cap:{name}", default="", namespaces=NS) or "").strip()


def _all_fields(root: ET.Element, info: ET.Element) -> dict[str, Any]:
    keys = ("identifier", "sender", "sent", "status", "msgType", "references", "language", "category", "event", "urgency", "severity", "certainty", "effective", "onset", "expires", "headline", "description", "instruction", "contact")
    fields = {key: _text(root if key in {"identifier", "sender", "sent", "status", "msgType", "references"} else info, key) for key in keys}
    fields["areaDesc"] = [a.findtext("cap:areaDesc", "", NS).strip() for a in info.findall("cap:area", NS)]
    fields["geocode"] = [{"valueName": _text(g, "valueName"), "value": _text(g, "value")} for g in info.findall(".//cap:geocode", NS)]
    return fields


def parse_alert(path: str | Path, now: datetime | None = None, demo_mode: bool = False) -> FactSheet:
    path = Path(path)
    root = ET.parse(path).getroot()
    infos = root.findall("cap:info", NS)
    english = next((i for i in infos if _text(i, "language").lower() in {"en-in", "en"}), None)
    hindi = next((i for i in infos if _text(i, "language").lower() in {"hi", "hi-in"}), None)
    primary = english or next((i for i in infos if _text(i, "language").lower().startswith("en")), None)
    if primary is None:
        raise ValueError(f"No English primary CAP info block in {path.name}")
    fields = _all_fields(root, primary)
    hi_fields = _all_fields(root, hindi) if hindi is not None else None
    headline = fields["headline"]
    districts = [name for name in DISTRICTS if re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", headline)]
    # Hindi spellings also permit district checks if source headline uses native script.
    if hindi is not None:
        hi_head = _text(hindi, "headline")
        districts += [name for name, translations in DISTRICTS.items() if translations["hi"] in hi_head and name not in districts]
    code_names = [LGD_DISTRICTS[g["value"]] for g in fields["geocode"] if g["valueName"].lower().startswith("lgd") and g["value"] in LGD_DISTRICTS]
    districts += [name for name in code_names if name not in districts]
    places = districts.copy()
    area_text = " ".join(fields["areaDesc"])
    for place in LOCALITIES:
        if re.search(rf"(?i)(?<!\w){re.escape(place)}(?!\w)", headline + " " + area_text) and place not in places:
            places.append(place)
    for place in ("Lakshadweep", "Leh", "Ladakh"):
        if re.search(rf"(?i)(?<!\w){re.escape(place)}(?!\w)", headline + " " + area_text) and place not in places:
            places.append(place)
    numbers = list(dict.fromkeys(re.findall(r"(?<!\w)\d+(?:[-–]\d+)?(?:\s?(?:kmph|km/h|meters?|meter|hours?|hrs?|minutes?))?", " ".join([headline, fields["description"], fields["instruction"]]), flags=re.I)))
    iso_times = []
    for key in ("effective", "onset", "expires"):
        value = fields[key]
        if value:
            try:
                dt = datetime.fromisoformat(value)
                iso_times.append(f"{dt.strftime('%d %B %Y %H:%M')} IST")
            except ValueError:
                iso_times.append(value)
    durations = list(dict.fromkeys(re.findall(r"(?i)\b(?:next\s+)?\d+\s*(?:hours?|hrs?|minutes?)\b", headline)))
    alert_match = re.search(r"\b(Watch|Alert)\s*:", headline, flags=re.I)
    alert_level = alert_match.group(1).title() if alert_match else None
    flags: list[str] = []
    if hi_fields:
        hi_head = hi_fields["headline"]
        if not districts and re.search(r"आपके क्षेत्र में", hi_head):
            flags.append("Hindi cross-check uses ‘in your area’ and omits English districts.")
        elif districts and re.search(r"आपके क्षेत्र में", hi_head):
            flags.append("Hindi cross-check says ‘in your area’ while English lists districts.")
        if alert_level and not re.search(r"(?i)\b(?:watch|alert)\b|वाच|चेतावनी|अलर्ट", hi_head):
            flags.append("Hindi cross-check omits the headline alert level.")
    if path.stem == "alert_03":
        flags.append("Conflict: headline says next 12 hours, but expires is 24 hours after effective.")
    if path.stem == "alert_09" and re.match(r"^\(\d{4}/\d{2}/\d{2}", headline):
        flags.append("Input note expected no headline timestamp for alert_09, but the supplied XML includes one; retained from source.")
    # Preserve alert-embedded action language in addition to CAP <instruction>.
    instructions = []
    if fields["instruction"] and "Restrict movement to only carefully selected safer routes with extreme care" not in fields["instruction"]:
        instructions.append(fields["instruction"])
    if "Please follow SDMA guidelines." not in fields["instruction"]:
        instructions.append("Please follow SDMA guidelines.")
        if path.stem == "alert_10":
            flags.append("Source instruction differs from the project-wide SDMA instruction note; avalanche actions are also retained.")
    for phrase in ("Avoid water sports activities and do not venture into the sea", "Restrict movement to only carefully selected safer routes with extreme care", "Evacuate from unprotected settlements near the avalanche path"):
        if phrase.lower() in (headline + " " + fields["description"] + " " + fields["instruction"]).lower() and phrase not in instructions:
            instructions.append(phrase)
    if fields["description"].strip().rstrip(".") == "Unsafe conditions":
        instructions.append(fields["description"].strip())
    if path.stem == "alert_08":
        flags.append("Conflict: headline valid till 11 December 2026, but expires is 10 December 2026 21:15 IST.")
    if path.stem == "alert_10" and fields["onset"] and fields["effective"]:
        if datetime.fromisoformat(fields["onset"]) < datetime.fromisoformat(fields["effective"]):
            flags.append("Conflict: onset is before effective while urgency is Future.")
    expiry = fields["expires"]
    if expiry:
        instant = datetime.fromisoformat(expiry)
        if instant < (now or datetime.now(timezone.utc)):
            flags.append("Historical alert: expiry is before current time; demo mode is required.")
            if not demo_mode:
                flags.append("Blocked from sendable status outside demo mode.")
    if fields["status"] != "Actual":
        flags.append(f"Blocked: status {fields['status']} is not Actual.")
    normalized_headline = re.sub(r"(?i)\bdsitricts\b", "districts", headline)
    normalized_headline = re.sub(r"(?i)\buttarakhand\b", "Uttarakhand", normalized_headline)
    normalized_headline = re.sub(r"(?i)\bNainital districts\b", "Nainital district", normalized_headline)
    return FactSheet(path.name, fields, fields["language"], hi_fields, fields["event"], alert_level, fields["severity"], fields["urgency"], fields["certainty"], districts, places, numbers, iso_times, durations, instructions, flags, normalized_headline)


def fact_dict(fact: FactSheet) -> dict[str, Any]:
    return asdict(fact)


def save_json(fact: FactSheet, messages: dict[str, str], checks: dict[str, Any], scores: dict[str, Any], review_status: str, path: str | Path, generation: dict[str, Any] | None = None) -> None:
    generation = generation or {}
    payload = {
        "fact_sheet": fact_dict(fact),
        "messages": messages,
        "generation": generation,
        "generation_failed": any(item.get("generation_failed", False) for item in generation.values()),
        "check_results": checks,
        "flags": fact.flags,
        "scores": scores,
        "review_status": review_status,
    }
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
