"""Offline tests for AlertEasy live mode (no network, no Groq)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from poller import ingest_xml_bytes, poll_once, replay_dir
from src.etag_cache import ETagCache
from src.live_ingest import (
    check_districts_present,
    ensure_full_districts_in_message,
    gate_alert,
    matches_headline_filter,
    parse_cap_alert_bytes,
    parse_rss_items,
)
from src.llm import DailyLimitError
from src.queue_db import QueueDB

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>NDMA Sachet Alerts</title>
    <item>
      <title>Heavy Rain warning over Nainital district of Uttarakhand</title>
      <link>https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier=1001</link>
      <pubDate>Wed, 23 Dec 2026 04:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Heatwave warning over Jaipur district of Rajasthan</title>
      <link>https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier=1002</link>
      <pubDate>Wed, 23 Dec 2026 04:05:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


def _make_cap_xml(
    *,
    identifier: str,
    status: str = "Actual",
    msg_type: str = "Alert",
    references: str = "",
    infos_xml: str,
) -> bytes:
    ref_tag = f"<cap:references>{references}</cap:references>" if references else "<cap:references/>"
    return (
        f"""<cap:alert xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">
  <cap:identifier>{identifier}</cap:identifier>
  <cap:sender>Uttarakhand-SDMA</cap:sender>
  <cap:sent>2026-12-23T09:00:00+05:30</cap:sent>
  <cap:status>{status}</cap:status>
  <cap:msgType>{msg_type}</cap:msgType>
  <cap:scope>Public</cap:scope>
  {ref_tag}
  {infos_xml}
