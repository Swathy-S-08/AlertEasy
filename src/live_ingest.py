"""RSS feed parsing, gating, parser fallback, and district-list checks for live mode."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from src.alerts import Alert, CAP_NS, _extract_places, _format_cap_time, rewrite_alert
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


def matches_headline_filter(
    headline: str,
    regions: Sequence[str],
    hazard_keywords: Sequence[str],
) -> bool:
    """Return True if `headline` matches configured region and hazard keywords."""
    text = (headline or "").lower()
    region_list = [r.strip().lower() for r in regions if r and r.strip()]
    hazard_list = [k.strip().lower() for k in hazard_keywords if k and k.strip()]

    region_ok = True if not region_list else any(r in text for r in region_list)
    hazard_ok = True if not hazard_list else any(k in text for k in hazard_list)
    return region_ok and hazard_ok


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


def ensure_full_districts_in_message(body: str, districts: Sequence[str]) -> str:
    """Keep the body concise while ensuring every district appears (no 45-word cap on districts)."""
    if not districts:
        return body.strip()
    ok, missing = check_districts_present(body, districts)
    if ok:
        return body.strip()
    prefix = f"Areas: {', '.join(districts)}."
    # If only some are missing, include the full canonical district list cleanly without truncation.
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
        severity = (primary.findtext("cap:severity", "", CAP_NS) or "").strip()
        urgency = (primary.findtext("cap:urgency", "", CAP_NS) or "").strip()
        disaster_type = (primary.findtext("cap:event", "", CAP_NS) or "").strip()
        effective_raw = (primary.findtext("cap:effective", "", CAP_NS) or "").strip()
        expires_raw = (primary.findtext("cap:expires", "", CAP_NS) or "").strip()
    else:
        area_desc = altitude = headline = description = instruction = ""
        severity = urgency = disaster_type = effective_raw = expires_raw = ""

    hindi_headline = (
        (hi_info.findtext("cap:headline", "", CAP_NS) or "").strip() if hi_info is not None else ""
    )

    places = _extract_places(headline, area_desc) if primary_lang == "en" else ""
    district_list = _extract_district_list(headline, area_desc)
    no_districts_named = len(district_list) == 0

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
    if instruction:
        fact_lines.append(f"Instruction: {instruction}")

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


def build_baseline_drafts_for_live(parsed: ParsedLiveAlert) -> List[str]:
    """Generate baseline trilingual drafts preserving every district without truncating the district list."""
    _places, drafts = rewrite_alert(parsed.alert)
    if parsed.district_list:
        drafts = [ensure_full_districts_in_message(d, parsed.district_list) for d in drafts]
    return drafts
