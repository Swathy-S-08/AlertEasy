"""Configuration loader for AlertEasy live mode."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "rss_url": "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml",
    "user_agent": "AlertEasy-hackathon-prototype/1.0",
    "regions": ["Uttarakhand"],
    "hazard_keywords": [
        "fog",
        "rain",
        "thunderstorm",
        "lightning",
        "wind",
        "squall",
        "cyclone",
        "snow",
        "avalanche",
        "flood",
        "heat",
        "cold",
        "landslide",
        "storm",
        "hail",
        "warning",
        "alert",
        "watch",
    ],
    "allowed_languages": ["en", "hi", "ml"],
    "poll_interval_seconds": 300,
    "app_refresh_seconds": 60,
    "max_per_poll": 5,
    "daily_token_budget": 100000,
    "http_timeout_seconds": 20,
    "backoff_base_seconds": 5,
    "backoff_max_seconds": 300,
}


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load configuration from JSON merged with defaults."""
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg_path = Path(path)
    if cfg_path.exists():
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg.update(loaded)
    return cfg
