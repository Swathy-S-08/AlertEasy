"""RSS feed parsing, gating, parser fallback, and district-list checks for live mode."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from src.alerts import Alert, CAP_NS, LANGUAGES, _extract_places, _format_cap_time, rewrite_alert
from src.fidelity import (
    ContactItem,
    SourceInstruction,
    extract_contacts,
    extract_source_instructions,
    finalize_message,
)
from src.queue_db import parse_timestamp

GENERIC_AREA_PHRASES = {
    "",
    "isolated places",
    "at isolated places",
    "few places",
    "a few places",
    "some places",
    "unknown",
    "na",
    "n/a",
    "nil",
    "none",
}


@dataclass
class RssItem:
    identifier: str
    title: str
    link: str
    pub_date: Optional[datetime]
    pub_date_raw: str


@dataclass
class ParsedLiveAlert:
    alert: Alert
    cap_status: str
    msg_type: str
    urgency: str
    expires_at: str
    referenced_ids: List[str]
    source_languages: List[str]
    primary_language: str
    english_is_translation: bool
    district_list: List[str]
    no_districts_named: bool
    fact_sheet: str
    extra_flags: List[str] = field(default_factory=list)
    effective_at: str = ""
    contact_raw: str = ""
    source_instructions: List[SourceInstruction] = field(default_factory=list)
    contacts: List[ContactItem] = field(default_factory=list)


def extract_identifier_from_link(link: str) -> str:
    """Extract `<id>` from a Sachet link like `.../FetchXMLFile?identifier=<id>`."""
    raw = (link or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    vals = parse_qs(parsed.query).get("identifier")
    if vals and vals[0].strip():
        return vals[0].strip()
    match = re.search(r"identifier=([^&\s]+)", raw)
    return match.group(1).strip() if match else ""


def _parse_pub_date(pub_raw: str) -> Optional[datetime]:
    raw = (pub_raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def parse_rss_items(rss_xml: str | bytes) -> List[RssItem]:
    """Parse alert items from NDMA Sachet RSS XML or its HTML-rendered `<dd>/<dt>` feed."""
    text = rss_xml.decode("utf-8", errors="replace") if isinstance(rss_xml, (bytes, bytearray)) else rss_xml
    items: List[RssItem] = []

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        root = None

    if root is not None:
        for elem in root.findall(".//item"):
            title = (elem.findtext("title") or "").strip()
            link = (elem.findtext("link") or "").strip()
            pub_raw = (elem.findtext("pubDate") or "").strip()
            ident = extract_identifier_from_link(link)
            items.append(
                RssItem(
                    identifier=ident,
                    title=title,
                    link=link,
                    pub_date=_parse_pub_date(pub_raw),
                    pub_date_raw=pub_raw,
                )
            )
        if items:
            return items

    # Fallback for Sachet's HTML-rendered RSS view (<dd><a href="...FetchXMLFile?identifier=...">...</a></dd><dt>...<span class="comments">pubDate</span></dt>).
    pattern = re.compile(
        r'<dd>\s*<a\s+href="([^"]+)"[^>]*>(.*?)</a>\s*</dd>\s*<dt>.*?<span[^>]*class="comments"[^>]*>(.*?)</span>',
        flags=re.DOTALL | re.IGNORECASE,
    )
    for link_raw, title_raw, pub_raw in pattern.findall(text):
        link = html.unescape(link_raw).strip()
        title = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", title_raw)).split())
        pub_clean = html.unescape(pub_raw).strip()
        items.append(
            RssItem(
                identifier=extract_identifier_from_link(link),
                title=title,
                link=link,
                pub_date=_parse_pub_date(pub_clean),
                pub_date_raw=pub_clean,
            )
        )
    return items


NO_PLACE_PHRASES = (
    "आपके जनपद",
    "आपके क्षेत्र",
    "आपके इलाक",
    "उक्त जनपदों",
    "उक्त जिलों",
    "जिलों के",
    "your district",
    "your area",
    "near you",
    "said districts",
    "over in next",
)

_MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def extract_id_timestamp_utc(identifier: str) -> Optional[datetime]:
    """Parse first 13 digits of a Sachet CAP ID as a millisecond UTC timestamp if plausible."""
    match = re.search(r"(\d{13})", identifier or "")
    if not match:
        return None
    ms = int(match.group(1))
    # Plausible range: 2020-01-01 to 2040-01-01 in ms
    if not (1_577_836_800_000 <= ms <= 2_208_988_800_000):
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def get_id_age_hours(identifier: str, now: Optional[datetime] = None) -> Optional[float]:
    """Return age in hours from the 13-digit ID millisecond timestamp, or None if unavailable."""
    dt = extract_id_timestamp_utc(identifier)
    if dt is None:
        return None
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return (ref - dt).total_seconds() / 3600.0


def matches_issuer_suffix(
    identifier: str,
    regions: Sequence[str],
    region_suffixes: Optional[Dict[str, str]] = None,
) -> bool:
    """Return True if `identifier` ends with any configured region's issuer_suffix."""
    region_list = [r.strip() for r in regions if r and r.strip()]
    if not region_list or not region_suffixes:
        return True
    suffix_map = {k.strip().lower(): str(v).strip() for k, v in region_suffixes.items() if str(v).strip()}
    expected = [suffix_map[r.lower()] for r in region_list if r.lower() in suffix_map]
    if not expected:
        return True
    clean_id = (identifier or "").strip()
    # Handle IDs like IN-1797065753009040_40 or 1798062143021009
    base_id = clean_id.split("_", 1)[0]
    return any(base_id.endswith(suf) for suf in expected)