</cap:alert>""".encode("utf-8")
    )


def _info_block(
    *,
    language: str = "en-IN",
    event: str = "Heavy Rain",
    severity: str = "Severe",
    urgency: str = "Immediate",
    expires: str = "2026-12-24T09:00:00+05:30",
    headline: str = "Heavy Rain and thunderstorm with gusty wind (30-40 kmph) is likely to occur over Nainital in next 12 hours.",
    area_desc: str = "Nainital district of Uttarakhand",
    instruction: str = "Please follow SDMA guidelines.",
) -> str:
    return f"""<cap:info>
    <cap:language>{language}</cap:language>
    <cap:category>Met</cap:category>
    <cap:event>{event}</cap:event>
    <cap:urgency>{urgency}</cap:urgency>
    <cap:severity>{severity}</cap:severity>
    <cap:effective>2026-12-23T09:00:00+05:30</cap:effective>
    <cap:expires>{expires}</cap:expires>
    <cap:headline>{headline}</cap:headline>
    <cap:description/>
    <cap:instruction>{instruction}</cap:instruction>
    <cap:area>
      <cap:areaDesc>{area_desc}</cap:areaDesc>
    </cap:area>
  </cap:info>"""


def _now() -> datetime:
    return datetime(2026, 12, 23, 5, 0, 0, tzinfo=timezone.utc)


def test_parse_rss_items_extracts_id_and_gmt_pubdate():
    items = parse_rss_items(SAMPLE_RSS)
    assert len(items) == 2
    assert items[0].identifier == "1001"
    assert "Nainital" in items[0].title
    assert items[0].pub_date == datetime(2026, 12, 23, 4, 0, 0, tzinfo=timezone.utc)
    assert items[1].identifier == "1002"


def test_parse_sachet_html_rendered_feed():
    sample_html = """<html><head><META http-equiv="Content-Type" content="text/html; charset=UTF-8"></head><body>
    <dl>
    <dd><a href="https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier=1797993793042024">Dense Fog over Uttarakhand in next 3 hours.</a></dd>
    <dt><br><span class="comments">Wed, 23 Dec 2026 04:44:32 GMT</span></dt>
    </dl></body></html>"""
    items = parse_rss_items(sample_html)
    assert len(items) == 1
    assert items[0].identifier == "1797993793042024"
    assert items[0].title == "Dense Fog over Uttarakhand in next 3 hours."
    assert items[0].pub_date == datetime(2026, 12, 23, 4, 44, 32, tzinfo=timezone.utc)


def test_seen_id_skipping_and_headline_filter(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    cache = ETagCache(tmp_path / "cache")
    xml_1001 = _make_cap_xml(identifier="1001", infos_xml=_info_block())
    fetched_urls = []

    def fake_transport(url, headers, timeout):
        fetched_urls.append(url)
        if "rss_india.xml" in url:
            return 200, {"ETag": '"rss-v1"'}, SAMPLE_RSS.encode("utf-8")
        if "identifier=1001" in url:
            return 200, {"ETag": '"xml-1001"'}, xml_1001
        raise AssertionError(f"Unexpected XML download: {url}")

    assert matches_headline_filter("Heavy Rain warning in Uttarakhand", ["Uttarakhand"], ["rain"])
    assert not matches_headline_filter("Heatwave warning in Rajasthan", ["Uttarakhand"], ["rain"])

    s1 = poll_once(
        db=db,
        cache=cache,
        rss_url="https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
        user_agent="TestAgent/1.0",
        regions=["Uttarakhand"],
        hazard_keywords=["rain"],
        allowed_languages=["en", "hi", "ml"],
        use_groq=False,
        transport=fake_transport,
        now=_now(),
    )
    assert s1.new_count == 1
    assert s1.skipped_count == 1
    assert db.is_alert_seen("1001")
    assert db.is_alert_seen("1002")
    # 1002 was filtered out by headline before downloading XML.
    assert not any("1002" in u for u in fetched_urls)

    # Second poll returns 200 with same RSS; seen id 1001 must be skipped with no XML download.
    fetched_urls.clear()

    def fake_transport_v2(url, headers, timeout):
        fetched_urls.append(url)
        if "rss_india.xml" in url:
            return 200, {"ETag": '"rss-v2"'}, SAMPLE_RSS.encode("utf-8")
        raise AssertionError(f"Should not re-download seen XML: {url}")

    s2 = poll_once(
        db=db,
        cache=cache,
        rss_url="https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
        user_agent="TestAgent/1.0",
        regions=["Uttarakhand"],
        hazard_keywords=["rain"],
        allowed_languages=["en", "hi", "ml"],
        use_groq=False,
        transport=fake_transport_v2,
        now=_now() + timedelta(minutes=5),
    )
    assert s2.new_count == 0
    assert s2.skipped_count == 2
    assert len(fetched_urls) == 1


def test_expiry_status_and_language_gates():
    expired_xml = _make_cap_xml(
        identifier="EXP1",
        infos_xml=_info_block(expires="2026-12-22T09:00:00+05:30"),
    )
    parsed_exp = parse_cap_alert_bytes(expired_xml, allowed_languages=["en", "hi"])
    ok, reason = gate_alert(parsed_exp, allowed_languages=["en", "hi"], now=_now())
    assert not ok and reason == "skipped_expired"

    ok_replay, _ = gate_alert(parsed_exp, allowed_languages=["en", "hi"], now=_now(), ignore_expiry=True)
    assert ok_replay

    test_status_xml = _make_cap_xml(identifier="TEST1", status="Test", infos_xml=_info_block())
    parsed_test = parse_cap_alert_bytes(test_status_xml, allowed_languages=["en", "hi"])
    ok_st, r_st = gate_alert(parsed_test, allowed_languages=["en", "hi"], now=_now())
    assert not ok_st and r_st.startswith("skipped_status")

    disallowed_lang_xml = _make_cap_xml(identifier="FR1", infos_xml=_info_block(language="fr"))
    parsed_fr = parse_cap_alert_bytes(disallowed_lang_xml, allowed_languages=["en", "hi"])
    ok_lg, r_lg = gate_alert(parsed_fr, allowed_languages=["en", "hi"], now=_now())
    assert not ok_lg and r_lg.startswith("skipped_language")


def test_missing_english_block_uses_hindi_fallback():
    xml = _make_cap_xml(
        identifier="HI-ONLY-1",
        infos_xml=_info_block(
            language="HI",
            headline="अगले 3 घंटों में नैनीताल जिले में भारी बारिश की संभावना है।",
            area_desc="Nainital district of Uttarakhand",
        ),
    )
    parsed = parse_cap_alert_bytes(xml, allowed_languages=["en", "hi", "ml"])
    assert parsed.primary_language == "hi"
    assert parsed.english_is_translation is True
    assert "no English info block" in parsed.fact_sheet
    assert "English output is a translation" in parsed.fact_sheet


def test_empty_district_list_flagged_and_never_invented(tmp_path):
    xml = _make_cap_xml(
        identifier="NODIST-1",
        infos_xml=_info_block(
            headline="Dense fog is likely at isolated places in next 3 hours.",
            area_desc="isolated places",
        ),
    )
    parsed = parse_cap_alert_bytes(xml, allowed_languages=["en", "hi", "ml"])
    assert parsed.no_districts_named is True
    assert parsed.district_list == []
    assert "no districts named" in parsed.fact_sheet

    db = QueueDB(tmp_path / "queue.db")
    outcome, _, _, _ = ingest_xml_bytes(
        xml,
        db=db,
        source_file="nodist.xml",
        allowed_languages=["en", "hi", "ml"],
        now=_now(),
    )
    assert outcome == "ingested"
    flagged = db.get_messages(("flagged",))
    assert len(flagged) == 3
    assert all("no districts named" in str(m["flag_reason"]) for m in flagged)


def test_long_district_list_is_never_truncated():
    districts = [f"District{i}" for i in range(1, 56)]
    headline = f"Heavy Rain is likely to occur over {', '.join(districts)} districts in next 3 hours."
    xml = _make_cap_xml(
        identifier="LONG-1",
        infos_xml=_info_block(headline=headline, area_desc="55 districts of State"),
    )
    parsed = parse_cap_alert_bytes(xml, allowed_languages=["en", "hi", "ml"])
    assert len(parsed.district_list) == 55
    short_body = "Heavy rain is likely in the next 3 hours. Please follow SDMA guidelines."
    ok_before, missing_before = check_districts_present(short_body, parsed.district_list)
    assert not ok_before and len(missing_before) == 55
    full = ensure_full_districts_in_message(short_body, parsed.district_list)
    ok_after, missing_after = check_districts_present(full, parsed.district_list)
    assert ok_after and missing_after == []


def test_etag_cache_304_and_200_replacement(tmp_path):
    cache = ETagCache(tmp_path / "cache")
    seen_headers = []
    responses = [
        (200, {"ETag": '"v1"', "Last-Modified": "Wed, 23 Dec 2026 04:00:00 GMT"}, b"<r>one</r>"),
        (304, {"ETag": '"v1"'}, b""),
        (200, {"ETag": '"v2"'}, b"<r>two</r>"),
    ]

    def fake_transport(url, headers, timeout):
        seen_headers.append(dict(headers))
        return responses.pop(0)

    url = "https://example.com/feed.xml"
    r1 = cache.fetch(url, user_agent="AlertEasy/1.0", transport=fake_transport)
    assert r1.status_code == 200 and r1.body == b"<r>one</r>" and not r1.from_cache
    assert "If-None-Match" not in seen_headers[0]
    assert "If-Modified-Since" not in seen_headers[0]

    r2 = cache.fetch(url, user_agent="AlertEasy/1.0", transport=fake_transport)
    assert r2.status_code == 304 and r2.body == b"<r>one</r>" and r2.from_cache
    assert seen_headers[1]["If-None-Match"] == '"v1"'
    assert seen_headers[1]["If-Modified-Since"] == "Wed, 23 Dec 2026 04:00:00 GMT"

    r3 = cache.fetch(url, user_agent="AlertEasy/1.0", transport=fake_transport)
    assert r3.status_code == 200 and r3.body == b"<r>two</r>" and not r3.from_cache
    assert seen_headers[2]["If-None-Match"] == '"v1"'


def test_supersede_same_area_hazard_and_cancel_at_top(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    old_xml = _make_cap_xml(identifier="A1", infos_xml=_info_block(severity="Moderate"))
    ingest_xml_bytes(old_xml, db=db, source_file="a1.xml", allowed_languages=["en", "hi", "ml"], now=_now())
    # Approve one message to verify approved messages are also superseded.
    en_old = next(m for m in db.get_messages() if m["alert_id"] == "A1" and m["language"] == "English")
    db.approve_message(int(en_old["id"]), "Ravi", now=_now())

    # New alert with same area and hazard (even without references) supersedes A1.
    new_xml = _make_cap_xml(identifier="A2", infos_xml=_info_block(severity="Severe"))
    _, superseded, _, _ = ingest_xml_bytes(
        new_xml, db=db, source_file="a2.xml", allowed_languages=["en", "hi", "ml"], now=_now() + timedelta(minutes=1)
    )
    assert superseded == 3
    a1_statuses = {m["status"] for m in db.get_messages() if m["alert_id"] == "A1"}
    assert a1_statuses == {"superseded"}

    # Cancel referencing A2 supersedes A2 and sits at top of Pending.
    cancel_xml = _make_cap_xml(
        identifier="C1",
        msg_type="Cancel",
        references="Uttarakhand-SDMA,A2,2026-12-23T09:00:00+05:30",
        infos_xml=_info_block(
            event="All Clear",
            severity="Minor",
            urgency="Future",
            headline="Heavy Rain warning cancelled over Nainital (30-40 kmph) in next 12 hours.",
        ),
    )
    _, sup_c, _, _ = ingest_xml_bytes(
        cancel_xml, db=db, source_file="c1.xml", allowed_languages=["en", "hi", "ml"], now=_now() + timedelta(minutes=2)
    )
    assert sup_c == 3
    assert db.get_pending_messages()[0]["alert_id"] == "C1"


def test_budget_guard_pauses_on_limit_and_429(tmp_path):
    db = QueueDB(tmp_path / "queue.db")
    xml = _make_cap_xml(identifier="BUD1", infos_xml=_info_block())

    def fake_429(_prompt):
        raise DailyLimitError("429 tokens per day limit reached")

    outcome, _, paused, reason = ingest_xml_bytes(
        xml,
        db=db,
        source_file="bud.xml",
        allowed_languages=["en", "hi", "ml"],
        use_groq=True,
        llm_fn=fake_429,
        daily_token_budget=1000,
        now=_now(),
    )
    assert outcome == "paused" and paused is True and "429" in reason
    assert db.get_poller_state()["status"] == "paused"

    # Budget exhaustion pauses before making any further LLM call.
    db2 = QueueDB(tmp_path / "queue2.db")
    db2.add_daily_tokens(500, now=_now())
    cache = ETagCache(tmp_path / "cache2")
    s = poll_once(
        db=db2,
        cache=cache,
        rss_url="https://example.com/rss",
        user_agent="Test/1.0",
        regions=[],
        hazard_keywords=[],
        allowed_languages=["en"],
        daily_token_budget=500,
        use_groq=True,
        transport=lambda u, h, t: (_ for _ in ()).throw(AssertionError("Must not fetch when paused")),
        now=_now(),
    )
    assert s.paused is True
    assert db2.get_poller_state()["status"] == "paused"


def test_replay_mode_marks_historical_and_ignores_expiry(tmp_path):
    db = QueueDB(tmp_path / "replay.db")
    alerts_dir = Path(__file__).resolve().parent.parent / "data" / "alerts"
    summary = replay_dir(
        alerts_dir,
        db=db,
        allowed_languages=["en", "hi", "ml"],
        delay_seconds=0,
        use_groq=False,
    )
    assert summary.new_count == 10
    msgs = db.get_messages()
    assert len(msgs) == 30
    assert all(m["source_tag"] == "historical" for m in msgs)
    assert db.get_poller_state()["status"] == "replay"
