"""Offline tests for multi-region prefilter, alert grouping, and single-language regeneration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from poller import poll_once
from src.alerts import LANGUAGES
from src.config import load_config
from src.etag_cache import ETagCache
from src.live_ingest import matches_issuer_suffix
from src.llm import GroqCallResult
from src.queue_db import QueueDB
from src.queue_ui import (
    default_language_for_alert,
    group_messages_by_alert,
    regenerate_language_draft,
)


def _now() -> datetime:
    return datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


def _cap_xml(
    *,
    identifier: str,
    sender: str,
    language: str = "en-IN",
    event: str = "Dense Fog",
    severity: str = "Moderate",
    urgency: str = "Expected",
    msg_type: str = "Alert",
    area_desc: str = "Haridwar",
    headline: str = "Dense Fog is possible to occur at isolated places over Haridwar in next 3 hours.",
    instruction: str = "Please follow SDMA guidelines.",
    expires: str = "2026-12-27T18:00:00+05:30",
) -> bytes:
    return f"""<cap:alert xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">
  <cap:identifier>{identifier}</cap:identifier>
  <cap:sender>{sender}</cap:sender>
  <cap:sent>2026-12-26T12:00:00+05:30</cap:sent>
  <cap:status>Actual</cap:status>
  <cap:msgType>{msg_type}</cap:msgType>
  <cap:scope>Public</cap:scope>
  <cap:info>
    <cap:language>{language}</cap:language>
    <cap:category>Met</cap:category>
    <cap:event>{event}</cap:event>
    <cap:urgency>{urgency}</cap:urgency>
    <cap:severity>{severity}</cap:severity>
    <cap:effective>2026-12-26T12:00:00+05:30</cap:effective>
    <cap:expires>{expires}</cap:expires>
    <cap:headline>{headline}</cap:headline>
    <cap:description/>
    <cap:instruction>{instruction}</cap:instruction>
    <cap:area><cap:areaDesc>{area_desc}</cap:areaDesc></cap:area>
  </cap:info>
