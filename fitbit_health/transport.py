"""Thin HTTP transport over urllib (injectable for tests)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

# (method, url, headers, body) -> (status, parsed_json_or_text)
Transport = Callable[[str, str, dict[str, str], Optional[bytes]], tuple[int, Any]]


def _parse(raw: bytes) -> Any:
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"_raw": text[:500]}


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float = 30.0
) -> tuple[int, Any]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, _parse(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, _parse(err.read())
