"""Deterministic message fidelity extraction, checking, and repair."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

PHRASEBANK_PATH = Path(__file__).resolve().parent.parent / "data" / "phrasebank.json"
IST = timezone(timedelta(hours=5, minutes=30))

_IMPERATIVE_PATTERNS = re.compile(
    r"\b(?:avoid|do not|don't|evacuate|restrict|suspend|stop|stay|remain|follow|"
    r"call|keep away|seek shelter|move to|if any emergency)\b",
    flags=re.IGNORECASE,
)

# Matches 112, 1070, 1077, 1078, 100, 101, 102, 108, 1800-xxx-xxxx, and 10-digit numbers.
_CONTACT_NUMBER_RE = re.compile(
    r"(?:\+?91[-\s]?)?\b(?:1800[-\s]?\d{3,4}[-\s]?\d{3,4}|[6-9]\d{9}|112|1070|1077|1078|100|101|102|108)\b"
)

# Native digit normalization (Devanagari 0-9 + Malayalam 0-9 -> ASCII 0-9)
_NATIVE_DIGIT_MAP = str.maketrans("०१२३४५६७८९൦൧൨൩൪൫൬൭൮൯", "01234567890123456789")


def load_phrasebank(path: str | Path = PHRASEBANK_PATH) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def normalize_digits(text: str) -> str:
    return (text or "").translate(_NATIVE_DIGIT_MAP)


@dataclass
class SourceInstruction:
    text: str
    origin: str  # "instruction" | "description" | "headline"
    category: Optional[str] = None
    known: bool = False


@dataclass
class ContactItem:
    number: str
    context: str
    origin: str


@dataclass
class FidelityReport:
    instruction_ok: bool
    extra_instruction: List[str] = field(default_factory=list)
    missing_instruction_categories: List[str] = field(default_factory=list)
    unknown_instructions: List[str] = field(default_factory=list)
    contacts_ok: bool = True
    missing_contacts: List[str] = field(default_factory=list)
    valid_until_ok: bool = True
    numbers_ok: bool = True
    missing_numbers: List[str] = field(default_factory=list)
    conflict_reason: str = ""
    flags: List[str] = field(default_factory=list)


def _split_sentences(text: str) -> List[str]:
    if not text or not text.strip():
        return []
    # Split on '.', '!', '?', '।' even if not followed by space (e.g., "3 hours.If any emergency").
    parts = re.split(r"(?<=[.!?।])\s*|(?<=\.)(?=[A-Z])", text.strip())
    out: List[str] = []
    for p in parts:
        cleaned = p.strip()
        if cleaned:
            out.append(cleaned)
    return out


def _clean_sentence_key(sentence: str) -> str:
    s = re.sub(r"\s+", " ", (sentence or "").strip().lower())
    if s and not s.endswith("."):
        s += "."
    return s


def classify_instruction_categories(
    text: str,
    language: str = "English",
    phrasebank: Optional[Dict[str, Any]] = None,
) -> Set[str]:
    pb = phrasebank or load_phrasebank()
    low = (text or "").lower()
    matched: Set[str] = set()
    for cat_name, cat_cfg in (pb.get("categories") or {}).items():
        keywords = cat_cfg.get(language) or cat_cfg.get("English") or []
        if any(kw.lower() in low for kw in keywords):
            matched.add(cat_name)
    return matched


def extract_source_instructions(
    *,
    instruction: str = "",
    description: str = "",
    headline: str = "",
    phrasebank: Optional[Dict[str, Any]] = None,
) -> List[SourceInstruction]:
    """Extract verbatim instructions from <instruction>, plus imperative sentences in <description> and headline."""
    pb = phrasebank or load_phrasebank()
    known_map = pb.get("known_instructions") or {}
    results: List[SourceInstruction] = []
    seen_keys: Set[str] = set()

    def _add(sentence: str, origin: str) -> None:
        # Strip trailing issuer tag like ".Punjab-SDMA" if attached to a headline sentence.
        s = re.sub(r"\.[A-Za-z-]+-SDMA$", ".", sentence.strip())
        key = _clean_sentence_key(s)
        if not key or key in seen_keys:
            return
        seen_keys.add(key)
        known_entry = known_map.get(key)
        if known_entry:
            cat = str(known_entry.get("category") or "")
            is_known = True
        else:
            cats = classify_instruction_categories(s, "English", pb)
            cat = sorted(cats)[0] if cats else ""
            is_known = False
        results.append(
            SourceInstruction(
                text=s if s.endswith((".", "!", "?", "।")) else s + ".",
                origin=origin,
                category=cat or None,
                known=is_known,
            )
        )

    for sent in _split_sentences(instruction):
        _add(sent, "instruction")

    for origin, block in (("description", description), ("headline", headline)):
        for sent in _split_sentences(block):
            if _IMPERATIVE_PATTERNS.search(sent):
                # Avoid pulling non-instructional "likely to occur" sentences unless they have an imperative.
                _add(sent, origin)

    return results


def extract_contacts(
    *,
    headline: str = "",
    description: str = "",
    instruction: str = "",
    contact: str = "",
) -> List[ContactItem]:
    """Extract phone/helpline numbers with surrounding context from all CAP text fields."""
    items: List[ContactItem] = []
    seen_nums: Set[str] = set()
    for origin, text in (
        ("contact", contact),
        ("instruction", instruction),
        ("description", description),
        ("headline", headline),
    ):
        for sent in _split_sentences(text):
            for m in _CONTACT_NUMBER_RE.finditer(sent):
                raw_num = m.group(0).strip()
                norm_num = re.sub(r"[-\s]", "", raw_num)
                if norm_num not in seen_nums:
                    seen_nums.add(norm_num)
                    context = re.sub(r"\.[A-Za-z-]+-SDMA$", "", sent).strip().rstrip(".")
                    items.append(ContactItem(number=raw_num, context=context, origin=origin))
    return items


def format_valid_until(
    expires_iso: str,
    language: str = "English",
    phrasebank: Optional[Dict[str, Any]] = None,
) -> str:
    """Convert `<expires>` to IST and format in words per language using phrasebank templates."""
    raw = (expires_iso or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    dt_ist = dt.astimezone(IST)

    pb = phrasebank or load_phrasebank()
    vu = pb.get("valid_until") or {}
    months = (vu.get("months") or {}).get(language) or (vu.get("months") or {}).get("English") or []
    templates = vu.get("templates") or {}
    template = templates.get(language) or templates.get("English") or "Valid until {time_str} IST on {day} {month}"

    hour_12 = dt_ist.strftime("%I").lstrip("0") or "12"
    time_str = f"{hour_12}:{dt_ist.strftime('%M %p')}"
    day = str(dt_ist.day)
    month = months[dt_ist.month] if dt_ist.month < len(months) else dt_ist.strftime("%B")
    return template.format(time_str=time_str, day=day, month=month)


def check_duration_expiry_conflict(
    headline: str,
    effective_iso: str,
    expires_iso: str,
) -> str:
    """Flag conflict if headline duration ('next N hours/days') disagrees with effective->expires."""
    if not (expires_iso or "").strip():
        return "missing expires"
    if not (effective_iso or "").strip():
        return ""
    try:
        eff = datetime.fromisoformat(effective_iso.strip())
        exp = datetime.fromisoformat(expires_iso.strip())
    except ValueError:
        return ""
    if eff.tzinfo is None:
        eff = eff.replace(tzinfo=IST)
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=IST)
    actual_hours = (exp - eff).total_seconds() / 3600.0

    m = re.search(r"\bnext\s+(\d+)\s+(hour|hours|hr|hrs|day|days)\b", headline or "", flags=re.IGNORECASE)
    if not m:
        return ""
    qty = int(m.group(1))
    unit = m.group(2).lower()
    expected_hours = qty * (24.0 if unit.startswith("day") else 1.0)
    if abs(actual_hours - expected_hours) > 1.5:
        return f"source_conflict: headline says next {qty} {unit} ({expected_hours:.0f}h) but expires is {actual_hours:.1f}h after effective"
    return ""


def _non_date_numbers(text: str) -> List[str]:
    norm = normalize_digits(text or "")
    # Ignore 4-digit years and clock times when comparing core numeric values, keep altitudes/speeds/durations/contacts.
    cleaned = re.sub(r"\b20\d{2}\b", " ", norm)
    cleaned = re.sub(r"\b\d{1,2}:\d{2}\b", " ", cleaned)
    return re.findall(r"\d+", cleaned)


def check_message_fidelity(
    *,
    draft_text: str,
    language: str,
    source_instructions: Sequence[SourceInstruction],
    contacts: Sequence[ContactItem],
    expires_iso: str,
    effective_iso: str = "",
    headline: str = "",
    reference_text: str = "",
    phrasebank: Optional[Dict[str, Any]] = None,
) -> FidelityReport:
    """Run deterministic instruction, contact, valid-until, number, and conflict checks."""
    pb = phrasebank or load_phrasebank()
    flags: List[str] = []

    # 1. Instruction categories
    src_cats: Set[str] = {si.category for si in source_instructions if si.category}
    unknowns = [si.text for si in source_instructions if not si.known and not si.category]
    if unknowns:
        flags.append("needs manual instruction translation")

    draft_cats = classify_instruction_categories(draft_text, language, pb)
    missing_cats = sorted(src_cats - draft_cats)
    extra_cats = sorted(draft_cats - src_cats)
    instruction_ok = len(missing_cats) == 0 and len(unknowns) == 0
    if missing_cats:
        flags.append(f"missing instruction: {', '.join(missing_cats)}")
    if extra_cats:
        flags.append(f"extra instruction: {', '.join(extra_cats)}")

    # 2. Contacts
    norm_draft = normalize_digits(draft_text)
    norm_draft_compact = re.sub(r"[-\s]", "", norm_draft)
    missing_contacts: List[str] = []
    for c in contacts:
        compact_num = re.sub(r"[-\s]", "", normalize_digits(c.number))
        if compact_num not in norm_draft_compact:
            missing_contacts.append(c.number)
    contacts_ok = len(missing_contacts) == 0
    if not contacts_ok:
        flags.append(f"missing contact: {', '.join(missing_contacts)}")

    # 3. Valid-until
    expected_vu = format_valid_until(expires_iso, language, pb)
    if not expected_vu:
        valid_until_ok = False
        flags.append("missing expires")
    else:
        valid_until_ok = expected_vu in draft_text
        if not valid_until_ok:
            flags.append("missing valid-until")

    # 4. Core numbers
    missing_nums: List[str] = []
    if reference_text:
        ref_nums = _non_date_numbers(reference_text)
        draft_nums = set(_non_date_numbers(draft_text))
        for num in ref_nums:
            if num not in draft_nums and num not in missing_nums:
                missing_nums.append(num)
    numbers_ok = len(missing_nums) == 0 and contacts_ok
    if missing_nums:
        flags.append(f"missing number: {', '.join(missing_nums)}")

    # 5. Conflict
    conflict = check_duration_expiry_conflict(headline, effective_iso, expires_iso)
    if conflict and conflict != "missing expires":
        flags.append(conflict)

    return FidelityReport(
        instruction_ok=instruction_ok,
        extra_instruction=extra_cats,
        missing_instruction_categories=missing_cats,
        unknown_instructions=unknowns,
        contacts_ok=contacts_ok,
        missing_contacts=missing_contacts,
        valid_until_ok=valid_until_ok,
        numbers_ok=numbers_ok,
        missing_numbers=missing_nums,
        conflict_reason=conflict if conflict != "missing expires" else "",
        flags=flags,
    )


def finalize_message(
    *,
    draft_text: str,
    language: str,
    source_instructions: Sequence[SourceInstruction],
    contacts: Sequence[ContactItem],
    expires_iso: str,
    effective_iso: str = "",
    headline: str = "",
    reference_text: str = "",
    phrasebank: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[str], FidelityReport]:
    """Deterministically repair missing verified fragments (instructions, contacts, valid-until) and re-check."""
    pb = phrasebank or load_phrasebank()
    known_map = pb.get("known_instructions") or {}
    text = (draft_text or "").strip()
    additions: List[str] = []

    # 1. Append missing known/verified instruction translations
    draft_cats = classify_instruction_categories(text, language, pb)
    for si in source_instructions:
        key = _clean_sentence_key(si.text)
        known_entry = known_map.get(key)
        if known_entry and si.category and si.category not in draft_cats:
            translated = (known_entry.get("translations") or {}).get(language)
            if translated and translated not in text:
                text = f"{text} {translated}".strip()
                draft_cats.add(si.category)
                additions.append(f"added instruction ({si.category})")

    # 2. Append missing contact numbers
    norm_compact = re.sub(r"[-\s]", "", normalize_digits(text))
    for c in contacts:
        compact_num = re.sub(r"[-\s]", "", normalize_digits(c.number))
        if compact_num not in norm_compact:
            if language == "हिन्दी":
                frag = f"आपातकालीन संपर्क: {c.number}।"
            elif language == "മലയാളം":
                frag = f"അടിയന്തര നമ്പർ: {c.number}."
            else:
                frag = f"Emergency contact: {c.number}."
            text = f"{text} {frag}".strip()
            norm_compact += compact_num
            additions.append(f"added contact ({c.number})")

    # 3. Append valid-until string by CODE
    expected_vu = format_valid_until(expires_iso, language, pb)
    if expected_vu and expected_vu not in text:
        sep = "।" if language == "हिन्दी" and not text.endswith((".", "!", "?", "।")) else ""
        if not text.endswith((".", "!", "?", "।")):
            text += sep or "."
        text = f"{text} {expected_vu}.".strip()
        additions.append("added valid-until")

    report = check_message_fidelity(
        draft_text=text,
        language=language,
        source_instructions=source_instructions,
        contacts=contacts,
        expires_iso=expires_iso,
        effective_iso=effective_iso,
        headline=headline,
        reference_text=reference_text,
        phrasebank=pb,
    )
    return text, additions, report
