"""Offline deterministic tests for message fidelity, phrasebank checks, and repair."""

from __future__ import annotations

from pathlib import Path

from src.alerts import LANGUAGES
from src.fidelity import (
    check_duration_expiry_conflict,
    check_message_fidelity,
    extract_contacts,
    extract_source_instructions,
    finalize_message,
    format_valid_until,
)
from src.live_ingest import build_baseline_drafts_for_live, parse_cap_alert_bytes

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ALERTS_DIR = Path(__file__).resolve().parent.parent / "data" / "alerts"


def test_instruction_extraction_cyclone_kargil_leh_and_generic():
    # Cyclone: real instructions are in HEADLINE + generic SDMA in <instruction>
    cyclone = parse_cap_alert_bytes((ALERTS_DIR / "alert_08.xml").read_bytes(), source_file="alert_08.xml")
    cyclone_texts = [si.text.lower() for si in cyclone.source_instructions]
    assert any("avoid water sports activities and do not venture into the sea" in t for t in cyclone_texts)
    assert any("please follow sdma guidelines" in t for t in cyclone_texts)
    assert any(si.origin == "headline" for si in cyclone.source_instructions)

    # Kargil vs Leh: each preserves its own <instruction>
    kargil = parse_cap_alert_bytes(
        (FIXTURES / "kargil_avalanche_1798276479918040.xml").read_bytes(),
        source_file="kargil.xml",
    )
    leh = parse_cap_alert_bytes(
        (FIXTURES / "leh_avalanche_1798276480274040.xml").read_bytes(),
        source_file="leh.xml",
    )
    assert [si.text for si in kargil.source_instructions] == [
        "Suspend all movement.",
        "Evacuate from all settlements near avalanche path.",
    ]
    assert [si.text for si in leh.source_instructions] == [
        "Restrict movement to only carefully selected safer routes with extreme care.",
        "Evacuate from unprotected settlements near the avalanche path.",
    ]

    # Generic case
    generic = extract_source_instructions(instruction="Please follow SDMA guidelines.")
    assert len(generic) == 1 and generic[0].category == "follow_official_guidelines"


def test_kargil_template_uses_own_instruction_not_leh():
    kargil = parse_cap_alert_bytes(
        (FIXTURES / "kargil_avalanche_1798276479918040.xml").read_bytes(),
        source_file="kargil.xml",
    )
    drafts = build_baseline_drafts_for_live(kargil)
    en, hi, ml = drafts
    assert "Suspend all movement." in en
    assert "Evacuate from all settlements near avalanche path." in en
    assert "safer routes" not in en.lower()
    assert "unprotected settlements" not in en.lower()
    assert "सभी आवाजाही पूरी तरह रोकें" in hi
    assert "എല്ലാ നീക്കങ്ങളും നിർത്തിവയ്ക്കുക" in ml


def test_contact_extraction_112_and_1800():
    punjab = parse_cap_alert_bytes(
        (FIXTURES / "punjab_hail_1798285254844036.xml").read_bytes(),
        source_file="punjab.xml",
    )
    assert any(c.number == "112" and "emergency call 112" in c.context.lower() for c in punjab.contacts)
    assert "contacts:" in punjab.fact_sheet

    toll = extract_contacts(contact="For help dial 1800-180-1551 anytime.")
    assert len(toll) == 1 and toll[0].number == "1800-180-1551"


def test_valid_until_formatting_ist_all_languages():
    # 2026-12-27T12:00:00+00:00 == 2026-12-27T17:30:00+05:30 (5:30 PM IST on 27 December)
    en = format_valid_until("2026-12-27T12:00:00+00:00", "English")
    hi = format_valid_until("2026-12-27T12:00:00+00:00", "हिन्दी")
    ml = format_valid_until("2026-12-27T12:00:00+00:00", "മലയാളം")
    assert en == "Valid until 5:30 PM IST on 27 December"
    assert hi == "27 दिसंबर को 5:30 PM IST तक मान्य"
    assert ml == "27 ഡിസംബർ 5:30 PM IST വരെ പ്രാബല്യത്തിൽ"


