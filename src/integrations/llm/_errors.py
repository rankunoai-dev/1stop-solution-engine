"""Shared error handling for the hosted LLM adapters."""

from __future__ import annotations

import json

import httpx

from src.core.errors import IntegrationError

__all__ = ["raise_for_api_error"]


async def raise_for_api_error(provider: str, resp: httpx.Response) -> None:
    """Raise ``IntegrationError`` with the provider's own reason on a 4xx or 5xx.

    ``raise_for_status`` gives only "400 Bad Request", which hides causes an
    admin can fix, such as an empty credit balance or a retired model.
    """
    if resp.status_code < 400:
        return
    reason = resp.reason_phrase
    try:
        body = json.loads(await resp.aread())
        reason = str(body["error"]["message"])
    except (ValueError, KeyError, TypeError):
        pass  # not the documented error format; keep the status text
    raise IntegrationError(provider, f"HTTP {resp.status_code}: {reason[:300]}")
