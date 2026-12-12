from pathlib import Path
from datetime import datetime, timezone

from src.alerteasy.facts import parse_alert

DATA = Path(__file__).resolve().parents[1] / "data" / "alerts"


def test_selects_english_by_language_even_when_hindi_is_first():
    fact = parse_alert(DATA / "alert_03.xml", demo_mode=True)
    assert fact.primary_language == "en-IN"
    assert fact.fields["headline"].startswith("(2026/12/12 21:01) Watch:")


def test_alert_03_duration_expiry_conflict_is_flagged():
    fact = parse_alert(DATA / "alert_03.xml", demo_mode=True)
    assert "next 12 hours" in fact.durations
    assert any("24 hours after effective" in flag for flag in fact.flags)


def test_alert_01_and_05_keep_english_districts_when_hindi_is_generic():
    for filename, expected in (("alert_01.xml", {"Udham Singh Nagar", "Nainital"}), ("alert_05.xml", {"Almora", "Bageshwar", "Champawat", "Nainital", "Pithoragarh", "Udham Singh Nagar"})):
        fact = parse_alert(DATA / filename, demo_mode=True)
        assert expected.issubset(set(fact.districts))
        assert any("Hindi cross-check says" in flag for flag in fact.flags)


def test_alert_09_lgd_codes_map_to_headline_districts():
    fact = parse_alert(DATA / "alert_09.xml", demo_mode=True)
    assert fact.districts == ["Bageshwar", "Chamoli", "Pithoragarh", "Rudraprayag", "Uttarkashi"]


def test_alert_08_and_10_preserve_extra_actions_and_conflicts():
    cyclone = parse_alert(DATA / "alert_08.xml", demo_mode=True)
    avalanche = parse_alert(DATA / "alert_10.xml", demo_mode=True)
    assert any("Avoid water sports" in action for action in cyclone.instructions)
    assert any("11 December 2026" in flag for flag in cyclone.flags)
    assert any("Restrict movement" in action for action in avalanche.instructions)
    assert any("Evacuate" in action for action in avalanche.instructions)
    assert any(action.startswith("Unsafe conditions") for action in avalanche.instructions)
    assert any("onset is before effective" in flag for flag in avalanche.flags)


def test_historical_alert_requires_demo_mode():
    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    blocked = parse_alert(DATA / "alert_08.xml", now=now)
    demo = parse_alert(DATA / "alert_08.xml", now=now, demo_mode=True)
    assert any("Blocked from sendable status" in flag for flag in blocked.flags)
    assert not any("Blocked from sendable status" in flag for flag in demo.flags)
