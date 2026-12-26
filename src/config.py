"""Configuration loader for AlertEasy live mode."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"

DEFAULT_REGION_CONFIG: Dict[str, Dict[str, Any]] = {
    "Uttarakhand": {
        "issuer_suffix": "009",
        "districts": [
            "Almora", "अल्मोड़ा", "अल्मोडा",
            "Bageshwar", "बागेश्वर",
            "Chamoli", "चमोली",
            "Champawat", "चंपावत", "चम्पावत",
            "Dehradun", "देहरादून",
            "Haridwar", "हरिद्वार",
            "Nainital", "नैनीताल",
            "Pauri Garhwal", "Pauri", "पौड़ी गढ़वाल", "पौड़ी", "पौडी गढ़वाल", "पौडी",
            "Pithoragarh", "पिथौरागढ़", "पिथौरागढ",
            "Rudraprayag", "रुद्रप्रयाग", "रूद्रप्रयाग",
            "Tehri Garhwal", "Tehri", "टिहरी गढ़वाल", "टिहरी",
            "Udham Singh Nagar", "Udhamsingh Nagar", "उधम सिंह नगर", "उधमसिंह नगर", "ऊधम सिंह नगर", "ऊधमसिंह नगर",
            "Uttarkashi", "उत्तरकाशी",
        ],
    },
    "Ladakh": {
        "issuer_suffix": "040",
        "districts": [
            "Leh", "Leh Ladakh", "लेह", "लेह लद्दाख",
            "Kargil", "कारगिल",
        ],
    },
    # unverified district lists for Jammu and Kashmir, Himachal Pradesh, Punjab
    "Jammu and Kashmir": {
        "_status": "unverified",
        "issuer_suffix": "011",
        "districts": [
            "Anantnag", "अनंतनाग",
            "Bandipora", "Bandipore", "बांदीपोरा", "बांदीपुरा",
            "Baramulla", "बारामूला",
            "Budgam", "Badgam", "बडगाम", "बुदगाम",
            "Doda", "डोडा",
            "Ganderbal", "गांदरबल", "गंदेरबल",
            "Jammu", "जम्मू",
            "Kathua", "कठुआ",
            "Kishtwar", "किश्तवाड़", "किश्तवार",
            "Kulgam", "कुलगाम",
            "Kupwara", "कुपवाड़ा", "कुपवाडा",
            "Poonch", "Punch", "पुंछ",
            "Pulwama", "पुलवामा",
            "Rajouri", "राजौरी",
            "Ramban", "रामबन",
            "Reasi", "रियासी",
            "Samba", "सांबा", "साम्बा",
            "Shopian", "Shupiyan", "शोपियां", "शोपियाँ",
            "Srinagar", "श्रीनगर",
            "Udhampur", "उधमपुर",
        ],
    },
    "Himachal Pradesh": {
        "_status": "unverified",
        "issuer_suffix": "014",
        "districts": [
            "Bilaspur", "बिलासपुर",
            "Chamba", "चंबा", "चम्बा",
            "Hamirpur", "हमीरपुर",
            "Kangra", "कांगड़ा", "कांगडा",
            "Kinnaur", "किन्नौर",
            "Kullu", "कुल्लू",
            "Lahul and Spiti", "Lahaul and Spiti", "Lahul-Spiti", "Lahaul-Spiti",
            "Lahul & Spiti", "Lahaul & Spiti", "लाहौल और स्पीति", "लाहौल-स्पीति", "लाहौल एवं स्पीति",
            "Mandi", "मंडी", "मण्डी",
            "Shimla", "शिमला",
            "Sirmaur", "Sirmour", "सिरमौर",
            "Solan", "सोलन",
            "Una", "ऊना", "उना",
        ],
    },
    "Punjab": {
        "_status": "unverified",
        "issuer_suffix": "036",
        "districts": [
            "Amritsar", "अमृतसर", "ਅੰਮ੍ਰਿਤਸਰ",
            "Barnala", "बरनाला", "ਬਰਨਾਲਾ",
            "Bathinda", "बठिंडा", "बठिण्डा", "ਬਠਿੰਡਾ",
            "Faridkot", "फरीदकोट", "फ़रीदकोट", "ਫਰੀਦਕੋਟ",
            "Fatehgarh Sahib", "फतेहगढ़ साहिब", "फ़तेहगढ़ साहिब", "ਫਤਿਹਗੜ੍ਹ ਸਾਹਿਬ",
            "Fazilka", "फाजिल्का", "फ़ाज़िल्का", "ਫਾਜ਼ਿਲਕਾ",
            "Ferozepur", "Firozpur", "फिरोजपुर", "फ़िरोज़पुर", "ਫਿਰੋਜ਼ਪੁਰ",
            "Gurdaspur", "गुरदासपुर", "ਗੁਰਦਾਸਪੁਰ",
            "Hoshiarpur", "होशियारपुर", "ਹੁਸ਼ਿਆਰਪੁਰ",
            "Jalandhar", "जालंधर", "ਜਲੰਧਰ",
            "Kapurthala", "कपूरथला", "ਕਪੂਰਥਲਾ",
            "Ludhiana", "लुधियाना", "ਲੁਧਿਆਣਾ",
            "Malerkotla", "मलेरकोटला", "ਮਲੇਰਕੋਟਲਾ",
            "Mansa", "मानसा", "ਮਾਨਸਾ",
            "Moga", "मोगा", "ਮੋਗਾ",
            "Mohali", "SAS Nagar", "Sahibzada Ajit Singh Nagar", "मोहाली", "एसएएस नगर", "ਮੋਹਾਲੀ", "ਐਸਏਐਸ ਨਗਰ",
            "Muktsar", "Sri Muktsar Sahib", "मुक्तसर", "श्री मुक्तसर साहिब", "ਮੁਕਤਸਰ", "ਸ੍ਰੀ ਮੁਕਤਸਰ ਸਾਹਿਬ",
            "Pathankot", "पठानकोट", "ਪਠਾਨਕੋਟ",
            "Patiala", "पटियाला", "ਪਟਿਆਲਾ",
            "Rupnagar", "Ropar", "रूपनगर", "रोपड़", "ਰੂਪਨਗਰ", "ਰੋਪੜ",
            "Sangrur", "संगरूर", "ਸੰਗਰੂਰ",
            "SBS Nagar", "Shaheed Bhagat Singh Nagar", "Nawanshahr",
            "शहीद भगत सिंह नगर", "नवांशहर", "ਸ਼ਹੀਦ ਭਗਤ ਸਿੰਘ ਨਗਰ", "ਨਵਾਂਸ਼ਹਿਰ",
            "Tarn Taran", "तरनतारन", "तरन तारन", "ਤਰਨ ਤਾਰਨ",
        ],
    },
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "rss_url": "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
    "user_agent": "AlertEasy-hackathon-prototype/1.0",
    "regions": ["Ladakh", "Jammu and Kashmir", "Himachal Pradesh", "Punjab", "Uttarakhand"],
    "region_config": deepcopy(DEFAULT_REGION_CONFIG),
    "hazard_keywords": [
        "fog", "rain", "thunderstorm", "thunder", "lightning", "wind", "squall",
        "cyclone", "snow", "snowfall", "avalanche", "flood", "heat", "cold",
        "frost", "landslide", "storm", "hail", "hailstorm", "fire", "forest fire",
        "warning", "alert", "watch",
        "कोहरा", "बारिश", "वर्षा", "आंधी", "बिजली", "तूफान", "हिमस्खलन",
        "बर्फबारी", "ओलावृष्टि", "पाला", "शीत", "ठंड", "लू", "बाढ़", "जंगल की आग", "वनाग्नि",
        "वाच", "अलर्ट", "चेतावनी",
    ],
    "allowed_languages": ["en", "hi"],
    "poll_interval_seconds": 300,
    "app_refresh_seconds": 60,
    "max_per_poll": 5,
    "max_ambiguous_per_poll": 10,
    "max_alert_age_hours": 48,
    "daily_token_budget": 100000,
    "http_timeout_seconds": 20,
    "backoff_base_seconds": 5,
    "backoff_max_seconds": 300,
}


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load configuration from JSON merged with defaults and derived helper maps."""
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg_path = Path(path)
    if cfg_path.exists():
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg.update(loaded)

    region_cfg = cfg.get("region_config") or {}
    districts_map: Dict[str, List[str]] = {}
    suffixes_map: Dict[str, str] = {}
    for region_name, entry in region_cfg.items():
        if isinstance(entry, dict):
            districts_map[region_name] = list(entry.get("districts") or [])
            suffix = str(entry.get("issuer_suffix") or "").strip()
            if suffix:
                suffixes_map[region_name] = suffix
    cfg["region_districts"] = districts_map
    cfg["region_suffixes"] = suffixes_map
    return cfg