def test_checker_flags_missing_extra_unknown_number_and_valid_until():
    leh = parse_cap_alert_bytes(
        (FIXTURES / "leh_avalanche_1798276480274040.xml").read_bytes(),
        source_file="leh.xml",
    )
    # Missing instruction + extra instruction category ("Suspend all movement") + missing valid-until
    bad_en = "Leh Ladakh: Avalanche likely above 3200 meters in next 24 hours. Suspend all movement."
    rep = check_message_fidelity(
        draft_text=bad_en,
        language="English",
        source_instructions=leh.source_instructions,
        contacts=leh.contacts,
        expires_iso=leh.expires_at,
        effective_iso=leh.effective_at,
        headline=leh.alert.warning_message,
    )
    assert rep.instruction_ok is False
    assert "evacuate" in rep.missing_instruction_categories
    assert "suspend_stop_activity" in rep.extra_instruction
    assert rep.valid_until_ok is False

    # Hindi extra instruction ("सभी गतिविधियाँ रोकें") caught when source only says restrict movement
    bad_hi = "Leh Ladakh: अगले 24 घंटों में 3200 मीटर से ऊपर हिमस्खलन। सभी गतिविधियाँ रोकें।"
    rep_hi = check_message_fidelity(
        draft_text=bad_hi,
        language="हिन्दी",
        source_instructions=leh.source_instructions,
        contacts=leh.contacts,
        expires_iso=leh.expires_at,
    )
    assert "suspend_stop_activity" in rep_hi.extra_instruction

    # Missing contact number 112
    punjab = parse_cap_alert_bytes(
        (FIXTURES / "punjab_hail_1798285254844036.xml").read_bytes(),
        source_file="punjab.xml",
    )
    rep_num = check_message_fidelity(
        draft_text="Amritsar: Severe thunderstorm with hail in next 3 hours. Please follow SDMA guidelines.",
        language="English",
        source_instructions=punjab.source_instructions,
        contacts=punjab.contacts,
        expires_iso=punjab.expires_at,
    )
    assert rep_num.contacts_ok is False and "112" in rep_num.missing_contacts

    # Unknown instruction must flag "needs manual instruction translation"
    unk_src = extract_source_instructions(instruction="Boil drinking water before consumption.")
    rep_unk = check_message_fidelity(
        draft_text="Boil water.",
        language="English",
        source_instructions=unk_src,
        contacts=[],
        expires_iso="2026-12-27T17:30:00+05:30",
    )
    assert "needs manual instruction translation" in rep_unk.flags


def test_finalize_message_repairs_missing_fragments_and_conflict_flag_works():
    punjab = parse_cap_alert_bytes(
        (FIXTURES / "punjab_hail_1798285254844036.xml").read_bytes(),
        source_file="punjab.xml",
    )
    raw = "Amritsar, Gurdaspur, Hoshiarpur, Jalandhar, Kapurthala, Tarn Taran: Severe hailstorm in next 3 hours."
    repaired, additions, report = finalize_message(
        draft_text=raw,
        language="English",
        source_instructions=punjab.source_instructions,
        contacts=punjab.contacts,
        expires_iso=punjab.expires_at,
        effective_iso=punjab.effective_at,
        headline=punjab.alert.warning_message,
    )
    assert "112" in repaired
    assert "Valid until 8:08 PM IST on 26 December" in repaired
    assert "Please follow SDMA guidelines." in repaired
    assert len(additions) >= 3
    assert report.instruction_ok and report.contacts_ok and report.valid_until_ok

    # Conflict flag when headline says next 12 hours but expires is 24 hours later
    conflict = check_duration_expiry_conflict(
        "Heavy rain in next 12 hours.",
        "2026-12-26T12:00:00+05:30",
        "2026-12-27T12:00:00+05:30",
    )
    assert "source_conflict" in conflict
    assert check_duration_expiry_conflict("Rain.", "2026-12-26T12:00:00+05:30", "") == "missing expires"
