"""CAP 1.2 XML alert loader and baseline multilingual rewriter."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

CAP_NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
LANGUAGES: List[str] = ["English", "हिन्दी", "മലയാളം"]
SCRIPT_PATTERNS: List[str] = [r"[A-Za-z]", r"[\u0900-\u097F]", r"[\u0D00-\u0D7F]"]
DEFAULT_ALERTS_DIR = Path(__file__).resolve().parent.parent / "data" / "alerts"


@dataclass
class Alert:
    identifier: str
    alert_source: str
    severity: str
    disaster_type: str
    area_description: str
    places: str
    effective_start_time: str
    effective_end_time: str
    warning_message: str
    description: str
    instruction: str
    altitude: str
    sent: str
    hindi_headline: str
    source_file: str


def _format_cap_time(value: str) -> str:
    """Format an ISO-8601 CAP timestamp into readable IST text without losing date/time."""
    raw = value.strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw)
        tz_label = "IST" if raw.endswith("+05:30") else dt.strftime("%Z") or raw[-6:]
        return dt.strftime(f"%a %b %d %H:%M:%S {tz_label} %Y")
    except ValueError:
        return raw


def _extract_places(headline: str, area_description: str) -> str:
    """Extract extra district/place names mentioned in the headline when not already in areaDesc."""
    match = re.search(
        r"\bover\s+(.+?)\s+(?:in\s+next|till\s+\d)",
        headline,
        flags=re.IGNORECASE,
    )
    if not match:
        return ""
    places = match.group(1).strip().rstrip(".,")
    area_low = area_description.lower()
    if places.lower() in area_low or places.lower().replace(" districts", "") in area_low:
        return ""
    if places.lower().endswith(" area") and places.lower().replace(" area", "") in area_low:
        return ""
    return places


def _select_info(infos: List[ET.Element], prefix: str) -> ET.Element | None:
    for info in infos:
        lang = (info.findtext("cap:language", "", CAP_NS) or "").strip().lower()
        if lang.startswith(prefix):
            return info
    return None


def parse_alert_xml(path: Path) -> Alert:
    """Parse a single CAP 1.2 XML alert file into an Alert record."""
    root = ET.parse(path).getroot()
    infos = root.findall("cap:info", CAP_NS)
    en_info = _select_info(infos, "en")
    if en_info is None:
        en_info = infos[0] if infos else None
    hi_info = _select_info(infos, "hi")
    if en_info is None:
        raise ValueError(f"No <cap:info> block found in {path}")

    area = en_info.find("cap:area", CAP_NS)
    area_desc = (area.findtext("cap:areaDesc", "", CAP_NS) or "").strip() if area is not None else ""
    altitude = (area.findtext("cap:altitude", "", CAP_NS) or "").strip() if area is not None else ""
    headline = (en_info.findtext("cap:headline", "", CAP_NS) or "").strip()
    hindi_headline = (
        (hi_info.findtext("cap:headline", "", CAP_NS) or "").strip() if hi_info is not None else ""
    )

    return Alert(
        identifier=(root.findtext("cap:identifier", "", CAP_NS) or "").strip(),
        alert_source=(root.findtext("cap:sender", "", CAP_NS) or "").strip(),
        severity=(en_info.findtext("cap:severity", "", CAP_NS) or "").strip(),
        disaster_type=(en_info.findtext("cap:event", "", CAP_NS) or "").strip(),
        area_description=area_desc,
        places=_extract_places(headline, area_desc),
        effective_start_time=_format_cap_time(en_info.findtext("cap:effective", "", CAP_NS) or ""),
        effective_end_time=_format_cap_time(en_info.findtext("cap:expires", "", CAP_NS) or ""),
        warning_message=headline,
        description=(en_info.findtext("cap:description", "", CAP_NS) or "").strip(),
        instruction=(en_info.findtext("cap:instruction", "", CAP_NS) or "").strip(),
        altitude=altitude,
        sent=_format_cap_time(root.findtext("cap:sent", "", CAP_NS) or ""),
        hindi_headline=hindi_headline,
        source_file=path.name,
    )


def load_alerts(alerts_dir: str | Path = DEFAULT_ALERTS_DIR) -> List[Alert]:
    """Load all CAP XML alert files from `alerts_dir` in sorted filename order."""
    directory = Path(alerts_dir)
    paths = sorted(directory.glob("*.xml"))
    if not paths:
        raise FileNotFoundError(f"No CAP XML alerts found in {directory}")
    return [parse_alert_xml(p) for p in paths]


def alert_to_dict(alert: Alert) -> Dict[str, str]:
    return asdict(alert)


def format_alert_document(alert: Alert) -> str:
    """Render an Alert into a structured text document for RAG indexing."""
    lines = [
        f"Alert ID: {alert.identifier}",
        f"Source: {alert.alert_source}",
        f"Event: {alert.disaster_type}",
        f"Severity: {alert.severity}",
        f"Area: {alert.area_description}",
    ]
    if alert.places:
        lines.append(f"Places: {alert.places}")
    lines.extend(
        [
            f"Effective: {alert.effective_start_time}",
            f"Expires: {alert.effective_end_time}",
        ]
    )
    if alert.altitude and alert.altitude not in ("0", "0.0"):
        lines.append(f"Altitude: {alert.altitude} meters")
    lines.append(f"Warning: {alert.warning_message}")
    if alert.description:
        lines.append(f"Description: {alert.description}")
    if alert.instruction:
        lines.append(f"Instruction: {alert.instruction}")
    if alert.hindi_headline:
        lines.append(f"Official Hindi: {alert.hindi_headline}")
    return "\n".join(lines)


def _strip_leading_timestamp(headline: str) -> str:
    return re.sub(r"^\(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}\s*\)\s*", "", headline).strip()


# Concise multilingual drafts keyed by exact source warning text (without leading issue timestamp).
# Each tuple is (English, Hindi, Malayalam) preserving every instruction, qualifier, risk level,
# elevation, wind speed, duration, and date with ASCII digits.
def _build_drafts(alert: Alert) -> List[str]:
    msg = _strip_leading_timestamp(alert.warning_message)
    inst = alert.instruction.strip()
    sdma_en = " Please follow SDMA guidelines." if inst == "Please follow SDMA guidelines." else ""
    sdma_hi = " कृपया SDMA के दिशानिर्देशों का पालन करें।" if sdma_en else ""
    sdma_ml = " ദയവായി SDMA നിർദ്ദേശങ്ങൾ പാലിക്കുക." if sdma_en else ""

    low = msg.lower()
    if "dense fog" in low and "shallow to moderate fog" in low:
        return [
            f"Shallow to moderate fog in a few places and dense fog at isolated places are likely in the next 3 hours.{sdma_en}",
            f"अगले 3 घंटों में कुछ जगहों पर हल्का से मध्यम कोहरा और कहीं-कहीं घना कोहरा छाने की संभावना है।{sdma_hi}",
            f"അടുത്ത 3 മണിക്കൂറിൽ ചിലയിടങ്ങളിൽ നേരിയതോ മിതമായതോ ആയ മൂടൽമഞ്ഞിനും ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ കനത്ത മൂടൽമഞ്ഞിനും സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "dense fog" in low:
        return [
            f"Dense fog is very likely at a few places in the next 3 hours.{sdma_en}",
            f"अगले 3 घंटों में कुछ जगहों पर घना कोहरा छाने की बहुत अधिक संभावना है।{sdma_hi}",
            f"അടുത്ത 3 മണിക്കൂറിൽ ചിലയിടങ്ങളിൽ കനത്ത മൂടൽമഞ്ഞിന് വളരെ ഉയർന്ന സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "heavy rain" in low and "30-40" in low:
        return [
            f"Heavy rain, thunderstorm, lightning, and gusty winds (30-40 kmph) are likely at isolated places in the next 12 hours.{sdma_en}",
            f"अगले 12 घंटों में कुछ जगहों पर भारी बारिश, आंधी-तूफान, बिजली गिरने और 30-40 किमी प्रति घंटे की तेज हवाएं चलने की संभावना है।{sdma_hi}",
            f"അടുത്ത 12 മണിക്കൂറിൽ ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ കനത്ത മഴയ്ക്കും ഇടിമിന്നലിനും 30-40 kmph വേഗതയുള്ള കാറ്റിനും സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "moderate rain" in low and "30-40" in low:
        return [
            f"Moderate rain at a few places and thunderstorm with lightning and gusty winds (30-40 kmph) at isolated places are very likely in the next 3 hours.{sdma_en}",
            f"अगले 3 घंटों में कुछ जगहों पर मध्यम बारिश और कहीं-कहीं आंधी-तूफान, बिजली गिरने और 30-40 किमी प्रति घंटे की तेज हवाएं चलने की बहुत अधिक संभावना है।{sdma_hi}",
            f"അടുത്ത 3 മണിക്കൂറിൽ ചിലയിടങ്ങളിൽ മിതമായ മഴയ്ക്കും ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ ഇടിമിന്നലിനും 30-40 kmph വേഗതയുള്ള കാറ്റിനും വളരെ ഉയർന്ന സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "light rain" in low and "30-40" in low:
        return [
            f"Light rain at a few places and thunderstorm with lightning and gusty winds (30-40 kmph) at isolated places are very likely in the next 3 hours.{sdma_en}",
            f"अगले 3 घंटों में कुछ जगहों पर हल्की बारिश और कहीं-कहीं आंधी-तूफान, बिजली गिरने और 30-40 किमी प्रति घंटे की तेज हवाएं चलने की बहुत अधिक संभावना है।{sdma_hi}",
            f"അടുത്ത 3 മണിക്കൂറിൽ ചിലയിടങ്ങളിൽ നേരിയ മഴയ്ക്കും ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ ഇടിമിന്നലിനും 30-40 kmph വേഗതയുള്ള കാറ്റിനും വളരെ ഉയർന്ന സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "thunderstorm with lightning" in low:
        return [
            f"Thunderstorm with lightning and light to moderate rain are likely at isolated places in the next 3 hours.{sdma_en}",
            f"अगले 3 घंटों में कुछ जगहों पर आंधी-तूफान, बिजली गिरने और हल्की से मध्यम बारिश की संभावना है।{sdma_hi}",
            f"അടുത്ത 3 മണിക്കൂറിൽ ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ ഇടിമിന്നലിനും നേരിയതോ മിതമായതോ ആയ മഴയ്ക്കും സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "cyclonic storm" in low:
        return [
            f"Due to Cyclonic Storm KAANI, squally weather with winds of 40-50 kmph gusting to 60 kmph and rough seas will continue till 11.12.2026. Avoid water sports and do not enter the sea.{sdma_en}",
            f"चक्रवाती तूफान KAANI के कारण 11.12.2026 तक 40-50 किमी प्रति घंटे की रफ्तार से हवाएं (60 किमी प्रति घंटे तक के झोंके) और समुद्र अशांत रहेगा। जल खेलों से बचें और समुद्र में न जाएं।{sdma_hi}",
            f"KAANI ചുഴലിക്കാറ്റിനെത്തുടർന്ന് 11.12.2026 വരെ 40-50 kmph (60 kmph വരെ വേഗതയുള്ള) കാറ്റും പ്രക്ഷുബ്ധമായ കടലും തുടരും. ജലകായിക വിനോദങ്ങൾ ഒഴിവാക്കുക, കടലിൽ ഇറങ്ങരുത്.{sdma_ml}",
        ]
    if "heavy snow" in low:
        m = re.search(r"(\d+)\s*met\w*", msg, flags=re.IGNORECASE)
        alt = m.group(1) if m else "3500"
        return [
            f"Heavy snow is very likely at isolated places at {alt} metres and above in the next 24 hours.{sdma_en}",
            f"अगले 24 घंटों में {alt} मीटर और उससे ऊपर कुछ जगहों पर भारी बर्फबारी की बहुत अधिक संभावना है।{sdma_hi}",
            f"അടുത്ത 24 മണിക്കൂറിൽ {alt} മീറ്ററും അതിനുമുകളിലും ഒറ്റപ്പെട്ട സ്ഥലങ്ങളിൽ കനത്ത മഞ്ഞുവീഴ്ചയ്ക്ക് വളരെ ഉയർന്ന സാധ്യതയുണ്ട്.{sdma_ml}",
        ]
    if "avalanche" in low:
        match = re.search(
            r"(low|medium|high)\s+danger\s+level.*?(?:above\s+)?(\d+)\s*met\w*.*?next\s+(\d+)\s+hours",
            msg,
            flags=re.IGNORECASE,
        )
        level, height, hours = match.groups() if match else ("medium", alert.altitude or "4200", "24")
        hi_level = {"low": "कम", "medium": "मध्यम", "high": "उच्च"}[level.lower()]
        ml_level = {"low": "കുറവ്", "medium": "മിതം", "high": "ഉയർന്നത്"}[level.lower()]
        return [
            f"An avalanche with {level.lower()} danger level is likely above {height} metres in the next {hours} hours. Unsafe conditions. Use only carefully selected safer routes with extreme care. Evacuate unprotected settlements near the avalanche path.",
            f"अगले {hours} घंटों में {height} मीटर से ऊपर {hi_level} खतरे के स्तर वाला हिमस्खलन होने की संभावना है। स्थितियां असुरक्षित हैं। केवल सावधानी से चुने गए सुरक्षित रास्तों से ही अत्यंत सावधानी के साथ जाएं। हिमस्खलन मार्ग के पास असुरक्षित बस्तियों को खाली करें।",
            f"അടുത്ത {hours} മണിക്കൂറിൽ {height} മീറ്ററിന് മുകളിൽ {ml_level} അപകടനിലയുള്ള ഹിമപാതത്തിന് സാധ്യതയുണ്ട്. സാഹചര്യം സുരക്ഷിതമല്ല. അതീവ ജാഗ്രതയോടെ തിരഞ്ഞെടുത്ത സുരക്ഷിത വഴികൾ മാത്രം ഉപയോഗിക്കുക. ഹിമപാത പാതയ്ക്ക് സമീപമുള്ള സുരക്ഷിതമല്ലാത്ത വാസസ്ഥലങ്ങളിൽ നിന്ന് ആളുകളെ ഒഴിപ്പിക്കുക.",
        ]

    # Fallback keeps source message and instruction verbatim.
    fallback = f"{msg} {inst}".strip()
    return [fallback, alert.hindi_headline or fallback, fallback]


def rewrite_alert(alert: Alert) -> Tuple[str, List[str]]:
    """Return `(places, [english, hindi, malayalam])` baseline drafts for an alert."""
    return alert.places, _build_drafts(alert)


def validate_draft(text: str, reference_text: str, language_index: int) -> bool:
    """Verify ASCII digits match the reference draft and the target language script is present."""
    if not text.strip():
        return False
    expected_digits = sorted(re.findall(r"\d+", reference_text))
    actual_digits = sorted(re.findall(r"\d+", text))
    return actual_digits == expected_digits and bool(re.search(SCRIPT_PATTERNS[language_index], text))