def format_dates_in_words(text: str) -> str:
    """Convert numeric dates like DD.MM.YYYY, DD/MM/YYYY, or YYYY/MM/DD into '11 December 2026'."""

    def _fmt(day: int, month: int, year: int) -> Optional[str]:
        if 1 <= month <= 12 and 1 <= day <= 31 and 2000 <= year <= 2100:
            return f"{day} {_MONTH_NAMES[month]} {year}"
        return None

    def _repl_dmy(m: re.Match[str]) -> str:
        res = _fmt(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return res if res is not None else m.group(0)

    def _repl_ymd(m: re.Match[str]) -> str:
        res = _fmt(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        return res if res is not None else m.group(0)

    out = re.sub(r"\b(20\d{2})[./-](\d{1,2})[./-](\d{1,2})\b", _repl_ymd, text)
    out = re.sub(r"\b(\d{1,2})[./-](\d{1,2})[./-](20\d{2})\b", _repl_dmy, out)
    return out


def _region_terms(
    regions: Sequence[str],
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
) -> List[str]:
    terms: List[str] = []
    dist_map = {k.strip().lower(): v for k, v in (region_districts or {}).items()}
    for reg in regions:
        r_clean = reg.strip()
        if not r_clean:
            continue
        terms.append(r_clean.lower())
        for d in dist_map.get(r_clean.lower(), ()):
            d_clean = d.strip().lower()
            if d_clean:
                terms.append(d_clean)
    return terms


def _has_explicit_place_phrase(headline: str) -> bool:
    """Heuristic: does the headline name a specific district/place (even outside target region)?"""
    if re.search(r"\b(?:over|in)\s+[A-Z][a-zA-Z\-]{2,}", headline):
        return True
    if re.search(r"(?:जिले|जिलों|जनपद|जनपदों)\s*(?:में|के)", headline):
        # Exclude generic "आपके जनपद" / "जिलों के" when no district precedes it
        if any(p in headline for p in ("आपके जनपद", "जिलों के")):
            return False
        return True
    return False


def classify_headline_region(
    headline: str,
    regions: Sequence[str],
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
) -> str:
    """Classify a headline's region fit as 'match', 'ambiguous', or 'no_match'."""
    region_list = [r.strip() for r in regions if r and r.strip()]
    if not region_list:
        return "match"

    text = (headline or "").lower()
    terms = _region_terms(region_list, region_districts)
    if any(t in text for t in terms):
        return "match"

    if any(p in text for p in NO_PLACE_PHRASES):
        return "ambiguous"

    if not _has_explicit_place_phrase(headline or ""):
        return "ambiguous"

    return "no_match"


def matches_hazard_filter(headline: str, hazard_keywords: Sequence[str]) -> bool:
    """Return True if `headline` matches configured hazard keywords."""
    text = (headline or "").lower()
    hazard_list = [k.strip().lower() for k in hazard_keywords if k and k.strip()]
    return True if not hazard_list else any(k in text for k in hazard_list)


def matches_headline_filter(
    headline: str,
    regions: Sequence[str],
    hazard_keywords: Sequence[str],
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
) -> bool:
    """Return True if `headline` matches configured region (or its districts) and hazard keywords."""
    return (
        classify_headline_region(headline, regions, region_districts) == "match"
        and matches_hazard_filter(headline, hazard_keywords)
    )


def matches_xml_region(
    parsed: "ParsedLiveAlert",
    regions: Sequence[str],
    region_districts: Optional[Dict[str, Sequence[str]]] = None,
) -> bool:
    """Check whether a downloaded CAP alert belongs to the configured region(s) via <sender> or <areaDesc>."""
    region_list = [r.strip() for r in regions if r and r.strip()]
    if not region_list:
        return True
    terms = _region_terms(region_list, region_districts)
    haystack = " ".join(
        [
            parsed.alert.alert_source,
            parsed.alert.area_description,
            parsed.alert.places,
            " ".join(parsed.district_list),
            parsed.alert.warning_message,
        ]
    ).lower()
    return any(t in haystack for t in terms)


def _normalize_lang(code: str) -> str:
    raw = (code or "").strip().lower()
    if not raw:
        return ""
    return raw.split("-", 1)[0].split("_", 1)[0]


def _parse_references(references_text: str) -> List[str]:
    refs: List[str] = []
    for group in (references_text or "").split():
        parts = [p.strip() for p in group.split(",") if p.strip()]
        if len(parts) >= 2:
            refs.append(parts[1])
        elif parts:
            refs.append(parts[0])
    return refs


def _split_districts(text: str) -> List[str]:
    """Split a comma/and separated district list without truncating or inventing names."""
    cleaned = (text or "").strip().rstrip(".,;")
    if not cleaned:
        return []
    cleaned = re.sub(r"\bdistricts?\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bdsitricts?\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bof\s+[A-Za-z][A-Za-z\s]+$", "", cleaned).strip()
    cleaned = re.sub(r"\band\s+adjoining\s+areas\b", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = cleaned.replace(" and ", ", ")
    parts = [p.strip(" ,.;") for p in cleaned.split(",")]
    seen = set()
    out: List[str] = []
    for p in parts:
        low = p.lower()
        if not p or low in GENERIC_AREA_PHRASES or re.fullmatch(r"\d+", p):
            continue
        if low not in seen:
            seen.add(low)
            out.append(p)
    return out


def _extract_district_list(headline: str, area_description: str) -> List[str]:
    """Extract all named districts/places from headline and areaDesc; never invent any."""
    # Prefer the explicit list in headline ("over X, Y, Z districts in next ...").
    places = _extract_places(headline, "")
    if places:
        districts = _split_districts(places)
        if districts:
            return districts

    # If areaDesc is like "5 districts of Uttarakhand" or "isolated places", don't treat it as district names.
    area_clean = (area_description or "").strip()
    if not area_clean or area_clean.lower() in GENERIC_AREA_PHRASES:
        return []
    if re.fullmatch(r"\d+\s+districts?\s+of\s+.+", area_clean, flags=re.IGNORECASE):
        return []
    return _split_districts(area_clean)


def check_districts_present(text: str, districts: Sequence[str]) -> Tuple[bool, List[str]]:
    """Verify every named district appears in `text` (case-insensitive)."""
    if not districts:
        return True, []
    low = (text or "").lower()
    missing = [d for d in districts if d.lower() not in low]
    return len(missing) == 0, missing


def ensure_full_districts_in_message(
    body: str,
    districts: Sequence[str],
    language: str = "English",
) -> str:
    """Keep the body concise while ensuring every district appears without English 'Areas:' in Hindi/Malayalam."""
    if not districts:
        return body.strip()
    ok, missing = check_districts_present(body, districts)
    if ok:
        return body.strip()
    joined = ", ".join(districts)
    if language == "हिन्दी":
        prefix = f"प्रभावित क्षेत्र: {joined}।"
    elif language == "മലയാളം":
        prefix = f"ബാധിത പ്രദേശങ്ങൾ: {joined}."
    else:
        prefix = f"Areas: {joined}."
    return f"{prefix} {body.strip()}".strip() if missing else body.strip()


def _pick_primary_info(
    infos: List[ET.Element],
    allowed_languages: Sequence[str],
) -> Tuple[Optional[ET.Element], str, bool]:
    """Pick English `<cap:info>` if present, else Hindi, else first allowed block."""
    allowed = {_normalize_lang(l) for l in allowed_languages if l and l.strip()}
    by_lang: List[Tuple[str, ET.Element]] = []
    for info in infos:
        raw_lang = (info.findtext("cap:language", "", CAP_NS) or "").strip()
        norm = _normalize_lang(raw_lang)
        by_lang.append((norm, info))

    for norm, info in by_lang:
        if norm == "en" and (not allowed or "en" in allowed):
            return info, "en", False
    for norm, info in by_lang:
        if norm == "hi" and (not allowed or "hi" in allowed):
            return info, "hi", True
    for norm, info in by_lang:
        if norm and (not allowed or norm in allowed):
            return info, norm, True
    return None, "", False


def parse_cap_alert_bytes(
    xml_bytes: bytes,
    source_file: str = "live.xml",
    allowed_languages: Sequence[str] = ("en", "hi", "ml"),
) -> ParsedLiveAlert:
    """Parse CAP 1.2 XML bytes with non-English fallback and missing-location flagging."""
    root = ET.fromstring(xml_bytes)
    infos = root.findall("cap:info", CAP_NS)
    source_languages = sorted(
        {
            _normalize_lang(info.findtext("cap:language", "", CAP_NS) or "")
            for info in infos
            if (info.findtext("cap:language", "", CAP_NS) or "").strip()
        }
    )

    primary, primary_lang, eng_is_translation = _pick_primary_info(infos, allowed_languages)
    if primary is None:
        # Still capture top-level metadata so gate_alert can report the disallowed language cleanly.
        primary = infos[0] if infos else None
        primary_lang = _normalize_lang(primary.findtext("cap:language", "", CAP_NS) or "") if primary is not None else ""
        eng_is_translation = primary_lang != "en"

    hi_info = next(
        (i for i in infos if _normalize_lang(i.findtext("cap:language", "", CAP_NS) or "") == "hi"),
        None,
    )

    if primary is not None:
        area = primary.find("cap:area", CAP_NS)
        area_desc = (area.findtext("cap:areaDesc", "", CAP_NS) or "").strip() if area is not None else ""
        altitude = (area.findtext("cap:altitude", "", CAP_NS) or "").strip() if area is not None else ""
        headline = (primary.findtext("cap:headline", "", CAP_NS) or "").strip()
        description = (primary.findtext("cap:description", "", CAP_NS) or "").strip()
        instruction = (primary.findtext("cap:instruction", "", CAP_NS) or "").strip()
        contact_raw = (primary.findtext("cap:contact", "", CAP_NS) or "").strip()
        severity = (primary.findtext("cap:severity", "", CAP_NS) or "").strip()
        urgency = (primary.findtext("cap:urgency", "", CAP_NS) or "").strip()
        disaster_type = (primary.findtext("cap:event", "", CAP_NS) or "").strip()
        effective_raw = (primary.findtext("cap:effective", "", CAP_NS) or "").strip()
        expires_raw = (primary.findtext("cap:expires", "", CAP_NS) or "").strip()
    else:
        area_desc = altitude = headline = description = instruction = contact_raw = ""
        severity = urgency = disaster_type = effective_raw = expires_raw = ""

    hindi_headline = (
        (hi_info.findtext("cap:headline", "", CAP_NS) or "").strip() if hi_info is not None else ""
    )

    places = _extract_places(headline, area_desc) if primary_lang == "en" else ""
    district_list = _extract_district_list(headline, area_desc)
    no_districts_named = len(district_list) == 0

    src_instructions = extract_source_instructions(
        instruction=instruction,
        description=description,
        headline=headline,
    )
    contacts = extract_contacts(
        headline=headline,
        description=description,
        instruction=instruction,
        contact=contact_raw,
    )

    fact_lines: List[str] = [
        f"Source languages: {', '.join(source_languages) if source_languages else 'unknown'}",
        f"Primary source: {primary_lang or 'unknown'}",
    ]
    if eng_is_translation and primary_lang:
        fact_lines.append(
            f"Primary source language is {primary_lang} (no English info block); English output is a translation."
        )
    if no_districts_named:
        fact_lines.append("Location flag: no districts named")
    else:
        fact_lines.append(f"Districts ({len(district_list)}): {', '.join(district_list)}")
    if src_instructions:
        inst_summary = " | ".join(f"[{si.origin}] {si.text}" for si in src_instructions)
        fact_lines.append(f"source_instructions: {inst_summary}")
    if contacts:
        contacts_summary = " | ".join(f"{c.number} ({c.context})" for c in contacts)
        fact_lines.append(f"contacts: {contacts_summary}")

    extra_flags: List[str] = []
    if no_districts_named:
        extra_flags.append("no districts named")

    alert = Alert(
        identifier=(root.findtext("cap:identifier", "", CAP_NS) or "").strip(),
        alert_source=(root.findtext("cap:sender", "", CAP_NS) or "").strip(),
        severity=severity or "Unknown",
        disaster_type=disaster_type or "Alert",
        area_description=area_desc,
        places=places,
        effective_start_time=_format_cap_time(effective_raw),
        effective_end_time=_format_cap_time(expires_raw),
        warning_message=headline or description,
        description=description,
        instruction=instruction,
        altitude=altitude,
        sent=_format_cap_time(root.findtext("cap:sent", "", CAP_NS) or ""),
        hindi_headline=hindi_headline,
        source_file=source_file,
    )

    return ParsedLiveAlert(
        alert=alert,
        cap_status=(root.findtext("cap:status", "", CAP_NS) or "").strip(),
        msg_type=(root.findtext("cap:msgType", "", CAP_NS) or "Alert").strip() or "Alert",
        urgency=urgency or "Unknown",
        expires_at=expires_raw,
        referenced_ids=_parse_references(root.findtext("cap:references", "", CAP_NS) or ""),
        source_languages=source_languages,
        primary_language=primary_lang,
        english_is_translation=eng_is_translation,
        district_list=district_list,
        no_districts_named=no_districts_named,
        fact_sheet="\n".join(fact_lines),
        extra_flags=extra_flags,
        effective_at=effective_raw,
        contact_raw=contact_raw,
        source_instructions=src_instructions,
        contacts=contacts,
    )


def gate_alert(
    parsed: ParsedLiveAlert,
    allowed_languages: Sequence[str] = ("en", "hi", "ml"),
    now: Optional[datetime] = None,
    *,
    ignore_expiry: bool = False,
) -> Tuple[bool, str]:
    """Gate an alert before ingestion. Returns `(allowed, skip_reason)`."""
    if parsed.cap_status.strip().lower() != "actual":
        return False, f"skipped_status:{parsed.cap_status or 'empty'}"

    allowed = {_normalize_lang(l) for l in allowed_languages if l and l.strip()}
    if allowed and not any(lang in allowed for lang in parsed.source_languages):
        return False, f"skipped_language:{','.join(parsed.source_languages) or 'none'}"

    if not ignore_expiry:
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        exp_dt = parse_timestamp(parsed.expires_at)
        if exp_dt is not None and exp_dt <= ref:
            return False, "skipped_expired"

    return True, ""


def _hazard_body_without_hardcoded_instructions(alert: Alert, lang_idx: int) -> str:
    """Build hazard summary body; for avalanche/cyclone strip hardcoded instructions so source_instructions drive them."""
    msg = alert.warning_message or ""
    low = msg.lower()
    if "avalanche" in low:
        match = re.search(
            r"(low|medium|high)\s+danger\s+level.*?(?:above\s+)?(\d+)\s*met\w*.*?next\s+(\d+)\s+hours",
            msg,
            flags=re.IGNORECASE,
        )
        level, height, hours = match.groups() if match else ("medium", alert.altitude or "4200", "24")
        hi_level = {"low": "कम", "medium": "मध्यम", "high": "उच्च"}[level.lower()]
        ml_level = {"low": "കുറവ്", "medium": "മിതം", "high": "ഉയർന്നത്"}[level.lower()]
        if lang_idx == 0:
            desc = f" {alert.description.strip()}" if alert.description.strip() else ""
            return f"An avalanche with {level.lower()} danger level is likely above {height} metres in the next {hours} hours.{desc}".strip()
        if lang_idx == 1:
            return f"अगले {hours} घंटों में {height} मीटर से ऊपर {hi_level} खतरे के स्तर वाला हिमस्खलन होने की संभावना है।"
        return f"അടുത്ത {hours} മണിക്കൂറിൽ {height} മീറ്ററിന് മുകളിൽ {ml_level} അപകടനിലയുള്ള ഹിമപാതത്തിന് സാധ്യതയുണ്ട്."

    _places, drafts = rewrite_alert(alert)
    body = drafts[lang_idx]
    # Remove any hardcoded SDMA/sea-avoidance suffix so finalize_message adds only this alert's source_instructions.
    for suffix in (
        "Please follow SDMA guidelines.",
        "कृपया SDMA के दिशानिर्देशों का पालन करें।",
        "ദയവായി SDMA നിർദ്ദേശങ്ങൾ പാലിക്കുക.",
        "Avoid water sports and do not enter the sea.",
        "जल खेलों से बचें और समुद्र में न जाएं।",
        "ജലകായിക വിനോദങ്ങൾ ഒഴിവാക്കുക, കടലിൽ ഇറങ്ങരുത്.",
    ):
        body = body.replace(suffix, "").strip()
    return body


def build_baseline_drafts_for_live(parsed: ParsedLiveAlert) -> List[str]:
    """Generate baseline trilingual drafts using ONLY this alert's source_instructions, contacts, and valid-until."""
    out: List[str] = []
    for idx, lang in enumerate(LANGUAGES):
        body = _hazard_body_without_hardcoded_instructions(parsed.alert, idx)
        body = format_dates_in_words(body)
        if parsed.district_list:
            body = ensure_full_districts_in_message(body, parsed.district_list, language=lang)
        repaired, _additions, _report = finalize_message(
            draft_text=body,
            language=lang,
            source_instructions=parsed.source_instructions,
            contacts=parsed.contacts,
            expires_iso=parsed.expires_at,
            effective_iso=parsed.effective_at,
            headline=parsed.alert.warning_message,
        )
        out.append(repaired)
    return out
