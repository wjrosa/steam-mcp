"""Public (no key) HTTP: api.steampowered.com, the store, the community hub."""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx2

for _n in ("httpx2", "httpx", "httpcore", "httpcore2"):
    logging.getLogger(_n).setLevel(logging.WARNING)

API = "https://api.steampowered.com"
STORE = "https://store.steampowered.com"
COMMUNITY = "https://steamcommunity.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) steam-mcp/0.1"


class SteamHTTPError(Exception):
    def __init__(self, status: int, url: str, body: str = ""):
        self.status, self.url, self.body = status, url, body
        super().__init__(f"HTTP {status} from {url.split('?')[0]}" + (f": {body[:300]}" if body else ""))


_client: httpx2.Client | None = None


def client() -> httpx2.Client:
    global _client
    if _client is None:
        _client = httpx2.Client(timeout=45, follow_redirects=False, headers={"User-Agent": UA})
    return _client


def request(method: str, url: str, params: Any = None, data: Any = None, retries: int = 3,
            follow: bool = False, headers: dict | None = None) -> httpx2.Response:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = client().request(method, url, params=params, data=data, follow_redirects=follow, headers=headers)
        except httpx2.HTTPError as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = SteamHTTPError(r.status_code, str(r.url), r.text[:200])
            time.sleep(3 * (attempt + 1))
            continue
        return r
    raise last if last else RuntimeError("request failed")


def get_json(url: str, params: Any = None, follow: bool = False) -> Any:
    r = request("GET", url, params=params, follow=follow)
    if r.status_code in (301, 302):
        raise SteamHTTPError(r.status_code, str(r.url), f"redirected to {r.headers.get('location')}")
    if r.status_code != 200:
        raise SteamHTTPError(r.status_code, str(r.url), r.text[:300])
    try:
        return r.json()
    except json.JSONDecodeError as e:
        raise SteamHTTPError(r.status_code, str(r.url), "not JSON: " + r.text[:200]) from e


def get_text(url: str, params: Any = None) -> str:
    r = request("GET", url, params=params, follow=True)
    if r.status_code != 200:
        raise SteamHTTPError(r.status_code, str(r.url))
    return r.text


def api(iface: str, method: str, version: int = 1, params: Any = None) -> Any:
    """Keyless public Web API call on api.steampowered.com."""
    return get_json(f"{API}/{iface}/{method}/v{version}/", params=params)


def flatten_params(params: dict | None) -> list[tuple[str, str]]:
    """{'a': [1, 2], 'b': True} -> [('a[0]','1'), ('a[1]','2'), ('b','true')] (Steam's array encoding)."""
    out: list[tuple[str, str]] = []
    for k, v in (params or {}).items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            for i, x in enumerate(v):
                out.append((f"{k}[{i}]", _s(x)))
        elif isinstance(v, dict):
            out.append((k, json.dumps(v, separators=(",", ":"))))
        else:
            out.append((k, _s(v)))
    return out


def _s(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"))
    return str(v)
