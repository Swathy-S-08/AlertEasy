"""HTTP ETag / Last-Modified disk cache for RSS and CAP XML downloads."""

from __future__ import annotations

try:
    import truststore

    truststore.inject_into_ssl()
except ImportError as exc:
    raise ImportError(
        "The 'truststore' package is required for HTTPS certificate verification "
        "using the OS trust store. Install it with: pip install truststore"
    ) from exc

import hashlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional, Tuple

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / ".alert_easy" / "etag_cache"

# Transport signature: (url, request_headers, timeout_seconds) -> (status_code, response_headers, body_bytes)
TransportFn = Callable[[str, Dict[str, str], int], Tuple[int, Mapping[str, str], bytes]]


class FetchError(RuntimeError):
    """Raised when an HTTP fetch fails with a network or non-200/304 error."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class CachedFetchResult:
    url: str
    status_code: int
    body: bytes
    from_cache: bool
    etag: str = ""
    last_modified: str = ""


def _header_ci(headers: Mapping[str, str], name: str) -> str:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v).strip()
    return ""


def _urllib_transport(url: str, headers: Dict[str, str], timeout: int) -> Tuple[int, Mapping[str, str], bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode()))
            resp_headers = {k: v for k, v in resp.headers.items()}
            return status, resp_headers, resp.read()
    except urllib.error.HTTPError as exc:
        resp_headers = {k: v for k, v in exc.headers.items()} if exc.headers else {}
        if exc.code == 304:
            return 304, resp_headers, b""
        raise FetchError(f"HTTP {exc.code} fetching {url}: {exc.reason}", status_code=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"Network error fetching {url}: {exc}") from exc


class ETagCache:
    """Persists ETag, Last-Modified, and cached response bodies on disk."""

    def __init__(self, cache_dir: str | Path = DEFAULT_CACHE_DIR) -> None:
        self.cache_dir = Path(cache_dir)
        self.bodies_dir = self.cache_dir / "bodies"
        self.index_path = self.cache_dir / "index.json"
        self.bodies_dir.mkdir(parents=True, exist_ok=True)
        self._index: Dict[str, Dict[str, str]] = self._load_index()

    def _load_index(self) -> Dict[str, Dict[str, str]]:
        if not self.index_path.exists():
            return {}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_index(self) -> None:
        self.index_path.write_text(
            json.dumps(self._index, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _body_file(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self.bodies_dir / f"{digest}.bin"

    def get_entry(self, url: str) -> Optional[Dict[str, str]]:
        return self._index.get(url)

    def fetch(
        self,
        url: str,
        *,
        user_agent: str = "AlertEasy-hackathon-prototype/1.0",
        timeout: int = 20,
        transport: Optional[TransportFn] = None,
    ) -> CachedFetchResult:
        """Fetch URL using ETag / Last-Modified caching.

        - First request sends no ETag / If-Modified-Since headers.
        - Subsequent requests send If-None-Match / If-Modified-Since when cached.
        - On 304, returns cached body bytes.
        - On 200, replaces cached body and metadata.
        """
        headers: Dict[str, str] = {"User-Agent": user_agent}
        entry = self._index.get(url)
        cached_path = Path(entry["body_path"]) if entry and entry.get("body_path") else None
        has_cached_body = cached_path is not None and cached_path.exists()

        if entry and has_cached_body:
            if entry.get("etag"):
                headers["If-None-Match"] = entry["etag"]
            if entry.get("last_modified"):
                headers["If-Modified-Since"] = entry["last_modified"]

        do_fetch = transport or _urllib_transport
        status_code, resp_headers, body = do_fetch(url, headers, timeout)

        if status_code == 304:
            if not has_cached_body or cached_path is None:
                raise FetchError(f"Received 304 Not Modified for {url} without a cached body.", status_code=304)
            new_etag = _header_ci(resp_headers, "ETag") or (entry.get("etag", "") if entry else "")
            new_lm = _header_ci(resp_headers, "Last-Modified") or (entry.get("last_modified", "") if entry else "")
            return CachedFetchResult(
                url=url,
                status_code=304,
                body=cached_path.read_bytes(),
                from_cache=True,
                etag=new_etag,
                last_modified=new_lm,
            )

        if status_code != 200:
            raise FetchError(f"Unexpected HTTP {status_code} fetching {url}", status_code=status_code)

        body_path = self._body_file(url)
        body_path.write_bytes(body)
        etag = _header_ci(resp_headers, "ETag")
        last_modified = _header_ci(resp_headers, "Last-Modified")
        self._index[url] = {
            "etag": etag,
            "last_modified": last_modified,
            "body_path": str(body_path),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._save_index()
        return CachedFetchResult(
            url=url,
            status_code=200,
            body=body,
            from_cache=False,
            etag=etag,
            last_modified=last_modified,
        )
