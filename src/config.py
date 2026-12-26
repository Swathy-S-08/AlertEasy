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
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "rss_url": "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
    "user_agent": "AlertEasy-hackathon-prototype/1.0",
    "regions": ["Uttarakhand"],
    "region_config": deepcopy(DEFAULT_REGION_CONFIG),
    "hazard_keywords": [
        "fog", "rain", "thunderstorm", "lightning", "wind", "squall",
        "cyclone", "snow", "avalanche", "flood", "heat", "cold",
        "frost", "landslide", "storm", "hail", "fire", "forest fire",
        "warning", "alert", "watch",
        "कोहरा", "बारिश", "वर्षा", "आंधी", "बिजली", "तूफान", "हिमस्खलन",
        "बर्फबारी", "पाला", "शीत", "ठंड", "लू", "बाढ़", "जंगल की आग", "वनाग्नि",
        "वाच", "अलर्ट", "चेतावनी",
    ],
    "allowed_languages": ["en", "hi", "ml"],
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

    # Derive region_districts and region_suffixes for convenient lookup.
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
