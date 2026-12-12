"""Optional Sachet CAP fetch with persistent ETag/XML caching; never called by default."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path


BASE_URL = "https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier={}"


def numeric_identifier(cap_identifier: str) -> str:
    match = re.fullmatch(r"[^-]+-(\d+)_\d+", cap_identifier)
    if not match:
        raise ValueError(f"Unexpected CAP identifier format: {cap_identifier!r}")
    return match.group(1)


def fetch_xml(cap_identifier: str, cache_dir: str | Path = ".cache/live_alerts", timeout: int = 20) -> Path:
    numeric_id = numeric_identifier(cap_identifier)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    xml_path, meta_path = cache_dir / f"{numeric_id}.xml", cache_dir / f"{numeric_id}.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    headers = {"If-None-Match": meta["etag"]} if meta.get("etag") else {}
    req = urllib.request.Request(BASE_URL.format(numeric_id), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.status != 200:
                raise RuntimeError(f"Unexpected Sachet response: {response.status}")
            new_etag = response.headers.get("ETag")
            if not new_etag:
                raise RuntimeError("Sachet returned 200 without an ETag; cache not updated")
            body = response.read()
            xml_path.write_bytes(body)
            meta_path.write_text(json.dumps({"etag": new_etag}, indent=2), encoding="utf-8")
            return xml_path
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and xml_path.exists() and meta.get("etag"):
            return xml_path
        raise