</cap:alert>""".encode("utf-8")


def test_grouping_counts_default_language_and_per_language_approval(tmp_path):
    db = QueueDB(tmp_path / "ui.db")
    exp = (_now() + timedelta(hours=12)).isoformat()
    ids = {}
    for lang in LANGUAGES:
        ids[lang] = db.insert_draft(
            "A1",
            lang,
            f"Draft in {lang}",
            "Severe",
            "Immediate",
            exp,
            area="Haridwar",
            hazard="Dense Fog",
            source_headline="Dense Fog over Haridwar",
            source_instruction="Follow SDMA guidelines.",
            source_sender="Uttarakhand-SDMA",
            now=_now(),
        )

    # Approve ONLY English; Hindi & Malayalam must stay pending.
    db.approve_message(ids["English"], "Asha", now=_now() + timedelta(minutes=1))
    assert db.get_message(ids["हिन्दी"])["status"] == "pending"
    assert db.get_message(ids["മലയാളം"])["status"] == "pending"

    groups = group_messages_by_alert(db.get_messages(), view_mode="Live", now=_now())
    assert len(groups) == 1
    g = groups[0]
    assert g.summary_chip == "1/3 approved"
    assert g.has_pending is True
    assert g.has_approved is True
    assert g.has_flagged is False
    assert g.approved_languages == ["English"]
    # Default language must skip approved English and pick first pending/flagged (हिन्दी).
    assert default_language_for_alert(g.languages) == "हिन्दी"


def test_regenerate_creates_v2_without_touching_other_languages_and_respects_budget(tmp_path):
    db = QueueDB(tmp_path / "regen.db")
    exp = (_now() + timedelta(hours=12)).isoformat()
    ids = {}
    for lang in LANGUAGES:
        ids[lang] = db.insert_draft(
            "A2",
            lang,
            "Haridwar: Dense fog is possible in next 3 hours." if lang == "English" else f"प्रभावित क्षेत्र: Haridwar। {lang} 3",
            "Moderate",
            "Expected",
            exp,
            area="Haridwar",
            hazard="Dense Fog",
            source_instruction="Evacuate from all settlements near avalanche path.",
            now=_now(),
        )

    def fake_llm(_prompt):
        return GroqCallResult(
            text="Haridwar: Dense fog in next 3 hours. Evacuate from all settlements near avalanche path.",
            total_tokens=120,
        )

    ok, msg, new_id = regenerate_language_draft(
        db=db,
        message_id=ids["English"],
        who="Ravi",
        reason_category="instruction missing",
        feedback_note="include evacuate",
        daily_token_budget=1000,
        llm_fn=fake_llm,
        now=_now() + timedelta(minutes=1),
    )
    assert ok is True and new_id is not None
    v2 = db.get_message(new_id)
    assert v2["version"] == 2
    assert v2["status"] == "pending"
    assert v2["draft_source"] == "model draft"

    # Older v1 is preserved in version history as superseded; other languages untouched.
    versions = db.get_message_versions("A2", "English")
    assert [v["version"] for v in versions] == [2, 1]
    assert db.get_message(ids["हिन्दी"])["version"] == 1
    assert db.get_message(ids["हिन्दी"])["status"] == "pending"

    # Status log recorded who, language, feedback, tokens.
    log_entries = db.get_status_log(new_id)
    assert "English v2" in log_entries[-1]["reason"]
    assert "tokens=120" in log_entries[-1]["reason"]
    assert "evacuate" in log_entries[-1]["reason"].lower()

    # Budget exhausted blocks regeneration.
    db.add_daily_tokens(1000, now=_now())
    ok2, msg2, new_id2 = regenerate_language_draft(
        db=db,
        message_id=new_id,
        who="Ravi",
        reason_category="other",
        feedback_note="retry",
        daily_token_budget=1000,
        llm_fn=fake_llm,
        now=_now(),
    )
    assert ok2 is False and new_id2 is None and "exhausted" in msg2.lower()


def test_multi_region_suffix_prefilter_over_cap_template_and_language_skip(tmp_path):
    cfg = load_config()
    assert cfg["allowed_languages"] == ["en", "hi"]
    rs = cfg["region_suffixes"]
    rd = cfg["region_districts"]
    assert rs == {
        "Uttarakhand": "009",
        "Ladakh": "040",
        "Jammu and Kashmir": "011",
        "Himachal Pradesh": "014",
        "Punjab": "036",
    }
    for suffix in ("009", "040", "011", "014", "036"):
        assert matches_issuer_suffix(f"1798276480274{suffix}", cfg["regions"], rs)
    assert not matches_issuer_suffix("1798276480274024", cfg["regions"], rs)

    now_ms = int(_now().timestamp() * 1000)
    id_jk = f"{now_ms - 1000_000}011"      # Severe
    id_hp = f"{now_ms - 2000_000}014"      # Moderate (over max_per_poll=1 -> queued_template)
    id_pb_pa = f"{now_ms - 3000_000}036"   # Punjabi-only script -> language_not_allowed
    id_hr = f"{now_ms - 4000_000}024"      # Haryana suffix -> suffix_no_match

    rss = f"""<rss version="2.0"><channel>
      <item><title>Avalanche over Doda in next 24 hours.</title><link>https://x/FetchXMLFile?identifier={id_hp}</link><pubDate>Sat, 26 Dec 2026 11:00:00 GMT</pubDate></item>
      <item><title>Avalanche over Kupwara in next 24 hours.</title><link>https://x/FetchXMLFile?identifier={id_jk}</link><pubDate>Sat, 26 Dec 2026 11:00:00 GMT</pubDate></item>
      <item><title>Dense Fog over Amritsar in next 3 hours.</title><link>https://x/FetchXMLFile?identifier={id_pb_pa}</link><pubDate>Sat, 26 Dec 2026 11:00:00 GMT</pubDate></item>
      <item><title>Dense Fog over Rohtak in next 3 hours.</title><link>https://x/FetchXMLFile?identifier={id_hr}</link><pubDate>Sat, 26 Dec 2026 11:00:00 GMT</pubDate></item>
    </channel></rss>"""

    xml_map = {
        id_jk: _cap_xml(
            identifier=id_jk,
            sender="Jammu-and-Kashmir-SDMA",
            event="Avalanche",
            severity="Severe",
            urgency="Immediate",
            area_desc="Kupwara",
            headline="Avalanche with medium danger level is likely to occur above 2500 meters over Kupwara in next 24 hours.",
        ),
        id_hp: _cap_xml(
            identifier=id_hp,
            sender="Himachal-Pradesh-SDMA",
            event="Avalanche",
            severity="Moderate",
            urgency="Expected",
            area_desc="Doda",
            headline="Avalanche with low danger level is likely to occur above 2500 meters over Doda in next 24 hours.",
        ),
        id_pb_pa: _cap_xml(
            identifier=id_pb_pa,
            sender="Punjab-SDMA",
            language="pa",
            area_desc="Amritsar",
            headline="ਅੰਮ੍ਰਿਤਸਰ ਵਿੱਚ ਸੰਘਣੀ ਧੁੰਦ।",
        ),
    }

    def fake_transport(url, headers, timeout):
        if url.endswith("rss"):
            return 200, {}, rss.encode("utf-8")
        for k, v in xml_map.items():
            if k in url:
                return 200, {}, v
        raise AssertionError(f"Should not download {url}")

    db = QueueDB(tmp_path / "multi.db")
    cache = ETagCache(tmp_path / "cache")
    s = poll_once(
        db=db,
        cache=cache,
        rss_url="https://x/rss",
        user_agent="Test/1.0",
        regions=cfg["regions"],
        hazard_keywords=cfg["hazard_keywords"],
        allowed_languages=cfg["allowed_languages"],
        region_districts=rd,
        region_suffixes=rs,
        max_per_poll=1,
        use_groq=True,
        explain=True,
        transport=fake_transport,
        llm_fn=lambda p: ("Kupwara: Avalanche above 2500 meters in next 24 hours.", 40),
        now=_now(),
    )
    assert s.reason_counts.get("suffix_no_match") == 1
    assert s.reason_counts.get("language_not_allowed") == 1
    assert s.reason_counts.get("queued") == 1
    assert s.reason_counts.get("queued_template") == 1

    hp_msgs = [m for m in db.get_messages() if m["alert_id"] == id_hp]
    assert len(hp_msgs) == 3
    assert all(m["draft_source"] == "template draft (not simplified)" for m in hp_msgs)
    assert all("queued without model draft: budget/cap" in str(m["fact_sheet"]) for m in hp_msgs)
