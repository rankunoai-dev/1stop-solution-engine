"""Shared error handling for the hosted LLM adapters."""

from __future__ import annotations

import json
import re

import httpx

from src.core.errors import IntegrationError, ProviderBusyError

__all__ = ["raise_for_api_error"]


_OVERLOAD_WAIT = 5.0
_WAIT_RE = re.compile(r"(?:try again|retry) in (?:(\d+)m)?(\d+(?:\.\d+)?)s", re.IGNORECASE)


def _wait_seconds(resp: httpx.Response, reason: str) -> float | None:
    """Read the wait time from the ``retry-after`` header or the error text."""
    try:
        return max(0.0, float(resp.headers["retry-after"]))
    except (KeyError, ValueError):
        pass
    match = _WAIT_RE.search(reason)
    return int(match[1] or 0) * 60 + float(match[2]) if match else None


async def raise_for_api_error(provider: str, resp: httpx.Response) -> None:
    """Raise ``IntegrationError`` with the provider's own reason on a 4xx or 5xx.

    ``raise_for_status`` gives only "400 Bad Request", which hides causes an
    admin can fix, such as an empty credit balance or a retired model.  A 429
    raises ``ProviderBusyError``, so the call can be made again later, and so does an
    overloaded provider (503, or 529 at Anthropic).
    """
    if resp.status_code < 400:
        return
    reason = resp.reason_phrase
    try:
        body = json.loads(await resp.aread())
        reason = str(body["error"]["message"])
    except (ValueError, KeyError, TypeError):
        pass  # not the documented error format; keep the status text
    detail = f"HTTP {resp.status_code}: {reason[:300]}"
    if resp.status_code == 429:
        raise ProviderBusyError(provider, detail, _wait_seconds(resp, reason))
    if resp.status_code in (503, 529):
        raise ProviderBusyError(provider, detail, _wait_seconds(resp, reason) or _OVERLOAD_WAIT)
    raise IntegrationError(provider, detail)
