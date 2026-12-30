"""One AI call that must answer with JSON of a fixed shape, within the spend caps.

Every step of the chat agent goes through here.  The estimated cost is
booked before the call and corrected after it, and no database connection is held
while the AI writes, as in the chat.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from decimal import Decimal
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import ProviderBusyError, ToolExecutionError
from src.integrations.llm.base import LLMProvider, Message, Usage
from src.integrations.llm.pricing import cost_usd
from src.modules.platform.spend import PersistedSpendGuard

__all__ = ["BadReplyError", "Connect", "StructuredLLM", "block", "load_prompt"]

Connect = Callable[[], AbstractAsyncContextManager[AsyncConnection]]
"""Opens a connection in a transaction that commits at the end."""

_PROMPTS_DIR = Path(__file__).parent / "prompts"
_TEMPERATURE = 0.0

# A busy AI is asked again after a pause, so the user waits a little instead of starting over.
_MAX_WAIT_SECONDS = 90.0
_DEFAULT_WAIT_SECONDS = 10.0
_TAG_RE = re.compile(
    r"<(?=\s*/?\s*(?:request|earlier|tool|doc|result|rejected|to_check|earlier_remarks)\b)",
    re.IGNORECASE,
)

ReplyT = TypeVar("ReplyT", bound=BaseModel)


class BadReplyError(ToolExecutionError):
    """The AI answered, but not in the shape that was asked for."""


def load_prompt(name: str) -> str:
    """Return a prompt file from the ``prompts`` folder."""
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8")


def block(tag: str, text: str) -> str:
    """Wrap untrusted *text* in a tag that the text itself cannot close."""
    return f"<{tag}>\n{_TAG_RE.sub('&lt;', text)}\n</{tag}>"


class StructuredLLM:
    """Asks the AI and returns a validated reply.

    Args:
        provider: Any LLM adapter.
        guard: Checks the day and month caps and books the cost.
        connect: Opens a short database transaction.
        provider_name: Name used for the price table and the spend page.
        model_name: Model used for the price table and the spend page.
        session_id: Login session that the cost belongs to.
        conversation_id: Chat that the cost belongs to.
    """

    def __init__(
        self,
        provider: LLMProvider,
        guard: PersistedSpendGuard,
        connect: Connect,
        *,
        provider_name: str,
        model_name: str,
        session_id: uuid.UUID | None = None,
        conversation_id: uuid.UUID | None = None,
    ) -> None:
        """Keep what every call needs."""
        self._provider = provider
        self._guard = guard
        self._connect = connect
        self._provider_name = provider_name
        self._model_name = model_name
        self._session_id = session_id
        self._conversation_id = conversation_id
        self.spent = Usage(input_tokens=0, output_tokens=0, cost_usd=Decimal("0"))

    async def ask(
        self, messages: list[Message], reply: type[ReplyT], *, purpose: str, max_tokens: int
    ) -> tuple[ReplyT, str]:
        """Return the AI's answer as a *reply* object, and as the text it wrote.

        Raises:
            CapExceededError: A spend cap or the kill switch blocks the call.
            IntegrationError: The provider failed; nothing is charged.
            BadReplyError: The answer does not fit *reply*; it is charged.
        """
        estimate = cost_usd(
            self._provider_name,
            self._model_name,
            await self._provider.count_tokens(messages),
            max_tokens,
        )
        async with self._connect() as conn:
            await self._guard.reserve(conn, estimate)
            call_id = await self._guard.record(
                conn,
                purpose=purpose,
                provider=self._provider_name,
                model=self._model_name,
                input_tokens=0,
                output_tokens=0,
                cost=estimate,
                session_id=self._session_id,
                conversation_id=self._conversation_id,
            )

        try:
            text = await self._answer_when_free(messages, max_tokens)
            usage = await self._provider.get_usage()
        except Exception as exc:
            await self._settle(call_id, 0, 0, Decimal("0"), error=str(exc)[:500])
            raise
        self.spent = Usage(
            input_tokens=self.spent.input_tokens + usage.input_tokens,
            output_tokens=self.spent.output_tokens + usage.output_tokens,
            cost_usd=self.spent.cost_usd + usage.cost_usd,
        )

        try:
            parsed = _parse(text, reply)
        except BadReplyError as exc:
            await self._settle(
                call_id, usage.input_tokens, usage.output_tokens, usage.cost_usd, error=str(exc)
            )
            raise
        await self._settle(call_id, usage.input_tokens, usage.output_tokens, usage.cost_usd)
        return parsed, text

    async def _answer_when_free(self, messages: list[Message], max_tokens: int) -> str:
        """Return the whole answer; wait and ask again while the AI is busy."""
        waited = 0.0
        while True:
            try:
                text = ""
                async for delta in self._provider.stream(
                    messages, max_tokens=max_tokens, temperature=_TEMPERATURE
                ):
                    text += delta.text
                return text
            except ProviderBusyError as exc:
                pause = max(1.0, exc.retry_after_s or _DEFAULT_WAIT_SECONDS)
                if waited + pause > _MAX_WAIT_SECONDS:
                    raise
                waited += pause
                await asyncio.sleep(pause)

    async def _settle(
        self,
        call_id: uuid.UUID,
        input_tokens: int,
        output_tokens: int,
        cost: Decimal,
        *,
        error: str | None = None,
    ) -> None:
        async with self._connect() as conn:
            await self._guard.settle(
                conn,
                call_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                status="error" if error else "ok",
                error=error,
            )


def _parse(text: str, reply: type[ReplyT]) -> ReplyT:
    """Read the JSON object in *text*; words or a code fence around it are ignored."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise BadReplyError("The reply has no JSON object.")
    try:
        return reply.model_validate(json.loads(text[start : end + 1]))
    except json.JSONDecodeError as exc:
        raise BadReplyError(f"The reply is not valid JSON: {exc}") from exc
    except ValidationError as exc:
        found = "; ".join(
            f"{'.'.join(str(part) for part in e['loc']) or 'reply'}: {e['msg']}"
            for e in exc.errors()
        )
        raise BadReplyError(f"The reply does not fit: {found}"[:500]) from exc
